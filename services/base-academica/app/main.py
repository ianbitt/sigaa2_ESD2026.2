"""Base Acadêmica: simula o SIGAA (ver docs/contratos.md).

O nome do serviço vem da variável de ambiente SERVICE_NAME, definida no
docker-compose.yml.
"""

import asyncio
import os
import random

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from prometheus_fastapi_instrumentator import Instrumentator

SERVICE_NAME = os.getenv("SERVICE_NAME", "servico")

app = FastAPI(title=SERVICE_NAME)

# Expõe /metrics no formato do Prometheus (requisições, latência, erros).
Instrumentator().instrument(app).expose(app, include_in_schema=False)


@app.get("/health")
async def health() -> dict[str, str]:
    """Liveness: responde 200 se o processo está de pé.

    Mais tarde, cada serviço pode checar as próprias dependências aqui
    (PostgreSQL, Redis, RabbitMQ) e responder 503 se alguma estiver fora.
    """
    return {"status": "ok", "service": SERVICE_NAME}


def _latencia_ms() -> float:
    return float(os.getenv("BASE_LATENCIA_MS", "0"))


def _taxa_falha() -> float:
    return float(os.getenv("BASE_TAXA_FALHA", "0"))


@app.get("/alunos/{aluno_id}/elegibilidade", response_model=None)
async def elegibilidade(
    aluno_id: str, turma_id: str
) -> dict[str, bool | str | None] | JSONResponse:
    """Diz se o aluno cumpre o pré-requisito da turma.

    A regra é simulada: o id terminado em `9` tem pré-requisito pendente, e
    `turma_id` não entra na decisão. Latência e falha são lidas do ambiente
    a cada requisição para os testes de resiliência poderem mudá-las sem
    recriar o app. A latência vem antes da falha: um 503 lento também
    exercita o timeout de quem chama.
    """
    latencia_ms = _latencia_ms()
    if latencia_ms > 0:
        await asyncio.sleep(latencia_ms / 1000)

    if random.random() < _taxa_falha():
        return JSONResponse(
            status_code=503,
            content={
                "erro": "base_indisponivel",
                "mensagem": "Base Acadêmica indisponível (falha simulada).",
            },
        )

    if aluno_id.endswith("9"):
        return {"elegivel": False, "motivo": "prerequisito_pendente"}
    return {"elegivel": True, "motivo": None}
