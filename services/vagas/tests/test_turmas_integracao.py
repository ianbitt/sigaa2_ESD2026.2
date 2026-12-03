"""POST /turmas contra o PostgreSQL real.

Localmente: `docker compose up -d --wait postgres redis rabbitmq` e `pytest -m integracao`.
Cada teste usa um turma_id único e apaga só o que criou.
"""

import asyncio
import json
import os
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import asyncpg
import httpx
import pytest
from jsonschema import Draft202012Validator

from app.main import app

pytestmark = pytest.mark.integracao

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://vagas_user:vagas@localhost:5432/vagas")
RAIZ = Path(__file__).resolve().parents[3]
SCHEMA = json.loads((RAIZ / "contracts/mensagens/turma_aberta.schema.json").read_text())


@pytest.fixture
async def pool() -> AsyncIterator[asyncpg.Pool]:
    pool = await asyncpg.create_pool(DATABASE_URL, min_size=1, max_size=10)
    yield pool
    await pool.close()


@pytest.fixture
async def turma_id(pool) -> AsyncIterator[str]:
    turma_id = f"T-{uuid.uuid4().hex[:12]}"
    yield turma_id
    await pool.execute("DELETE FROM outbox WHERE payload->'dados'->>'turma_id' = $1", turma_id)
    await pool.execute("DELETE FROM turmas WHERE id = $1", turma_id)


@pytest.fixture
async def http(pool) -> AsyncIterator[httpx.AsyncClient]:
    # ASGITransport não roda o lifespan: a API usa o pool montado aqui.
    app.state.pool = pool
    transporte = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transporte, base_url="http://vagas") as cliente:
        yield cliente
    del app.state.pool


async def _eventos(pool, turma_id: str) -> list[asyncpg.Record]:
    return await pool.fetch(
        "SELECT evento_id, tipo, payload::text AS payload FROM outbox "
        "WHERE payload->'dados'->>'turma_id' = $1",
        turma_id,
    )


async def test_cria_turma_e_grava_turma_aberta_valida_no_outbox(http, pool, turma_id):
    resposta = await http.post(
        "/turmas", json={"turma_id": turma_id, "nome": "SD", "capacidade": 40}
    )

    assert resposta.status_code == 201
    esperado = {
        "turma_id": turma_id,
        "nome": "SD",
        "capacidade": 40,
        "vagas_restantes": 40,
        "versao": 1,
    }
    assert resposta.json() == esperado
    linha = await pool.fetchrow(
        "SELECT nome, capacidade, vagas, versao FROM turmas WHERE id = $1", turma_id
    )
    assert dict(linha) == {"nome": "SD", "capacidade": 40, "vagas": 40, "versao": 1}

    eventos = await _eventos(pool, turma_id)
    assert len(eventos) == 1
    assert eventos[0]["tipo"] == "turma_aberta"
    payload = json.loads(eventos[0]["payload"])
    assert payload["evento_id"] == str(eventos[0]["evento_id"])
    assert payload["dados"] == esperado
    Draft202012Validator(SCHEMA, format_checker=Draft202012Validator.FORMAT_CHECKER).validate(
        payload
    )


async def test_turma_repetida_responde_409_e_nao_grava_outro_evento(http, pool, turma_id):
    corpo = {"turma_id": turma_id, "nome": "SD", "capacidade": 40}
    await http.post("/turmas", json=corpo)

    repetida = await http.post("/turmas", json={**corpo, "capacidade": 10})

    assert repetida.status_code == 409
    assert repetida.json()["erro"] == "turma_existente"
    assert len(await _eventos(pool, turma_id)) == 1
    assert await pool.fetchval("SELECT capacidade FROM turmas WHERE id = $1", turma_id) == 40


async def test_requisicoes_simultaneas_criam_uma_turma_e_um_evento(http, pool, turma_id):
    corpo = {"turma_id": turma_id, "nome": "SD", "capacidade": 40}

    respostas = await asyncio.gather(*(http.post("/turmas", json=corpo) for _ in range(10)))

    assert sorted(r.status_code for r in respostas) == [201] + [409] * 9
    assert len(await _eventos(pool, turma_id)) == 1


async def test_capacidade_invalida_responde_422_e_nao_grava(http, pool, turma_id):
    resposta = await http.post(
        "/turmas", json={"turma_id": turma_id, "nome": "SD", "capacidade": 0}
    )

    assert resposta.status_code == 422
    assert await pool.fetchval("SELECT count(*) FROM turmas WHERE id = $1", turma_id) == 0
    assert await _eventos(pool, turma_id) == []
