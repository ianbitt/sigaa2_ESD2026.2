"""Consumidor contra PostgreSQL, Redis e RabbitMQ reais.

Localmente: `docker compose up -d --wait postgres redis rabbitmq` e `pytest -m integracao`.
Não suba o container da Consulta junto: ele também consumiria `consulta.eventos` e
roubaria as mensagens publicadas pelos testes de ponta a ponta.

Cada teste usa ids únicos e apaga só o que criou.
"""

import asyncio
import json
import os
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import aio_pika
import asyncpg
import pytest
import redis.asyncio as redis

from app.consumidor import Config, ReadModel, chave_turma, executar, interpretar

pytestmark = pytest.mark.integracao

CONTRATOS = Path(__file__).resolve().parents[3] / "contracts"
CONFIG = Config(
    database_url=os.getenv(
        "DATABASE_URL", "postgresql://consulta_user:consulta@localhost:5432/consulta"
    ),
    redis_url=os.getenv("REDIS_URL", "redis://localhost:6379/0"),
    rabbitmq_url=os.getenv("RABBITMQ_URL", "amqp://matricula:matricula@localhost:5672/"),
    cache_ttl_s=60,
)


class Ids:
    """Turma e pedidos novos por teste, para não depender de ordem nem de dados antigos."""

    def __init__(self) -> None:
        self.turma = f"T-{uuid.uuid4().hex[:12]}"
        self.pedidos: list[str] = []

    def novo_pedido(self) -> str:
        self.pedidos.append(str(uuid.uuid4()))
        return self.pedidos[-1]


def _evento(tipo: str, ids: Ids, **dados) -> dict:
    """Exemplo de contracts/exemplos/ com ids do teste e os dados sobrescritos."""
    evento = json.loads((CONTRATOS / "exemplos" / f"{tipo}.json").read_text())
    evento["evento_id"] = str(uuid.uuid4())
    evento["dados"]["turma_id"] = ids.turma
    if "pedido_id" in evento["dados"]:
        evento["dados"]["pedido_id"] = ids.novo_pedido()
    evento["dados"].update(dados)
    return evento


@pytest.fixture
async def pool() -> AsyncIterator[asyncpg.Pool]:
    pool = await asyncpg.create_pool(CONFIG.database_url, min_size=1, max_size=2)
    yield pool
    await pool.close()


@pytest.fixture
async def cache() -> AsyncIterator[redis.Redis]:
    cliente = redis.from_url(CONFIG.redis_url)
    yield cliente
    await cliente.aclose()


@pytest.fixture
async def ids(pool, cache) -> AsyncIterator[Ids]:
    ids = Ids()
    yield ids
    await pool.execute("DELETE FROM turmas_leitura WHERE turma_id = $1", ids.turma)
    await pool.execute("DELETE FROM pedidos_leitura WHERE turma_id = $1", ids.turma)
    await cache.delete(chave_turma(ids.turma))


@pytest.fixture
def read_model(pool, cache) -> ReadModel:
    return ReadModel(pool, cache, CONFIG.cache_ttl_s)


async def _aplicar(read_model: ReadModel, evento: dict) -> None:
    await read_model.aplicar(interpretar(json.dumps(evento).encode()))


async def _turma(pool: asyncpg.Pool, turma_id: str) -> dict | None:
    linha = await pool.fetchrow(
        "SELECT nome, capacidade, vagas_restantes, versao FROM turmas_leitura WHERE turma_id = $1",
        turma_id,
    )
    return dict(linha) if linha else None


async def _turma_no_cache(cache: redis.Redis, turma_id: str) -> dict | None:
    valor = await cache.get(chave_turma(turma_id))
    return json.loads(valor) if valor else None


# ---------- Read model ----------


async def test_turma_aberta_cria_a_linha_e_a_chave_no_redis(read_model, pool, cache, ids):
    await _aplicar(
        read_model,
        _evento("turma_aberta", ids, nome="SD", capacidade=40, vagas_restantes=40, versao=1),
    )

    assert await _turma(pool, ids.turma) == {
        "nome": "SD",
        "capacidade": 40,
        "vagas_restantes": 40,
        "versao": 1,
    }
    assert await _turma_no_cache(cache, ids.turma) == {
        "turma_id": ids.turma,
        "nome": "SD",
        "capacidade": 40,
        "vagas_restantes": 40,
        "versao": 1,
    }
    ttl_ms = await cache.pttl(chave_turma(ids.turma))
    assert 0.8 * 60_000 - 1000 <= ttl_ms <= 1.2 * 60_000


async def test_evento_repetido_e_versao_menor_nao_alteram(read_model, pool, cache, ids):
    await _aplicar(read_model, _evento("turma_aberta", ids, vagas_restantes=40, versao=1))
    v3 = _evento("matricula_confirmada", ids, vagas_restantes=38, versao=3)
    v2 = _evento("matricula_confirmada", ids, vagas_restantes=39, versao=2)

    await _aplicar(read_model, v3)
    await _aplicar(read_model, v3)  # reentrega
    await _aplicar(read_model, v2)  # chegou atrasado

    turma = await _turma(pool, ids.turma)
    assert (turma["vagas_restantes"], turma["versao"]) == (38, 3)
    em_cache = await _turma_no_cache(cache, ids.turma)
    assert (em_cache["vagas_restantes"], em_cache["versao"]) == (38, 3)


async def test_confirmada_antes_do_turma_aberta_cria_linha_e_depois_completa(
    read_model, pool, cache, ids
):
    await _aplicar(read_model, _evento("matricula_confirmada", ids, vagas_restantes=39, versao=2))

    turma = await _turma(pool, ids.turma)
    assert turma == {"nome": None, "capacidade": None, "vagas_restantes": 39, "versao": 2}

    await _aplicar(
        read_model,
        _evento("turma_aberta", ids, nome="SD", capacidade=40, vagas_restantes=40, versao=1),
    )

    # Nome e capacidade completados; vagas e versão continuam as do evento mais novo.
    esperado = {"nome": "SD", "capacidade": 40, "vagas_restantes": 39, "versao": 2}
    assert await _turma(pool, ids.turma) == esperado
    assert await _turma_no_cache(cache, ids.turma) == {"turma_id": ids.turma, **esperado}


async def test_pedidos_confirmado_e_recusado_no_read_model(read_model, pool, ids):
    confirmada = _evento("matricula_confirmada", ids, aluno_id="aluno0001", versao=2)
    recusada = _evento("matricula_recusada", ids, aluno_id="aluno0002", motivo="sem_vaga")

    await _aplicar(read_model, confirmada)
    await _aplicar(read_model, recusada)
    await _aplicar(read_model, recusada)  # reentrega

    linhas = await pool.fetch(
        "SELECT pedido_id::text, aluno_id, status, motivo FROM pedidos_leitura "
        "WHERE turma_id = $1 ORDER BY aluno_id",
        ids.turma,
    )
    assert [dict(linha) for linha in linhas] == [
        {
            "pedido_id": confirmada["dados"]["pedido_id"],
            "aluno_id": "aluno0001",
            "status": "confirmada",
            "motivo": None,
        },
        {
            "pedido_id": recusada["dados"]["pedido_id"],
            "aluno_id": "aluno0002",
            "status": "recusada",
            "motivo": "sem_vaga",
        },
    ]


async def test_recusa_nao_muda_a_turma(read_model, pool, ids):
    await _aplicar(read_model, _evento("turma_aberta", ids, vagas_restantes=0, versao=5))

    await _aplicar(read_model, _evento("matricula_recusada", ids, motivo="sem_vaga"))

    turma = await _turma(pool, ids.turma)
    assert (turma["vagas_restantes"], turma["versao"]) == (0, 5)


async def test_cache_nao_volta_para_uma_versao_antiga(read_model, cache, ids):
    """Dois consumidores em paralelo: o que aplica a versão antiga grava o cache por último."""
    await cache.set(
        chave_turma(ids.turma),
        json.dumps({"turma_id": ids.turma, "nome": "SD", "vagas_restantes": 10, "versao": 7}),
    )

    await _aplicar(read_model, _evento("matricula_confirmada", ids, vagas_restantes=12, versao=5))

    em_cache = await _turma_no_cache(cache, ids.turma)
    assert (em_cache["vagas_restantes"], em_cache["versao"]) == (10, 7)


# ---------- Pelo RabbitMQ ----------


@pytest.fixture
async def canal() -> AsyncIterator[aio_pika.abc.AbstractChannel]:
    conexao = await aio_pika.connect(CONFIG.rabbitmq_url)
    yield await conexao.channel()
    await conexao.close()


@pytest.fixture
async def consumidor_rodando() -> AsyncIterator[None]:
    tarefa = asyncio.create_task(executar(CONFIG, espera_reconexao_s=0.2))
    await asyncio.sleep(0.5)  # tempo de conectar e começar a consumir
    yield
    tarefa.cancel()
    with pytest.raises(asyncio.CancelledError):
        await tarefa


async def _publicar(canal, corpo: bytes, routing_key: str, message_id: str) -> None:
    exchange = await canal.get_exchange("matriculas.eventos", ensure=False)
    await exchange.publish(
        aio_pika.Message(
            corpo,
            content_type="application/json",
            delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
            message_id=message_id,
        ),
        routing_key=routing_key,
    )


async def _esperar(condicao, timeout_s: float = 10):
    async with asyncio.timeout(timeout_s):
        while not (resultado := await condicao()):
            await asyncio.sleep(0.1)
    return resultado


async def test_exemplos_publicados_no_exchange_chegam_ao_read_model(
    canal, consumidor_rodando, pool, ids
):
    eventos = [
        _evento("turma_aberta", ids, vagas_restantes=200, versao=1),
        _evento("matricula_confirmada", ids, vagas_restantes=199, versao=2),
        _evento("matricula_recusada", ids),
    ]
    for evento in eventos:
        await _publicar(canal, json.dumps(evento).encode(), evento["tipo"], evento["evento_id"])

    async def pedidos_gravados():
        return (
            await pool.fetchval(
                "SELECT count(*) FROM pedidos_leitura WHERE turma_id = $1", ids.turma
            )
            == 2
        )

    await _esperar(pedidos_gravados)
    turma = await _turma(pool, ids.turma)
    assert (turma["nome"], turma["vagas_restantes"], turma["versao"]) == (
        "Engenharia de Sistemas Distribuídos - T01",
        199,
        2,
    )


async def test_evento_invalido_vai_para_a_dlq(canal, consumidor_rodando):
    message_id = f"invalido-{uuid.uuid4()}"
    await _publicar(canal, b"nao e json", "turma_aberta", message_id)

    dlq = await canal.get_queue("consulta.eventos.dlq", ensure=False)

    async def buscar_na_dlq():
        # A DLQ pode ter mensagens de outras execuções. Elas ficam sem ack enquanto a fila
        # é percorrida (assim o get não as entrega de novo) e só depois voltam para a fila.
        outras = []
        try:
            while mensagem := await dlq.get(no_ack=False, fail=False):
                if mensagem.message_id == message_id:
                    await mensagem.ack()
                    return mensagem
                outras.append(mensagem)
            return None
        finally:
            for outra in outras:
                await outra.nack(requeue=True)

    mensagem = await _esperar(buscar_na_dlq)
    assert mensagem.body == b"nao e json"
    assert mensagem.headers["x-first-death-reason"] == "rejected"
