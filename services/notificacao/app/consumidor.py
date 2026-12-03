"""Consumo serial com ack manual, retry limitado e DLQ conforme o contrato."""

import asyncio
import logging
import os
from contextlib import asynccontextmanager, suppress

import aio_pika
import httpx
from pydantic import ValidationError

from app.circuit_breaker import CircuitBreaker
from app.email import EVENTO, FalhaPermanente, enviar

log = logging.getLogger(__name__)


async def processar(mensagem, cliente, breaker, espera_base_s=0.2):
    try:
        evento = EVENTO.validate_json(mensagem.body)
    except ValidationError:
        await mensagem.nack(requeue=False)
        return
    for tentativa in range(5):
        # A espera com circuito aberto não consome uma tentativa de envio.
        await breaker.aguardar()
        try:
            await enviar(cliente, evento)
        except FalhaPermanente:
            await mensagem.nack(requeue=False)
            return
        except httpx.HTTPError:
            breaker.falha()
            if tentativa == 4:
                # Contrato exige DLQ após cinco falhas; diverge da issue #8 para queda longa.
                await mensagem.nack(requeue=False)
                return
            await asyncio.sleep(espera_base_s * 2**tentativa)
        else:
            breaker.sucesso()
            await mensagem.ack()
            return


async def executar():
    breaker = CircuitBreaker()
    while True:
        try:
            conexao = await aio_pika.connect(
                os.getenv("RABBITMQ_URL", "amqp://matricula:matricula@rabbitmq:5672/"), timeout=5
            )
            async with (
                conexao,
                httpx.AsyncClient(
                    base_url=os.getenv("EMAIL_URL", "http://provedor-email:8000"),
                    timeout=5,
                ) as cliente,
            ):
                canal = await conexao.channel()
                await canal.set_qos(prefetch_count=int(os.getenv("PREFETCH", "10")))
                fila = await canal.get_queue("notificacao.eventos", ensure=False)
                async with fila.iterator() as mensagens:
                    async for mensagem in mensagens:
                        await processar(mensagem, cliente, breaker)
        except Exception:
            log.exception("consumidor indisponível; reconectando")
        await asyncio.sleep(2)


@asynccontextmanager
async def lifespan(app):
    tarefa = asyncio.create_task(executar())
    try:
        yield
    finally:
        tarefa.cancel()
        with suppress(asyncio.CancelledError):
            await tarefa
