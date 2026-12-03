"""POST /matriculas contra Redis e RabbitMQ reais (a Base Acadêmica é simulada).

Localmente: `docker compose up -d --wait postgres redis rabbitmq` e `pytest -m integracao`.
Os testes publicam numa fila exclusiva própria, nunca em `matriculas.pedidos`: assim não
disputam mensagens com o Vagas worker. O que valida o nome da fila real é a constante FILA.

Cada teste usa Idempotency-Key e aluno únicos e apaga as chaves `idem:` que criou.
"""

import json
import os
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path

import aio_pika
import httpx
import jsonschema
import pytest
import redis.asyncio as redis
from aio_pika.abc import AbstractQueue

from app.fila import FILA
from app.main import app
from app.matriculas import chave_idempotencia

pytestmark = pytest.mark.integracao

CONTRATOS = Path(__file__).resolve().parents[3] / "contracts"
SCHEMA = json.loads((CONTRATOS / "mensagens" / "pedido_matricula.schema.json").read_text())
RABBITMQ_URL = os.getenv("RABBITMQ_URL", "amqp://matricula:matricula@localhost:5672/")
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")


@dataclass
class Ambiente:
    http: httpx.AsyncClient
    fila: AbstractQueue
    redis: redis.Redis
    aluno: str
    chaves: list[str]

    async def pedir(self, turma_id: str = "ESD-T01", chave: str | None = None) -> httpx.Response:
        chave = chave or str(uuid.uuid4())
        self.chaves.append(chave_idempotencia(self.aluno, chave))
        return await self.http.post(
            "/matriculas",
            json={"turma_id": turma_id},
            headers={"X-Usuario-Id": self.aluno, "Idempotency-Key": chave},
        )

    async def publicadas(self) -> list[aio_pika.abc.AbstractIncomingMessage]:
        mensagens = []
        while (mensagem := await self.fila.get(fail=False)) is not None:
            await mensagem.ack()
            mensagens.append(mensagem)
        return mensagens


def _base_academica(request: httpx.Request) -> httpx.Response:
    elegivel = not request.url.path.split("/")[2].endswith("9")
    return httpx.Response(
        200, json={"elegivel": elegivel, "motivo": None if elegivel else "prerequisito_pendente"}
    )


@pytest.fixture
async def conexao() -> AsyncIterator[aio_pika.abc.AbstractConnection]:
    conexao = await aio_pika.connect(RABBITMQ_URL)
    yield conexao
    await conexao.close()


async def _ambiente(
    conexao, nome_da_fila: str, aluno: str, publicar_em: str | None = None
) -> AsyncIterator[Ambiente]:
    # O lifespan lê estas variáveis; sem elas usaria os hosts do Compose (redis, rabbitmq).
    ambiente_anterior = {v: os.environ.get(v) for v in ("RABBITMQ_URL", "REDIS_URL")}
    os.environ["RABBITMQ_URL"] = RABBITMQ_URL
    os.environ["REDIS_URL"] = REDIS_URL
    canal = await conexao.channel()
    fila = await canal.declare_queue(nome_da_fila, exclusive=True, auto_delete=True)
    cliente_redis = redis.from_url(REDIS_URL, decode_responses=True)
    app.state.transport = httpx.MockTransport(_base_academica)
    app.state.fila = publicar_em or nome_da_fila
    chaves: list[str] = []
    try:
        async with app.router.lifespan_context(app):
            transporte = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transporte, base_url="http://inscricao") as http:
                yield Ambiente(http, fila, cliente_redis, aluno, chaves)
    finally:
        if chaves:
            await cliente_redis.delete(*chaves)
        await cliente_redis.aclose()
        del app.state.transport
        del app.state.fila
        for variavel, valor in ambiente_anterior.items():
            if valor is None:
                os.environ.pop(variavel, None)
            else:
                os.environ[variavel] = valor


@pytest.fixture
async def ambiente(conexao) -> AsyncIterator[Ambiente]:
    async for a in _ambiente(
        conexao, f"teste.inscricao.{uuid.uuid4().hex}", f"aluno{uuid.uuid4().int % 10**8:08d}0"
    ):
        yield a


@pytest.fixture
async def ambiente_sem_fila(conexao) -> AsyncIterator[Ambiente]:
    # A fila de publicação não existe: com mandatory=True o broker devolve a mensagem.
    nome = f"teste.inscricao.{uuid.uuid4().hex}"
    async for a in _ambiente(
        conexao, nome, "aluno00000010", f"teste.inexistente.{uuid.uuid4().hex}"
    ):
        yield a


def test_a_fila_publicada_e_a_do_contrato():
    assert FILA == "matriculas.pedidos"


async def test_publica_o_pedido_com_as_propriedades_do_contrato(ambiente):
    resposta = await ambiente.pedir("ESD-T01")

    assert resposta.status_code == 202
    pedido_id = resposta.json()["pedido_id"]
    [mensagem] = await ambiente.publicadas()
    corpo = json.loads(mensagem.body)
    jsonschema.validate(corpo, SCHEMA, format_checker=jsonschema.FormatChecker())
    assert corpo["pedido_id"] == pedido_id
    assert corpo["aluno_id"] == ambiente.aluno
    assert corpo["turma_id"] == "ESD-T01"
    assert mensagem.message_id == pedido_id
    assert mensagem.delivery_mode == aio_pika.DeliveryMode.PERSISTENT
    assert mensagem.content_type == "application/json"


async def test_mesma_chave_publica_uma_unica_mensagem(ambiente):
    chave = str(uuid.uuid4())

    primeira = await ambiente.pedir(chave=chave)
    segunda = await ambiente.pedir(chave=chave)

    assert segunda.json() == primeira.json()
    assert len(await ambiente.publicadas()) == 1
    guardado = await ambiente.redis.get(chave_idempotencia(ambiente.aluno, chave))
    assert guardado == primeira.json()["pedido_id"]
    ttl = await ambiente.redis.ttl(chave_idempotencia(ambiente.aluno, chave))
    assert 86400 - 60 < ttl <= 86400


async def test_aluno_nao_elegivel_nao_publica_nem_grava_chave(conexao):
    async for a in _ambiente(conexao, f"teste.inscricao.{uuid.uuid4().hex}", "aluno00000009"):
        chave = str(uuid.uuid4())

        resposta = await a.pedir(chave=chave)

        assert resposta.status_code == 422
        assert resposta.json()["erro"] == "prerequisito_pendente"
        assert await a.publicadas() == []
        assert await a.redis.exists(chave_idempotencia(a.aluno, chave)) == 0


async def test_falha_na_publicacao_apaga_a_chave_e_responde_503(ambiente_sem_fila):
    chave = str(uuid.uuid4())

    resposta = await ambiente_sem_fila.pedir(chave=chave)

    assert resposta.status_code == 503
    existe = await ambiente_sem_fila.redis.exists(
        chave_idempotencia(ambiente_sem_fila.aluno, chave)
    )
    assert existe == 0
