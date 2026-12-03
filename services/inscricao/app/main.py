"""Inscrição: recebe o pedido de matrícula e o publica na fila (ver docs/contratos.md).

O nome do serviço vem da variável de ambiente SERVICE_NAME, definida no
docker-compose.yml.
"""

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from prometheus_fastapi_instrumentator import Instrumentator

from app.matriculas import dependencias_em_funcionamento, router

SERVICE_NAME = os.getenv("SERVICE_NAME", "servico")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    async with dependencias_em_funcionamento(app):
        yield


app = FastAPI(title=SERVICE_NAME, lifespan=lifespan)

# Expõe /metrics no formato do Prometheus (requisições, latência, erros).
Instrumentator().instrument(app).expose(app, include_in_schema=False)


@app.exception_handler(RequestValidationError)
async def tratar_corpo_invalido(_: Request, erro: RequestValidationError) -> JSONResponse:
    # O contrato exige o formato {"erro", "mensagem"} em toda resposta de erro.
    return JSONResponse(
        status_code=422,
        content={"erro": "requisicao_invalida", "mensagem": 'O corpo deve ser {"turma_id": ...}.'},
    )


@app.get("/health")
async def health() -> dict[str, str]:
    """Liveness: responde 200 se o processo está de pé.

    Não checa os destinos: Redis, Base Acadêmica ou RabbitMQ fora viram 503 só em
    POST /matriculas.
    """
    return {"status": "ok", "service": SERVICE_NAME}


app.include_router(router)
