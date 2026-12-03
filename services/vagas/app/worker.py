"""Vagas worker: consome `matriculas.pedidos` (Competing Consumers, ADR-001).

Roda como container separado (serviço vagas-worker no docker-compose.yml, escalável com
`--scale vagas-worker=N`), com a mesma imagem da API de Vagas. O consumidor roda numa task
iniciada no lifespan do FastAPI; cada processo tem o próprio pool asyncpg e a própria
conexão com o RabbitMQ. A transação em si está em `app/processador.py`.
"""

import asyncio
import logging
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from typing import Protocol

import aio_pika
import asyncpg
from fastapi import FastAPI
from prometheus_fastapi_instrumentator import Instrumentator

from app.processador import PedidoInvalido, PedidoMatricula, Processador, interpretar

log = logging.getLogger(__name__)

SERVICE_NAME = os.getenv("SERVICE_NAME", "vagas-worker")
FILA = "matriculas.pedidos"
TENTATIVAS = 5


# ---------- Ack, retry e DLQ ----------


class Mensagem(Protocol):
    body: bytes
    message_id: str | None

    async def ack(self) -> None: ...

    async def nack(self, requeue: bool = True) -> None: ...


async def processar(
    mensagem: Mensagem,
    efetivar: Callable[[PedidoMatricula], Awaitable[object]],
    espera_base_s: float = 0.2,
) -> None:
    """Efetiva um pedido e decide o ack, seguindo as regras de retry e DLQ do contrato."""
    try:
        pedido = interpretar(mensagem.body)
    except PedidoInvalido:
        log.warning("pedido inválido %s enviado para a DLQ", mensagem.message_id, exc_info=True)
        await mensagem.nack(requeue=False)
        return

    for tentativa in range(1, TENTATIVAS + 1):
        try:
            await efetivar(pedido)
        except Exception:
            if tentativa == TENTATIVAS:
                log.exception("pedido %s falhou %d vezes; DLQ", pedido.pedido_id, TENTATIVAS)
                # Não usar requeue=True: no RabbitMQ 4 isso não conta para o x-delivery-limit
                # e a mensagem voltaria para a fila sem fim (ver docs/contratos.md).
                await mensagem.nack(requeue=False)
                return
            await asyncio.sleep(espera_base_s * 2 ** (tentativa - 1))
        else:
            # efetivar só retorna depois do COMMIT. Se o processo cair antes desta linha, o
            # RabbitMQ reentrega e a transação reconhece a reentrega (UNIQUE em matriculas).
            await mensagem.ack()
            return


# ---------- Consumidor ----------


@dataclass(frozen=True)
class Config:
    database_url: str
    rabbitmq_url: str
    prefetch: int = 10
    fila: str = FILA

    @classmethod
    def do_ambiente(cls) -> "Config":
        return cls(
            database_url=os.getenv(
                "DATABASE_URL", "postgresql://vagas_user:vagas@postgres:5432/vagas"
            ),
            rabbitmq_url=os.getenv("RABBITMQ_URL", "amqp://matricula:matricula@rabbitmq:5672/"),
            prefetch=int(os.getenv("PREFETCH", "10")),
        )


async def consumir(config: Config) -> None:
    """Conecta e consome até a conexão cair. Quem reconecta é `executar`."""
    # Uma mensagem por vez por processo: o paralelismo vem de escalar o vagas-worker.
    pool = await asyncpg.create_pool(config.database_url, min_size=1, max_size=2)
    conexao = await aio_pika.connect(config.rabbitmq_url)
    try:
        canal = await conexao.channel()
        await canal.set_qos(prefetch_count=config.prefetch)
        # ensure=False: a fila já existe (infra/rabbitmq/definitions.json); nenhum
        # serviço declara fila, nem passivamente.
        fila = await canal.get_queue(config.fila, ensure=False)
        processador = Processador(pool)
        log.info("consumindo %s", config.fila)
        async with fila.iterator() as mensagens:
            async for mensagem in mensagens:
                await processar(mensagem, processador.efetivar)
    finally:
        await conexao.close()
        await pool.close()


async def executar(config: Config, espera_reconexao_s: float = 2.0) -> None:
    # O worker sobe e responde /health mesmo com o broker ou o banco fora; o consumidor
    # fica tentando em segundo plano até conseguir.
    while True:
        try:
            await consumir(config)
        except Exception:
            log.exception("consumidor de %s caiu", config.fila)
        await asyncio.sleep(espera_reconexao_s)


@asynccontextmanager
async def consumidor_em_segundo_plano() -> AsyncIterator[None]:
    """Roda o consumidor numa task durante a vida do app (usado no lifespan)."""
    tarefa = asyncio.create_task(executar(Config.do_ambiente()))
    try:
        yield
    finally:
        tarefa.cancel()
        with suppress(asyncio.CancelledError):
            await tarefa


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    async with consumidor_em_segundo_plano():
        yield


app = FastAPI(title=SERVICE_NAME, lifespan=lifespan)

Instrumentator().instrument(app).expose(app, include_in_schema=False)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "service": SERVICE_NAME}
