"""Notificações com retry persistente separado da DLQ de falhas permanentes."""

import asyncio
import logging
import os
import time
from contextlib import asynccontextmanager, suppress
from functools import partial

import aio_pika
import httpx
from pamqp.commands import Basic
from pydantic import ValidationError

from app.circuit_breaker import CircuitBreaker
from app.email import EVENTO, FalhaPermanente, enviar

log = logging.getLogger(__name__)
FILA_RETRY = "notificacao.eventos.retry"


async def guardar_retry(exchange, mensagem):
    # Confirma a cópia persistente antes de remover a origem. Queda entre os dois
    # passos pode duplicar a entrega; evento_id mantém o envio idempotente.
    confirmacao = await exchange.publish(
        aio_pika.Message(
            body=mensagem.body,
            message_id=str(EVENTO.validate_json(mensagem.body).evento_id),
            content_type="application/json",
            delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
        ),
        routing_key=FILA_RETRY,
        mandatory=True,
        timeout=5,
    )
    if not isinstance(confirmacao, Basic.Ack):
        raise RuntimeError("Retry não recebeu confirmação do broker")
    await mensagem.ack()


async def processar(mensagem, cliente, breaker, guardar, espera_base_s=0.2, origem_retry=False):
    try:
        evento = EVENTO.validate_json(mensagem.body)
    except ValidationError:
        await mensagem.nack(requeue=False)
        return "invalido"

    # Circuito já aberto: guarda novas mensagens sem pressionar o provedor.
    if breaker.estado == "aberto" and not origem_retry:
        await guardar(mensagem)
        return "retry"

    tentativas = 1 if origem_retry else 5
    for tentativa in range(tentativas):
        await breaker.aguardar()
        try:
            await enviar(cliente, evento)
        except FalhaPermanente:
            await mensagem.nack(requeue=False)
            return "invalido"
        except httpx.HTTPError:
            breaker.falha()
            if tentativa == tentativas - 1:
                await guardar(mensagem)
                return "retry"
            await asyncio.sleep(espera_base_s * 2**tentativa)
        else:
            breaker.sucesso()
            await mensagem.ack()
            return "enviado"


async def drenar_retry(fila, cliente, breaker, guardar, tamanho=10):
    """Uma tentativa por mensagem; interrompe o lote se o provedor falhar de novo."""
    for _ in range(tamanho):
        mensagem = await fila.get(fail=False, timeout=5)
        if mensagem is None:
            return False
        resultado = await processar(mensagem, cliente, breaker, guardar, origem_retry=True)
        if resultado == "retry":
            return False
    # Continua em outro lote, dando oportunidade às novas notificações.
    return True


async def atender(fila, retry, cliente, breaker, guardar, intervalo_s=5, tamanho=10):
    pendentes = asyncio.Queue()

    async def receber(mensagem):
        await pendentes.put(mensagem)

    consumidor = await fila.consume(receber, no_ack=False)
    proxima_tentativa = time.monotonic() + intervalo_s
    try:
        while not fila.channel.is_closed:
            reenviar = False
            try:
                mensagem = await asyncio.wait_for(pendentes.get(), timeout=0.2)
            except TimeoutError:
                pass
            else:
                resultado = await processar(mensagem, cliente, breaker, guardar)
                reenviar = resultado == "enviado"
            if reenviar or time.monotonic() >= proxima_tentativa:
                continuar = await drenar_retry(retry, cliente, breaker, guardar, tamanho)
                proxima_tentativa = time.monotonic() + (0 if continuar else intervalo_s)
    finally:
        if not fila.channel.is_closed:
            await fila.cancel(consumidor)
    # Quem abriu o canal o fecha; entregas sem ack voltam ao broker na desconexão.
    raise ConnectionError("Canal de notificações fechado")


async def executar():
    breaker = CircuitBreaker()
    intervalo = max(0.2, float(os.getenv("NOTIFICACAO_RETRY_INTERVALO_S", "5")))
    prefetch = max(1, int(os.getenv("PREFETCH", "10")))
    while True:
        try:
            conexao = await aio_pika.connect(
                os.getenv("RABBITMQ_URL", "amqp://matricula:matricula@rabbitmq:5672/"), timeout=5
            )
            async with (
                conexao,
                httpx.AsyncClient(
                    base_url=os.getenv("EMAIL_URL", "http://provedor-email:8000"), timeout=5
                ) as cliente,
            ):
                canal = await conexao.channel(publisher_confirms=True, on_return_raises=True)
                await canal.set_qos(prefetch_count=prefetch)
                fila = await canal.get_queue("notificacao.eventos", ensure=False)
                retry = await canal.get_queue(FILA_RETRY, ensure=False)

                guardar = partial(guardar_retry, canal.default_exchange)

                await atender(fila, retry, cliente, breaker, guardar, intervalo, prefetch)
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
