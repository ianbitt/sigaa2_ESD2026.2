"""Esqueleto do Vagas worker: só /health e /metrics por enquanto.

Roda como container separado (serviço vagas-worker no docker-compose.yml), com a
mesma imagem da API de Vagas. O consumidor da fila matriculas.pedidos entra aqui,
numa task iniciada no lifespan do FastAPI (ver docs/contratos.md).
"""

import os

from fastapi import FastAPI
from prometheus_fastapi_instrumentator import Instrumentator

SERVICE_NAME = os.getenv("SERVICE_NAME", "vagas-worker")

app = FastAPI(title=SERVICE_NAME)

Instrumentator().instrument(app).expose(app, include_in_schema=False)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "service": SERVICE_NAME}
