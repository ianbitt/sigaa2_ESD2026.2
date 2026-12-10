"""Proteções do Gateway no pico (critério 3): load shedding, rate limit e bulkhead.

Um middleware ASGI aplica as três, nesta ordem, a toda rota pública:

1. Load shedding: com `MAX_EM_VOO` requisições em voo, a próxima recebe 503
   `sobrecarga`. A conta é por processo: com N réplicas do Gateway, o sistema
   aceita até N x `MAX_EM_VOO`. Vem primeiro porque é a mais barata (não vai ao
   Redis), e é no excesso de carga que ela precisa ser barata.
2. Rate limit por aluno: contador `rl:{aluno_id}:{epoch_segundo}` no Redis; acima
   de `RATE_LIMIT_POR_SEGUNDO` no mesmo segundo, 429 `limite_excedido`.
3. Bulkhead: no máximo `BULKHEAD_POR_DESTINO` requisições por serviço de destino.
   Com o destino cheio, 503 `sobrecarga` na hora, sem esperar vaga: uma Inscrição
   lenta ocupa só as vagas dela, e as rotas da Consulta continuam respondendo.

`/health` e `/metrics` ficam de fora: o Compose e o Prometheus precisam deles
justamente quando o Gateway está sobrecarregado.
"""

import asyncio
import os
import time
from collections.abc import AsyncIterator, Callable, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Protocol

import redis.asyncio as redis
from fastapi import FastAPI
from prometheus_client import Counter, Gauge
from redis.exceptions import RedisError
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from app.auth import ErroGateway, Usuario, autenticar

ROTAS_LIVRES = frozenset({"/health", "/metrics"})

# O contador de um segundo só é lido durante aquele segundo; 2 s de TTL dão folga
# para relógios um pouco diferentes entre réplicas do Gateway.
TTL_RATE_LIMIT_S = 2

# Um Redis lento não pode segurar a requisição: passado isso, ela segue sem rate limit.
TIMEOUT_REDIS_S = 0.2

# O contador do rate limit zera no próximo segundo, e uma sobrecarga costuma passar
# em pouco tempo; 1 s evita que os clientes voltem todos juntos muito depois.
RETRY_AFTER_S = "1"

REJEICOES = Counter(
    "gateway_rejeicoes",
    "Requisições recusadas pelas proteções do Gateway",
    ["motivo", "destino"],
)
EM_VOO = Gauge("gateway_requisicoes_em_voo", "Requisições em voo neste processo do Gateway")
FALHAS_DO_RATE_LIMIT = Counter(
    "gateway_rate_limit_falhas",
    "Requisições que passaram sem rate limit porque o Redis falhou",
)


@dataclass(frozen=True)
class Config:
    rate_limit_por_segundo: int
    max_em_voo: int
    bulkhead_por_destino: int
    load_shedding: bool

    @classmethod
    def do_ambiente(cls) -> "Config":
        return cls(
            rate_limit_por_segundo=int(os.getenv("RATE_LIMIT_POR_SEGUNDO", "5")),
            max_em_voo=int(os.getenv("MAX_EM_VOO", "200")),
            bulkhead_por_destino=int(os.getenv("BULKHEAD_POR_DESTINO", "50")),
            # Só para o comparativo com e sem load shedding do critério 3 (issue #13).
            load_shedding=os.getenv("LOAD_SHEDDING", "1") != "0",
        )


class Contador(Protocol):
    async def incrementar(self, chave: str) -> int: ...


class ContadorRedis:
    def __init__(self, cliente: redis.Redis) -> None:
        self._cliente = cliente

    async def incrementar(self, chave: str) -> int:
        # INCR e EXPIRE na mesma transação: a chave nunca fica no Redis sem TTL.
        async with self._cliente.pipeline(transaction=True) as pipe:
            pipe.incr(chave)
            pipe.expire(chave, TTL_RATE_LIMIT_S)
            contagem, _ = await pipe.execute()
        return contagem


class Protecoes:
    """Estado das proteções de um processo do Gateway, criado no lifespan."""

    def __init__(self, config: Config, contador: Contador, destinos: Iterable[str]) -> None:
        self.config = config
        self.contador = contador
        self.relogio: Callable[[], float] = time.time
        self.em_voo = 0
        self.bulkheads = {
            destino: asyncio.Semaphore(config.bulkhead_por_destino) for destino in destinos
        }

    async def excedeu_rate_limit(self, aluno_id: str) -> bool:
        chave = f"rl:{aluno_id}:{int(self.relogio())}"
        try:
            contagem = await self.contador.incrementar(chave)
        except (RedisError, OSError):
            # Com o Redis fora, a requisição passa: o rate limit protege o núcleo, mas
            # não pode ser ele a derrubar o sistema. O load shedding continua valendo.
            FALHAS_DO_RATE_LIMIT.inc()
            return False
        return contagem > self.config.rate_limit_por_segundo


def destino_da_rota(metodo: str, caminho: str) -> str | None:
    """O serviço interno que atende cada rota pública (o mesmo de app/rotas.py)."""
    match metodo, caminho.split("/")[1:]:
        case "POST", ["auth", "login"]:
            return "identidade"
        case "POST", ["turmas"]:
            return "vagas"
        case "GET", ["turmas"] | ["turmas", _]:
            return "consulta"
        case "POST", ["matriculas"]:
            return "inscricao"
        case "GET", ["matriculas", _]:
            return "consulta"
    return None


def _autenticar(scope: Scope) -> Usuario | ErroGateway:
    """Valida o token uma vez por requisição e guarda o resultado para a rota.

    A rota lê o resultado de `request.state.autenticacao` (app/rotas.py) em vez de
    validar de novo: o PyJWT era 5,7% da CPU do Gateway com a validação em dobro
    (docs/resultados/criterio-2.md).
    """
    authorization = Headers(scope=scope).get("authorization")
    try:
        resultado: Usuario | ErroGateway = autenticar(authorization, scope["app"].state.jwt_secret)
    except ErroGateway as erro:
        resultado = erro
    scope.setdefault("state", {})["autenticacao"] = resultado
    return resultado


def _aluno(autenticacao: Usuario | ErroGateway) -> str | None:
    """Id do aluno dono do token, ou None (sem token, token inválido ou coordenação).

    Token inválido não gasta a cota de ninguém: sem verificar a assinatura, qualquer
    um poderia esgotar a cota de outro aluno pondo o id dele num token falso.
    """
    if isinstance(autenticacao, Usuario) and autenticacao.role == "aluno":
        return autenticacao.id
    return None


async def _rejeitar(
    scope: Scope,
    receive: Receive,
    send: Send,
    status: int,
    erro: str,
    mensagem: str,
    motivo: str,
    destino: str = "",
) -> None:
    REJEICOES.labels(motivo=motivo, destino=destino).inc()
    resposta = JSONResponse(
        {"erro": erro, "mensagem": mensagem},
        status_code=status,
        headers={"Retry-After": RETRY_AFTER_S},
    )
    await resposta(scope, receive, send)


class ProtecaoMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] in ROTAS_LIVRES:
            await self.app(scope, receive, send)
            return

        protecoes: Protecoes = scope["app"].state.protecoes
        config = protecoes.config
        if config.load_shedding and protecoes.em_voo >= config.max_em_voo:
            await _rejeitar(
                scope,
                receive,
                send,
                503,
                "sobrecarga",
                "O sistema está sobrecarregado. Tente de novo em instantes.",
                motivo="load_shedding",
            )
            return

        protecoes.em_voo += 1
        EM_VOO.inc()
        try:
            await self._limitar(scope, receive, send, protecoes)
        finally:
            protecoes.em_voo -= 1
            EM_VOO.dec()

    async def _limitar(
        self, scope: Scope, receive: Receive, send: Send, protecoes: Protecoes
    ) -> None:
        aluno = _aluno(_autenticar(scope))
        if aluno is not None and await protecoes.excedeu_rate_limit(aluno):
            await _rejeitar(
                scope,
                receive,
                send,
                429,
                "limite_excedido",
                "Muitas requisições em pouco tempo. Tente de novo em 1 segundo.",
                motivo="rate_limit",
            )
            return

        destino = destino_da_rota(scope["method"], scope["path"])
        if destino is None:
            await self.app(scope, receive, send)
            return

        bulkhead = protecoes.bulkheads[destino]
        if bulkhead.locked():
            await _rejeitar(
                scope,
                receive,
                send,
                503,
                "sobrecarga",
                f"O serviço {destino} está sobrecarregado. Tente de novo em instantes.",
                motivo="bulkhead",
                destino=destino,
            )
            return
        # Sem await entre o locked() e o acquire: nenhuma outra requisição pega a
        # última vaga no meio, e o acquire não espera.
        async with bulkhead:
            await self.app(scope, receive, send)


@asynccontextmanager
async def protecao_em_funcionamento(app: FastAPI, destinos: Iterable[str]) -> AsyncIterator[None]:
    # Os testes de unidade trocam o Redis por um contador em memória definido aqui.
    contador = getattr(app.state, "contador_rate_limit", None)
    cliente = None
    if contador is None:
        cliente = redis.from_url(
            os.getenv("REDIS_URL", "redis://redis:6379/0"),
            socket_timeout=TIMEOUT_REDIS_S,
            socket_connect_timeout=TIMEOUT_REDIS_S,
        )
        contador = ContadorRedis(cliente)
    app.state.protecoes = Protecoes(Config.do_ambiente(), contador, destinos)
    try:
        yield
    finally:
        if cliente is not None:
            await cliente.aclose()
