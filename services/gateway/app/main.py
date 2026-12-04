"""Gateway: entrada única do sistema (ver docs/contratos.md: API pública).

Valida o JWT, checa a role e encaminha cada rota pública ao serviço interno.
Rate limit, load shedding e bulkhead ficam em app/protecao.py.
"""

import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from prometheus_fastapi_instrumentator import Instrumentator

from app.auth import ErroGateway
from app.protecao import ProtecaoMiddleware, protecao_em_funcionamento
from app.rotas import router

SERVICE_NAME = os.getenv("SERVICE_NAME", "gateway")

DESTINOS = {
    "identidade": ("IDENTIDADE_URL", "http://identidade:8000"),
    "inscricao": ("INSCRICAO_URL", "http://inscricao:8000"),
    "vagas": ("VAGAS_URL", "http://vagas:8000"),
    "consulta": ("CONSULTA_URL", "http://consulta:8000"),
}

# O contrato não define variável para o timeout. Um destino que demora mais que isso
# vira 502 em vez de prender a conexão do cliente (e um slot do Gateway) no pico.
TIMEOUT = httpx.Timeout(2.0, connect=1.0)

# Os padrões do httpx, escritos aqui porque o semáforo de cada destino (abaixo) precisa
# ter o mesmo tamanho do pool.
LIMITES = httpx.Limits(max_connections=100, max_keepalive_connections=20)


def criar_clientes(
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, httpx.AsyncClient]:
    """Um cliente por destino, para que cada um tenha seu próprio pool de conexões."""
    return {
        nome: httpx.AsyncClient(
            base_url=os.getenv(variavel, padrao),
            timeout=TIMEOUT,
            limits=LIMITES,
            transport=transport,
        )
        for nome, (variavel, padrao) in DESTINOS.items()
    }


def criar_semaforos() -> dict[str, asyncio.Semaphore]:
    """Um semáforo por destino, do tamanho do pool: a requisição espera aqui, não no httpx.

    Com o pool cheio, o httpcore 1.0.9 põe a requisição numa fila. Se o timeout dela
    vence no instante em que outra requisição lhe entrega uma conexão nova, ainda não
    conectada, o httpcore tira a requisição da fila mas deixa a conexão no pool, presa
    em CONNECTING para sempre. No pico com a Identidade travada isso ocupou as 100
    vagas do pool, e todo login virou 502 até reiniciar o Gateway. Com no máximo
    `max_connections` requisições dentro do httpx, ele nunca precisa enfileirar.
    """
    return {nome: asyncio.Semaphore(LIMITES.max_connections) for nome in DESTINOS}


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    # Sem padrão de propósito: o Gateway não sobe com um segredo esquecido no código.
    app.state.jwt_secret = os.environ["JWT_SECRET"]
    # Os testes trocam a rede real por um httpx.MockTransport definido aqui.
    app.state.clientes = criar_clientes(getattr(app.state, "transport", None))
    app.state.semaforos = criar_semaforos()
    async with protecao_em_funcionamento(app, DESTINOS):
        yield
    for cliente in app.state.clientes.values():
        await cliente.aclose()


app = FastAPI(title=SERVICE_NAME, lifespan=lifespan)

# Registrado antes do Instrumentator para ficar por dentro dele: assim os 429 e 503
# das proteções também entram em http_requests_total.
app.add_middleware(ProtecaoMiddleware)

# Expõe /metrics no formato do Prometheus (requisições, latência, erros). Sem agrupar
# os status em 2xx/4xx/5xx: o painel de rejeições do Grafana filtra 429 e 503.
Instrumentator(should_group_status_codes=False).instrument(app).expose(app, include_in_schema=False)


@app.exception_handler(ErroGateway)
async def tratar_erro_gateway(_: Request, erro: ErroGateway) -> JSONResponse:
    return JSONResponse(
        status_code=erro.status,
        content={"erro": erro.erro, "mensagem": erro.mensagem},
        headers=erro.headers,
    )


@app.get("/health")
async def health() -> dict[str, str]:
    """Liveness: responde 200 se o processo está de pé.

    Não checa os destinos: um serviço interno fora vira 502 na rota dele, e o
    Gateway continua atendendo as demais.
    """
    return {"status": "ok", "service": SERVICE_NAME}


app.include_router(router)
