import asyncio
import json
import os
from contextlib import suppress
from functools import partial
from pathlib import Path
from uuid import uuid4

import aio_pika
import httpx
import jsonschema
import pytest

from app.circuit_breaker import CircuitBreaker
from app.consumidor import atender, drenar_retry, guardar_retry, processar

RAIZ = Path(__file__).resolve().parents[3]


async def publicar(canal, fila, corpo, evento_id):
    await canal.default_exchange.publish(
        aio_pika.Message(
            body=corpo, message_id=evento_id, delivery_mode=2, content_type="application/json"
        ),
        routing_key=fila,
    )


@pytest.mark.integracao
@pytest.mark.parametrize("gatilho", ["periodico", "novo_email"])
async def test_retry_persistente_recupera_cinquenta_sem_misturar_invalidos(gatilho):
    url = os.getenv("RABBITMQ_URL", "amqp://matricula:matricula@localhost:5672/")
    conexao = await aio_pika.connect(url)
    canal = await conexao.channel(publisher_confirms=True, on_return_raises=True)
    nomes = ("notificacao.eventos", "notificacao.eventos.retry", "notificacao.eventos.dlq")
    filas = [await canal.get_queue(nome, ensure=False) for nome in nomes]
    ids = set()
    tarefa = None
    fora = True
    cair_apos_um = False
    enviados = {}
    chamadas = 0
    invalido_id = str(uuid4())
    ids.add(invalido_id)

    def provedor(request):
        nonlocal chamadas
        chamadas += 1
        if fora or (cair_apos_um and enviados):
            return httpx.Response(503)
        dados = json.loads(request.content)
        enviados.setdefault(dados["chave_idempotencia"], dados)
        return httpx.Response(202)

    try:
        # Estes testes usam a topologia do contrato em infraestrutura exclusiva.
        # Nunca apagam uma mensagem de outro teste/usuário.
        for fila in filas:
            existente = await fila.get(fail=False)
            if existente:
                await existente.nack(requeue=True)
                pytest.fail(f"A fila {fila.name} precisa estar vazia antes deste teste")

        async with httpx.AsyncClient(
            base_url="http://email", transport=httpx.MockTransport(provedor)
        ) as cliente:
            breaker = CircuitBreaker(recuperacao_s=0)
            guardar = partial(guardar_retry, canal.default_exchange)
            for i in range(50):
                tipo = "matricula_confirmada" if i % 2 == 0 else "matricula_recusada"
                evento = json.loads((RAIZ / f"contracts/exemplos/{tipo}.json").read_text())
                evento["evento_id"] = str(uuid4())
                schema = json.loads((RAIZ / f"contracts/mensagens/{tipo}.schema.json").read_text())
                jsonschema.validate(evento, schema, format_checker=jsonschema.FormatChecker())
                ids.add(evento["evento_id"])
                await publicar(canal, nomes[0], json.dumps(evento).encode(), evento["evento_id"])
                msg = await filas[0].get()
                assert await processar(msg, cliente, breaker, guardar, espera_base_s=0) == "retry"

            # Supera o antigo limite sem mandar nenhuma falha temporária à DLQ.
            for _ in range(6):
                assert not await drenar_retry(filas[1], cliente, breaker, guardar)
            assert chamadas >= 11
            assert not enviados
            assert await filas[2].get(fail=False) is None

            # Um envio funciona, mas o provedor cai no meio do lote: mantém o restante.
            fora, cair_apos_um = False, True
            assert not await drenar_retry(filas[1], cliente, breaker, guardar)
            assert len(enviados) == 1

            # Confirma que inválidos dentro do retry são separados na DLQ.
            await publicar(canal, nomes[1], b"invalido", invalido_id)
            # Conexão nova simula reinício da Notificação; pendências vivem no broker.
            await conexao.close()
            conexao = await aio_pika.connect(url)
            canal = await conexao.channel(publisher_confirms=True, on_return_raises=True)
            await canal.set_qos(prefetch_count=10)
            filas = [await canal.get_queue(nome, ensure=False) for nome in nomes]
            guardar = partial(guardar_retry, canal.default_exchange)
            breaker = CircuitBreaker(recuperacao_s=0)
            cair_apos_um = False
            if gatilho == "novo_email":
                # Duplicata legítima: dispara retry, mas o provedor não duplica o e-mail.
                evento_id = next(iter(enviados))
                evento = json.loads(
                    (RAIZ / "contracts/exemplos/matricula_confirmada.json").read_text()
                )
                evento["evento_id"] = evento_id
                await publicar(canal, nomes[0], json.dumps(evento).encode(), evento_id)
            tarefa = asyncio.create_task(
                atender(
                    filas[0],
                    filas[1],
                    cliente,
                    breaker,
                    guardar,
                    intervalo_s=3600 if gatilho == "novo_email" else 0.01,
                )
            )
            async with asyncio.timeout(15):
                while len(enviados) < 50:
                    if tarefa.done():
                        await tarefa
                    await asyncio.sleep(0.01)
                while (rejeitada := await filas[2].get(fail=False)) is None:
                    if tarefa.done():
                        await tarefa
                    await asyncio.sleep(0.01)
            assert rejeitada.message_id == invalido_id
            assert rejeitada.headers["x-first-death-reason"] == "rejected"
            await rejeitada.ack()
            assert set(enviados) == ids - {invalido_id}
            assert breaker.estado == "fechado"
            assert await filas[1].get(fail=False) is None
            assert await filas[2].get(fail=False) is None
    finally:
        if tarefa:
            tarefa.cancel()
            with suppress(asyncio.CancelledError):
                await tarefa
        await conexao.close()
        # Limpeza por ids próprios, inclusive após uma asserção falhar.
        limpeza = await aio_pika.connect(url)
        async with limpeza:
            canal_limpeza = await limpeza.channel()
            for nome in nomes:
                fila = await canal_limpeza.get_queue(nome, ensure=False)
                while msg := await fila.get(fail=False):
                    if msg.message_id not in ids:
                        await msg.nack(requeue=True)
                        break
                    await msg.ack()
