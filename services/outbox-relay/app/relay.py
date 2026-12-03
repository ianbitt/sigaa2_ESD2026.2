"""Publicação at-least-once do outbox, com locks mantidos até o commit."""

import asyncio
import logging
import os
from contextlib import asynccontextmanager, suppress

import aio_pika
import asyncpg

log = logging.getLogger(__name__)
SELECIONAR = """SELECT id, evento_id, tipo, payload FROM outbox
WHERE publicado_em IS NULL ORDER BY id LIMIT $1 FOR UPDATE SKIP LOCKED"""


async def publicar_lote(pool, publicar, tamanho=100):
    publicados = 0
    falhou = False
    async with pool.acquire() as conexao, conexao.transaction():
        linhas = await conexao.fetch(SELECIONAR, tamanho)
        for linha in linhas:
            try:
                await publicar(linha)
            except Exception:
                # A falha do broker não aborta a transação PostgreSQL: persista a tentativa.
                await conexao.execute(
                    "UPDATE outbox SET tentativas = tentativas + 1 WHERE id = $1", linha["id"]
                )
                log.warning("falha ao publicar evento %s", linha["evento_id"], exc_info=True)
                falhou = True
                break
            await conexao.execute(
                "UPDATE outbox SET publicado_em = now() WHERE id = $1", linha["id"]
            )
            publicados += 1
    return publicados, falhou


class Publicador:
    def __init__(self, url):
        self.url = url
        self.conexao = None
        self.exchange = None

    async def fechar(self):
        if self.conexao is not None:
            await self.conexao.close()
        self.conexao = self.exchange = None

    async def publicar(self, linha):
        try:
            if self.exchange is None:
                self.conexao = await aio_pika.connect(self.url, timeout=5)
                canal = await self.conexao.channel(publisher_confirms=True, on_return_raises=True)
                self.exchange = await canal.get_exchange("matriculas.eventos", ensure=False)
            confirmacao = await self.exchange.publish(
                aio_pika.Message(
                    body=linha["payload"].encode("utf-8"),
                    content_type="application/json",
                    message_id=str(linha["evento_id"]),
                    delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
                ),
                routing_key=linha["tipo"],
                mandatory=True,
                timeout=5,
            )
            if not isinstance(confirmacao, aio_pika.abc.aiormq.spec.Basic.Ack):
                raise RuntimeError("Publicação sem confirmação positiva")
        except Exception:
            await self.fechar()
            raise


async def executar():
    atraso = 0.2
    while True:
        pool = None
        publicador = Publicador(
            os.getenv("RABBITMQ_URL", "amqp://matricula:matricula@rabbitmq:5672/")
        )
        try:
            pool = await asyncpg.create_pool(
                os.getenv("DATABASE_URL", "postgresql://vagas_user:vagas@postgres:5432/vagas"),
                min_size=1,
                max_size=2,
            )
            while True:
                quantidade, falhou = await publicar_lote(pool, publicador.publicar)
                if falhou:
                    await asyncio.sleep(atraso)
                    atraso = min(atraso * 2, 30)
                else:
                    atraso = 0.2
                    if not quantidade:
                        await asyncio.sleep(0.2)
        except Exception:
            log.exception("relay indisponível; reconectando")
        finally:
            await publicador.fechar()
            if pool is not None:
                await pool.close()
        await asyncio.sleep(atraso)
        atraso = min(atraso * 2, 30)


@asynccontextmanager
async def lifespan(app):
    tarefa = asyncio.create_task(executar())
    try:
        yield
    finally:
        tarefa.cancel()
        with suppress(asyncio.CancelledError):
            await tarefa
