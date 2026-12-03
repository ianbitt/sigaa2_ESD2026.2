"""Vagas worker contra PostgreSQL e RabbitMQ reais.

Localmente: `docker compose up -d --wait postgres redis rabbitmq` e `pytest -m integracao`.

Cada teste cria as próprias turmas direto no banco, com ids únicos, e apaga só o que criou
(turmas, matrículas e linhas do outbox dessas turmas). Os testes pelo RabbitMQ usam uma
fila própria, criada e apagada pelo teste, e não `matriculas.pedidos`: assim um
vagas-worker rodando no Compose ou o teste de outro serviço não disputam as mensagens.
"""

import asyncio
import json
import os
import uuid
from collections import Counter
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote, urlsplit

import aio_pika
import asyncpg
import httpx
import jsonschema
import pytest

from app.processador import Desfecho, Motivo, PedidoMatricula, Processador, Resultado
from app.worker import Config, executar, processar

pytestmark = pytest.mark.integracao

CONTRATOS = Path(__file__).resolve().parents[3] / "contracts"
DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://vagas_user:vagas@localhost:5432/vagas")
RABBITMQ_URL = os.getenv("RABBITMQ_URL", "amqp://matricula:matricula@localhost:5672/")
SCHEMAS = {
    tipo: json.loads((CONTRATOS / "mensagens" / f"{tipo}.schema.json").read_text())
    for tipo in ("pedido_matricula", "matricula_confirmada", "matricula_recusada")
}


def _validar(mensagem: dict, tipo: str) -> None:
    jsonschema.validate(
        mensagem, SCHEMAS[tipo], format_checker=jsonschema.Draft202012Validator.FORMAT_CHECKER
    )


@pytest.fixture
async def pool() -> AsyncIterator[asyncpg.Pool]:
    pool = await asyncpg.create_pool(DATABASE_URL, min_size=1, max_size=4)
    yield pool
    await pool.close()


class Turmas:
    """Turmas novas por teste, gravadas direto no banco (sem depender da API de Vagas)."""

    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool
        self.ids: list[str] = []

    def novo_id(self) -> str:
        self.ids.append(f"T-{uuid.uuid4().hex[:12]}")
        return self.ids[-1]

    async def criar(self, vagas: int, capacidade: int | None = None) -> str:
        turma_id = self.novo_id()
        await self._pool.execute(
            "INSERT INTO turmas (id, nome, capacidade, vagas) VALUES ($1, $2, $3, $4)",
            turma_id,
            "Turma de teste",
            capacidade or max(vagas, 1),
            vagas,
        )
        return turma_id

    async def apagar(self) -> None:
        await self._pool.execute(
            "DELETE FROM outbox WHERE payload->'dados'->>'turma_id' = ANY($1::text[])", self.ids
        )
        await self._pool.execute(
            "DELETE FROM matriculas WHERE turma_id = ANY($1::text[])", self.ids
        )
        await self._pool.execute("DELETE FROM turmas WHERE id = ANY($1::text[])", self.ids)


@pytest.fixture
async def turmas(pool) -> AsyncIterator[Turmas]:
    turmas = Turmas(pool)
    yield turmas
    await turmas.apagar()


def _pedido(turma_id: str, aluno_id: str | None = None) -> PedidoMatricula:
    return PedidoMatricula(
        pedido_id=uuid.uuid4(),
        aluno_id=aluno_id or f"aluno{uuid.uuid4().int % 10_000:04d}",
        turma_id=turma_id,
        criado_em=datetime.now(UTC),
    )


async def _turma(pool: asyncpg.Pool, turma_id: str) -> tuple[int, int]:
    linha = await pool.fetchrow("SELECT vagas, versao FROM turmas WHERE id = $1", turma_id)
    return linha["vagas"], linha["versao"]


async def _matriculas(pool: asyncpg.Pool, turma_id: str) -> list[dict]:
    linhas = await pool.fetch(
        "SELECT pedido_id::text, aluno_id FROM matriculas WHERE turma_id = $1", turma_id
    )
    return [dict(linha) for linha in linhas]


async def _eventos(pool: asyncpg.Pool, turma_id: str) -> list[dict]:
    linhas = await pool.fetch(
        "SELECT evento_id::text, tipo, payload FROM outbox "
        "WHERE payload->'dados'->>'turma_id' = $1 ORDER BY id",
        turma_id,
    )
    eventos = []
    for linha in linhas:
        payload = json.loads(linha["payload"])
        # A linha do outbox guarda o envelope completo; o relay publica o payload sem mudar.
        assert (linha["evento_id"], linha["tipo"]) == (payload["evento_id"], payload["tipo"])
        _validar(payload, payload["tipo"])
        eventos.append(payload)
    return eventos


# ---------- Transação (ADR-001) ----------


async def test_com_vaga_desconta_grava_matricula_e_confirmada(pool, turmas):
    turma_id = await turmas.criar(vagas=40)
    pedido = _pedido(turma_id)

    resultado = await Processador(pool).efetivar(pedido)

    assert resultado == Resultado(Desfecho.CONFIRMADA)
    assert await _turma(pool, turma_id) == (39, 2)
    assert await _matriculas(pool, turma_id) == [
        {"pedido_id": str(pedido.pedido_id), "aluno_id": pedido.aluno_id}
    ]
    [evento] = await _eventos(pool, turma_id)
    assert evento["tipo"] == "matricula_confirmada"
    assert evento["dados"] == {
        "pedido_id": str(pedido.pedido_id),
        "aluno_id": pedido.aluno_id,
        "turma_id": turma_id,
        "vagas_restantes": 39,
        "versao": 2,
    }


async def test_sem_vaga_recusa_sem_mudar_a_turma(pool, turmas):
    turma_id = await turmas.criar(vagas=0, capacidade=30)

    resultado = await Processador(pool).efetivar(_pedido(turma_id))

    assert resultado == Resultado(Desfecho.RECUSADA, Motivo.SEM_VAGA)
    assert await _turma(pool, turma_id) == (0, 1)
    assert await _matriculas(pool, turma_id) == []
    [evento] = await _eventos(pool, turma_id)
    assert (evento["tipo"], evento["dados"]["motivo"]) == ("matricula_recusada", "sem_vaga")


async def test_turma_inexistente_recusa(pool, turmas):
    turma_id = turmas.novo_id()  # registrado só para a limpeza do outbox

    resultado = await Processador(pool).efetivar(_pedido(turma_id))

    assert resultado == Resultado(Desfecho.RECUSADA, Motivo.TURMA_INEXISTENTE)
    [evento] = await _eventos(pool, turma_id)
    assert evento["dados"]["motivo"] == "turma_inexistente"


async def test_reentrega_do_mesmo_pedido_nao_duplica_nem_vira_recusa(pool, turmas):
    turma_id = await turmas.criar(vagas=1)
    pedido = _pedido(turma_id)
    processador = Processador(pool)
    await processador.efetivar(pedido)

    # A turma lotou com o próprio pedido: o UPDATE condicional afeta 0 linhas na reentrega,
    # e mesmo assim ela não pode virar matricula_recusada por sem_vaga.
    resultado = await processador.efetivar(pedido)

    assert resultado == Resultado(Desfecho.REENTREGA)
    assert await _turma(pool, turma_id) == (0, 2)
    assert len(await _matriculas(pool, turma_id)) == 1
    assert [e["tipo"] for e in await _eventos(pool, turma_id)] == ["matricula_confirmada"]


async def test_reentrega_com_vaga_sobrando_devolve_a_vaga(pool, turmas):
    turma_id = await turmas.criar(vagas=10)
    pedido = _pedido(turma_id)
    processador = Processador(pool)
    await processador.efetivar(pedido)

    resultado = await processador.efetivar(pedido)  # UNIQUE violado: rollback do desconto

    assert resultado == Resultado(Desfecho.REENTREGA)
    assert await _turma(pool, turma_id) == (9, 2)
    assert len(await _matriculas(pool, turma_id)) == 1
    assert len(await _eventos(pool, turma_id)) == 1


async def test_reentrega_de_pedido_recusado_nao_duplica_o_evento(pool, turmas):
    turma_id = await turmas.criar(vagas=0, capacidade=5)
    pedido = _pedido(turma_id)
    processador = Processador(pool)

    await processador.efetivar(pedido)
    await processador.efetivar(pedido)

    assert len(await _eventos(pool, turma_id)) == 1


async def test_outro_pedido_do_mesmo_aluno_e_recusado_sem_descontar_a_vaga(pool, turmas):
    turma_id = await turmas.criar(vagas=10)
    primeiro, segundo = _pedido(turma_id, "aluno0042"), _pedido(turma_id, "aluno0042")
    processador = Processador(pool)
    await processador.efetivar(primeiro)

    resultado = await processador.efetivar(segundo)

    assert resultado == Resultado(Desfecho.RECUSADA, Motivo.JA_MATRICULADO)
    assert await _turma(pool, turma_id) == (9, 2)
    assert await _matriculas(pool, turma_id) == [
        {"pedido_id": str(primeiro.pedido_id), "aluno_id": "aluno0042"}
    ]
    recusa = (await _eventos(pool, turma_id))[-1]
    assert recusa["dados"] == {
        "pedido_id": str(segundo.pedido_id),
        "aluno_id": "aluno0042",
        "turma_id": turma_id,
        "motivo": "ja_matriculado",
    }


async def test_outro_pedido_do_mesmo_aluno_com_turma_lotada_e_ja_matriculado(pool, turmas):
    turma_id = await turmas.criar(vagas=1)
    processador = Processador(pool)
    await processador.efetivar(_pedido(turma_id, "aluno0042"))

    resultado = await processador.efetivar(_pedido(turma_id, "aluno0042"))

    assert resultado == Resultado(Desfecho.RECUSADA, Motivo.JA_MATRICULADO)


async def test_reentregas_concorrentes_nao_duplicam(turmas):
    """50 pedidos, cada um entregue duas vezes ao mesmo tempo, para 10 vagas."""
    turma_id = await turmas.criar(vagas=10)
    pedidos = [_pedido(turma_id, f"aluno{i:04d}") for i in range(50)]
    pools = [await asyncpg.create_pool(DATABASE_URL, min_size=4, max_size=4) for _ in range(2)]
    try:
        processadores = [Processador(p) for p in pools]
        resultados = await asyncio.gather(
            *(processadores[i % 2].efetivar(p) for p in pedidos for i in range(2))
        )
        pool = pools[0]

        assert await _turma(pool, turma_id) == (0, 11)
        assert len(await _matriculas(pool, turma_id)) == 10
        eventos = await _eventos(pool, turma_id)
        assert len(eventos) == 50  # um evento por pedido, mesmo com a entrega dupla
        assert Counter(e["tipo"] for e in eventos) == {
            "matricula_confirmada": 10,
            "matricula_recusada": 40,
        }
        assert Counter(r.desfecho for r in resultados)[Desfecho.CONFIRMADA] == 10
    finally:
        for p in pools:
            await p.close()


class MensagemFalsa:
    def __init__(self, corpo: bytes, ao_dar_ack) -> None:
        self.body = corpo
        self.message_id = "m1"
        self.nacks: list[bool] = []
        self._ao_dar_ack = ao_dar_ack

    async def ack(self) -> None:
        await self._ao_dar_ack()

    async def nack(self, requeue: bool = True) -> None:
        self.nacks.append(requeue)


async def test_ack_so_depois_do_commit(pool, turmas):
    turma_id = await turmas.criar(vagas=5)
    pedido = _pedido(turma_id)
    vistos_no_ack: list[tuple[int, int]] = []
    observador = await asyncpg.connect(DATABASE_URL)

    async def ao_dar_ack() -> None:
        # Outra conexão só enxerga o que já foi commitado.
        vistos_no_ack.append(
            (
                await observador.fetchval(
                    "SELECT count(*) FROM matriculas WHERE pedido_id = $1", pedido.pedido_id
                ),
                await observador.fetchval(
                    "SELECT count(*) FROM outbox WHERE payload->'dados'->>'pedido_id' = $1",
                    str(pedido.pedido_id),
                ),
            )
        )

    try:
        mensagem = MensagemFalsa(pedido.model_dump_json().encode(), ao_dar_ack)
        await processar(mensagem, Processador(pool).efetivar, espera_base_s=0)
    finally:
        await observador.close()

    assert vistos_no_ack == [(1, 1)]
    assert mensagem.nacks == []


# ---------- Pelo RabbitMQ ----------


class FilaDeTeste:
    def __init__(self, canal: aio_pika.abc.AbstractChannel) -> None:
        self.canal = canal
        sufixo = uuid.uuid4().hex[:12]
        self.nome = f"teste.vagas-worker.{sufixo}"
        self.dlq = f"{self.nome}.dlq"

    async def criar(self) -> None:
        # Fila e DLQ só deste teste, dead-letter pelo exchange padrão: mesmo efeito de
        # matriculas.pedidos -> matriculas.dlx -> matriculas.pedidos.dlq, sem tocar nelas.
        # Duráveis porque o RabbitMQ 4 recusa fila transiente não exclusiva; o x-expires
        # apaga as duas se o teste morrer antes de `apagar`.
        expira = {"x-expires": 10 * 60 * 1000}
        await self.canal.declare_queue(self.dlq, durable=True, arguments=expira)
        await self.canal.declare_queue(
            self.nome,
            durable=True,
            arguments={
                **expira,
                "x-dead-letter-exchange": "",
                "x-dead-letter-routing-key": self.dlq,
            },
        )

    async def apagar(self) -> None:
        for nome in (self.nome, self.dlq):
            await self.canal.queue_delete(nome)

    async def publicar(self, corpo: bytes, message_id: str) -> None:
        await self.canal.default_exchange.publish(
            aio_pika.Message(
                corpo,
                content_type="application/json",
                delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
                message_id=message_id,
            ),
            routing_key=self.nome,
        )

    async def consumidores(self) -> int:
        fila = await self.canal.declare_queue(self.nome, passive=True)
        return fila.declaration_result.consumer_count


@pytest.fixture
async def fila() -> AsyncIterator[FilaDeTeste]:
    conexao = await aio_pika.connect(RABBITMQ_URL)
    fila = FilaDeTeste(await conexao.channel())
    await fila.criar()
    yield fila
    await fila.apagar()
    await conexao.close()


@pytest.fixture
async def consumidores(fila: FilaDeTeste):
    """Inicia N consumidores, cada um com a própria conexão AMQP e o próprio pool asyncpg."""
    tarefas: list[asyncio.Task] = []

    async def iniciar(n: int, prefetch: int = 10) -> Config:
        config = Config(DATABASE_URL, RABBITMQ_URL, prefetch=prefetch, fila=fila.nome)
        tarefas.extend(
            asyncio.create_task(executar(config, espera_reconexao_s=0.2)) for _ in range(n)
        )
        await _esperar(lambda: _igual(fila.consumidores(), n))
        return config

    yield iniciar
    for tarefa in tarefas:
        tarefa.cancel()
    for tarefa in tarefas:
        with pytest.raises(asyncio.CancelledError):
            await tarefa


async def _igual(valor, esperado) -> bool:
    return await valor == esperado


async def _esperar(condicao, timeout_s: float = 30):
    async with asyncio.timeout(timeout_s):
        while not (resultado := await condicao()):
            await asyncio.sleep(0.05)
    return resultado


async def _prefetch_dos_consumidores(fila: str, quantos: int) -> list[int]:
    """Lê o prefetch de cada consumidor da fila na API HTTP de gerenciamento do RabbitMQ."""
    url = urlsplit(RABBITMQ_URL)
    endereco = f"http://{url.hostname}:15672/api/queues/%2F/{quote(fila, safe='')}"

    async with httpx.AsyncClient(auth=(url.username, url.password)) as cliente:

        async def consumidores_nas_estatisticas() -> list[dict] | None:
            # As estatísticas da API de gerenciamento são coletadas a cada ~5 s.
            resposta = await cliente.get(endereco)
            resposta.raise_for_status()
            detalhes = resposta.json().get("consumer_details", [])
            return detalhes if len(detalhes) == quantos else None

        detalhes = await _esperar(consumidores_nas_estatisticas)
    return [c["prefetch_count"] for c in detalhes]


async def test_concorrencia_500_pedidos_200_vagas_com_4_consumidores(
    pool, turmas, fila, consumidores
):
    """Critério de sucesso 1: zero overbooking e zero duplicata com Competing Consumers."""
    turma_id = await turmas.criar(vagas=200)
    config = await consumidores(4, prefetch=10)
    assert await _prefetch_dos_consumidores(fila.nome, 4) == [config.prefetch] * 4
    pedidos = [_pedido(turma_id, f"aluno{i:04d}") for i in range(500)]
    for pedido in pedidos:
        corpo = pedido.model_dump_json().encode()
        _validar(json.loads(corpo), "pedido_matricula")
        await fila.publicar(corpo, str(pedido.pedido_id))

    async def todos_com_evento() -> bool:
        return (
            await pool.fetchval(
                "SELECT count(*) FROM outbox WHERE payload->'dados'->>'turma_id' = $1", turma_id
            )
            >= 500
        )

    await _esperar(todos_com_evento)

    assert await _turma(pool, turma_id) == (0, 201)
    matriculas = await _matriculas(pool, turma_id)
    assert len(matriculas) == 200
    assert len({m["aluno_id"] for m in matriculas}) == 200

    eventos = await _eventos(pool, turma_id)
    assert len(eventos) == 500
    assert {e["dados"]["pedido_id"] for e in eventos} == {str(p.pedido_id) for p in pedidos}
    confirmadas = [e["dados"] for e in eventos if e["tipo"] == "matricula_confirmada"]
    recusadas = [e["dados"] for e in eventos if e["tipo"] == "matricula_recusada"]
    assert len(confirmadas) == 200
    assert len(recusadas) == 300
    assert {r["motivo"] for r in recusadas} == {"sem_vaga"}
    assert {c["pedido_id"] for c in confirmadas} == {m["pedido_id"] for m in matriculas}
    # O RETURNING de cada transação vê um estado diferente da turma: cada valor aparece uma vez.
    assert sorted(c["vagas_restantes"] for c in confirmadas) == list(range(200))
    assert sorted(c["versao"] for c in confirmadas) == list(range(2, 202))

    async def fila_vazia() -> bool:
        declarada = await fila.canal.declare_queue(fila.nome, passive=True)
        return declarada.declaration_result.message_count == 0

    await _esperar(fila_vazia)
    dlq = await fila.canal.declare_queue(fila.dlq, passive=True)
    assert dlq.declaration_result.message_count == 0


async def test_pedido_invalido_vai_para_a_dlq(fila, consumidores):
    await consumidores(1)
    message_id = f"invalido-{uuid.uuid4()}"

    await fila.publicar(b"nao e json", message_id)

    dlq = await fila.canal.get_queue(fila.dlq, ensure=False)

    async def buscar_na_dlq():
        return await dlq.get(no_ack=True, fail=False)

    mensagem = await _esperar(buscar_na_dlq, timeout_s=10)
    assert (mensagem.message_id, mensagem.body) == (message_id, b"nao e json")
    assert mensagem.headers["x-first-death-reason"] == "rejected"
