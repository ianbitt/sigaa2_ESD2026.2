"""Consulta: read model de turmas e pedidos (CQRS, ver ADR-002).

O nome do serviço vem da variável de ambiente SERVICE_NAME, definida no
docker-compose.yml.
"""

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from prometheus_fastapi_instrumentator import Instrumentator

from app.consumidor import consumidor_em_segundo_plano
from app.rotas import leitura_em_funcionamento, router

SERVICE_NAME = os.getenv("SERVICE_NAME", "servico")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    async with consumidor_em_segundo_plano(), leitura_em_funcionamento(app):
        yield


app = FastAPI(title=SERVICE_NAME, lifespan=lifespan)

# Expõe /metrics no formato do Prometheus (requisições, latência, erros).
Instrumentator().instrument(app).expose(app, include_in_schema=False)


@app.get("/health")
async def health() -> dict[str, str]:
    """Liveness: responde 200 se o processo está de pé.

    Mais tarde, cada serviço pode checar as próprias dependências aqui
    (PostgreSQL, Redis, RabbitMQ) e responder 503 se alguma estiver fora.
    """
    return {"status": "ok", "service": SERVICE_NAME}


app.include_router(router)
