"""Abertura de turmas (docs/contratos.md: API interna, Vagas).

A turma e o evento `turma_aberta` são gravados na mesma transação (Transactional
Outbox): a Consulta só recebe a turma pelo Outbox Relay, nunca por chamada direta.
"""

import json
import os
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

import asyncpg
from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

router = APIRouter()

# ON CONFLICT em vez de checar antes: duas requisições simultâneas para o mesmo id
# resultam em uma turma criada e um 409, sem depender de lock.
INSERT_TURMA = """
INSERT INTO turmas (id, nome, capacidade, vagas, versao)
VALUES ($1, $2, $3, $3, 1)
ON CONFLICT (id) DO NOTHING
RETURNING id
"""
INSERT_OUTBOX = """
INSERT INTO outbox (evento_id, tipo, payload)
VALUES ($1, 'turma_aberta', $2::jsonb)
"""


class NovaTurma(BaseModel):
    turma_id: str = Field(min_length=1)
    nome: str = Field(min_length=1)
    capacidade: int = Field(ge=1)


def montar_evento_turma_aberta(turma: NovaTurma, evento_id: uuid.UUID) -> dict[str, Any]:
    return {
        "evento_id": str(evento_id),
        "tipo": "turma_aberta",
        "ocorrido_em": datetime.now(UTC).isoformat(),
        "dados": {
            "turma_id": turma.turma_id,
            "nome": turma.nome,
            "capacidade": turma.capacidade,
            "vagas_restantes": turma.capacidade,
            "versao": 1,
        },
    }


async def abrir_turma(pool: asyncpg.Pool, turma: NovaTurma) -> bool:
    """Grava a turma e o evento numa transação. Devolve False se a turma já existe."""
    evento_id = uuid.uuid4()
    evento = montar_evento_turma_aberta(turma, evento_id)
    async with pool.acquire() as conexao, conexao.transaction():
        criada = await conexao.fetchrow(INSERT_TURMA, turma.turma_id, turma.nome, turma.capacidade)
        if criada is None:
            return False
        await conexao.execute(INSERT_OUTBOX, evento_id, json.dumps(evento))
    return True


@asynccontextmanager
async def pool_em_funcionamento(app: FastAPI) -> AsyncIterator[None]:
    """Abre o pool asyncpg da API (usado no lifespan)."""
    app.state.pool = await asyncpg.create_pool(
        os.getenv("DATABASE_URL", "postgresql://vagas_user:vagas@postgres:5432/vagas"),
        min_size=1,
        max_size=10,
    )
    try:
        yield
    finally:
        await app.state.pool.close()


@router.post("/turmas", status_code=201, response_model=None)
async def criar_turma(request: Request, turma: NovaTurma) -> dict[str, Any] | JSONResponse:
    if not await abrir_turma(request.app.state.pool, turma):
        return JSONResponse(
            status_code=409,
            content={
                "erro": "turma_existente",
                "mensagem": f"A turma {turma.turma_id} já existe.",
            },
        )
    return {
        "turma_id": turma.turma_id,
        "nome": turma.nome,
        "capacidade": turma.capacidade,
        "vagas_restantes": turma.capacidade,
        "versao": 1,
    }
