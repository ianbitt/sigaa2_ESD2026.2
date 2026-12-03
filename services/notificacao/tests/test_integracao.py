import asyncio
import json
import os
from pathlib import Path
from uuid import uuid4

import aio_pika
import httpx
import pytest

from app.circuit_breaker import CircuitBreaker
from app.consumidor import processar

RAIZ = Path(__file__).resolve().parents[3]


@pytest.mark.integracao
async def test_cinquenta_eventos_recuperacao_e_dlq():
    conexao = await aio_pika.connect(
        os.getenv("RABBITMQ_URL", "amqp://matricula:matricula@localhost:5672/")
    )
    async with conexao:
        canal = await conexao.channel(publisher_confirms=True)
        await canal.set_qos(prefetch_count=10)
        fila = await canal.get_queue("notificacao.eventos", ensure=False)
        dlq = await canal.get_queue("notificacao.eventos.dlq", ensure=False)
        eventos = []
        recebidos = {}
        chamadas = 0
        breaker = CircuitBreaker(recuperacao_s=0)

        def provedor(request):
            nonlocal chamadas
            chamadas += 1
            # Recuperação controlada após a abertura; não promete sobreviver a queda ilimitada.
            if chamadas <= 3:
                return httpx.Response(503)
            assert breaker.estado in ("meio-aberto", "fechado")
            dados = json.loads(request.content)
            recebidos.setdefault(dados["chave_idempotencia"], dados)
            return httpx.Response(202)

        for _ in range(50):
            evento = json.loads((RAIZ / "contracts/exemplos/matricula_confirmada.json").read_text())
            evento["evento_id"] = str(uuid4())
            eventos.append(evento)
            await canal.default_exchange.publish(
                aio_pika.Message(
                    body=json.dumps(evento).encode(),
                    message_id=evento["evento_id"],
                    delivery_mode=2,
                    content_type="application/json",
                ),
                routing_key=fila.name,
            )
        async with httpx.AsyncClient(
            base_url="http://email", transport=httpx.MockTransport(provedor)
        ) as cliente:
            for _ in eventos:
                msg = await fila.get(timeout=5)
                await processar(msg, cliente, breaker, espera_base_s=0)
            assert len(recebidos) == 50
            assert await dlq.get(fail=False) is None
            # O RabbitMQ real deve encaminhar rejeições permanentes à DLQ.
            await canal.default_exchange.publish(
                aio_pika.Message(body=b"invalido"), routing_key=fila.name
            )
            msg = await fila.get(timeout=5)
            await processar(msg, cliente, breaker)
            async with asyncio.timeout(5):
                while (rejeitada := await dlq.get(fail=False)) is None:
                    await asyncio.sleep(0.01)
            assert rejeitada.headers["x-first-death-reason"] == "rejected"
            await rejeitada.ack()
