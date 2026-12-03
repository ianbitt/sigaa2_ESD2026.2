"""Rotas de leitura contra PostgreSQL e Redis reais.

Localmente: `docker compose up -d --wait postgres redis rabbitmq` e `pytest -m integracao`.
As linhas de turmas_leitura e pedidos_leitura são inseridas direto no banco, com ids
únicos por teste, e apagadas no fim.
"""

import asyncio
import json
import os
import uuid
from collections.abc import AsyncIterator

import asyncpg
import httpx
import pytest
import redis.asyncio as redis

from app.cache import CacheTurmas, RedisTurmas
from app.consumidor import chave_turma
from app.main import app
from app.rotas import Leitura, Repositorio

pytestmark = pytest.mark.integracao

DATABASE_URL = os.getenv(
    "DATABASE_URL", "postgresql://consulta_user:consulta@localhost:5432/consulta"
)
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
CACHE_TTL_S = 60


class ContadorDeLeituras:
    """Envolve a leitura de turmas_leitura para contar as idas ao PostgreSQL."""

    def __init__(self, ler) -> None:
        self._ler = ler
        self.chamadas = 0

    async def __call__(self, turma_id):
        self.chamadas += 1
        return await self._ler(turma_id)


@pytest.fixture
async def pool() -> AsyncIterator[asyncpg.Pool]:
    pool = await asyncpg.create_pool(DATABASE_URL, min_size=1, max_size=10)
    yield pool
    await pool.close()


@pytest.fixture
async def cliente_redis() -> AsyncIterator[redis.Redis]:
    cliente = redis.from_url(REDIS_URL)
    yield cliente
    await cliente.aclose()


@pytest.fixture
async def turma_id(pool, cliente_redis) -> AsyncIterator[str]:
    turma_id = f"T-{uuid.uuid4().hex[:12]}"
    await pool.execute(
        "INSERT INTO turmas_leitura (turma_id, nome, capacidade, vagas_restantes, versao) "
        "VALUES ($1, 'SD', 40, 37, 4)",
        turma_id,
    )
    yield turma_id
    await pool.execute("DELETE FROM pedidos_leitura WHERE turma_id = $1", turma_id)
    await pool.execute("DELETE FROM turmas_leitura WHERE turma_id = $1", turma_id)
    await cliente_redis.delete(chave_turma(turma_id))


def _montar_leitura(pool, cliente_redis) -> tuple[Leitura, ContadorDeLeituras]:
    repositorio = Repositorio(pool)
    contador = ContadorDeLeituras(repositorio.turma)
    cache = CacheTurmas(RedisTurmas(cliente_redis, CACHE_TTL_S), contador)
    return Leitura(repositorio, cache), contador


@pytest.fixture
async def http(pool, cliente_redis) -> AsyncIterator[tuple[httpx.AsyncClient, ContadorDeLeituras]]:
    # ASGITransport não roda o lifespan: o consumidor não sobe, e as rotas usam
    # as conexões montadas aqui.
    app.state.leitura, contador = _montar_leitura(pool, cliente_redis)
    transporte = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transporte, base_url="http://consulta") as cliente:
        yield cliente, contador
    del app.state.leitura


TURMA = {"nome": "SD", "capacidade": 40, "vagas_restantes": 37, "versao": 4}


async def test_miss_le_do_banco_e_grava_no_redis_com_ttl_e_jitter(http, cliente_redis, turma_id):
    cliente, contador = http

    primeira = await cliente.get(f"/turmas/{turma_id}")
    segunda = await cliente.get(f"/turmas/{turma_id}")

    assert primeira.status_code == segunda.status_code == 200
    assert primeira.json() == segunda.json() == {"turma_id": turma_id, **TURMA}
    assert contador.chamadas == 1
    assert json.loads(await cliente_redis.get(chave_turma(turma_id))) == primeira.json()
    ttl_ms = await cliente_redis.pttl(chave_turma(turma_id))
    assert 0.8 * CACHE_TTL_S * 1000 - 1000 <= ttl_ms <= 1.2 * CACHE_TTL_S * 1000


async def test_100_requisicoes_simultaneas_com_cache_vazio_leem_o_banco_uma_vez(http, turma_id):
    cliente, contador = http

    respostas = await asyncio.gather(*(cliente.get(f"/turmas/{turma_id}") for _ in range(100)))

    assert {r.status_code for r in respostas} == {200}
    assert all(r.json()["vagas_restantes"] == 37 for r in respostas)
    assert contador.chamadas == 1


async def test_redis_fora_responde_lendo_do_postgresql(pool, turma_id):
    # Porta 1: nada escuta ali, então a conexão é recusada na hora, como um Redis caído.
    redis_fora = redis.from_url("redis://localhost:1/0", socket_connect_timeout=0.25)
    app.state.leitura, contador = _montar_leitura(pool, redis_fora)
    try:
        transporte = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transporte, base_url="http://consulta") as c:
            turma = await c.get(f"/turmas/{turma_id}")
            lista = await c.get("/turmas")
    finally:
        del app.state.leitura
        await redis_fora.aclose()

    assert turma.status_code == 200
    assert turma.json() == {"turma_id": turma_id, **TURMA}
    assert lista.status_code == 200
    assert {"turma_id": turma_id, **TURMA} in lista.json()
    assert contador.chamadas >= 1


async def test_lista_inclui_a_turma_do_banco(http, turma_id):
    cliente, _ = http

    resposta = await cliente.get("/turmas")

    assert resposta.status_code == 200
    assert {"turma_id": turma_id, **TURMA} in resposta.json()


async def test_turma_inexistente_responde_404(http):
    cliente, _ = http

    resposta = await cliente.get(f"/turmas/T-nao-existe-{uuid.uuid4().hex[:8]}")

    assert resposta.status_code == 404
    assert resposta.json()["erro"] == "turma_inexistente"


async def test_pedidos_proprio_de_outro_aluno_e_ainda_nao_processado(http, pool, turma_id):
    cliente, _ = http
    pedido_id = str(uuid.uuid4())
    await pool.execute(
        "INSERT INTO pedidos_leitura (pedido_id, aluno_id, turma_id, status) "
        "VALUES ($1, 'aluno0042', $2, 'confirmada')",
        uuid.UUID(pedido_id),
        turma_id,
    )

    proprio = await cliente.get(f"/matriculas/{pedido_id}", headers={"X-Usuario-Id": "aluno0042"})
    de_outro = await cliente.get(f"/matriculas/{pedido_id}", headers={"X-Usuario-Id": "aluno0099"})
    novo = await cliente.get(f"/matriculas/{uuid.uuid4()}", headers={"X-Usuario-Id": "aluno0042"})

    assert proprio.status_code == 200
    assert proprio.json() == {
        "pedido_id": pedido_id,
        "turma_id": turma_id,
        "status": "confirmada",
        "motivo": None,
    }
    assert de_outro.status_code == 404
    assert de_outro.json()["erro"] == "pedido_inexistente"
    assert novo.status_code == 200
    assert novo.json()["status"] == "em_processamento"
    assert novo.json()["turma_id"] is None
