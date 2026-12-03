"""Publicação de `pedido_matricula` em `matriculas.pedidos` (ver docs/contratos.md: Mensageria).

A fila é declarada em infra/rabbitmq/definitions.json: este módulo só publica, na
exchange padrão com routing key igual ao nome da fila.
"""

import json
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, Protocol

import aio_pika
from aio_pika.abc import AbstractChannel
from pamqp.commands import Basic

FILA = "matriculas.pedidos"

# O contrato não define variável para isso. Sem teto, um broker que parou de confirmar
# prenderia a requisição; estourado o prazo, a Inscrição responde 503 e libera a chave.
TIMEOUT_PUBLICACAO_S = 2.0


class MensagemNaoRoteada(Exception):
    pass


class Publicador(Protocol):
    async def publicar(self, pedido: dict[str, Any]) -> None: ...


class PublicadorRabbitMQ:
    def __init__(self, canal: AbstractChannel, fila: str = FILA) -> None:
        self._canal = canal
        self._fila = fila

    async def publicar(self, pedido: dict[str, Any]) -> None:
        """Retorna só depois do confirm do broker; qualquer falha propaga como exceção."""
        mensagem = aio_pika.Message(
            body=json.dumps(pedido, ensure_ascii=False).encode(),
            content_type="application/json",
            delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
            message_id=pedido["pedido_id"],
        )
        confirmacao = await self._canal.default_exchange.publish(
            mensagem, routing_key=self._fila, mandatory=True, timeout=TIMEOUT_PUBLICACAO_S
        )
        # Com mandatory, uma mensagem sem fila de destino é devolvida (basic.return) e o
        # publish retorna a mensagem devolvida em vez do Ack: sem este teste, a perda
        # passaria por sucesso.
        if not isinstance(confirmacao, Basic.Ack):
            raise MensagemNaoRoteada(f"o broker não roteou o pedido para {self._fila}")


@asynccontextmanager
async def publicador_em_funcionamento(fila: str = FILA) -> AsyncIterator[Publicador]:
    """Abre uma conexão e um canal com confirms, uma vez, para a vida do app."""
    conexao = await aio_pika.connect_robust(
        os.getenv("RABBITMQ_URL", "amqp://matricula:matricula@rabbitmq:5672/")
    )
    try:
        canal = await conexao.channel(publisher_confirms=True)
        yield PublicadorRabbitMQ(canal, fila)
    finally:
        await conexao.close()
