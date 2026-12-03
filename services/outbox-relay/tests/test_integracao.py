import asyncio
import json
import os
from pathlib import Path
from uuid import uuid4

import aio_pika
import asyncpg
import jsonschema
import pytest

from app.relay import Publicador, publicar_lote

RAIZ = Path(__file__).resolve().parents[3]


@pytest.mark.integracao
async def test_duas_instancias_mil_eventos_e_recuperacao():
    pool = await asyncpg.create_pool(
        os.getenv("DATABASE_URL", "postgresql://vagas_user:vagas@localhost:5432/vagas")
    )
    url = os.getenv("RABBITMQ_URL", "amqp://matricula:matricula@localhost:5672/")
    conexao = await aio_pika.connect(url)
    canal = await conexao.channel()
    fila = await canal.get_queue("consulta.eventos", ensure=False)
    publicadores = [Publicador(url), Publicador(url)]
    eventos = {}
    try:
        exemplo = json.loads((RAIZ / "contracts/exemplos/turma_aberta.json").read_text())
        schema = json.loads((RAIZ / "contracts/mensagens/turma_aberta.schema.json").read_text())
        for _ in range(1000):
            evento = dict(exemplo, evento_id=str(uuid4()))
            jsonschema.validate(evento, schema)
            eventos[evento["evento_id"]] = evento
        async with pool.acquire() as banco:
            await banco.executemany(
                "INSERT INTO outbox (evento_id, tipo, payload) VALUES ($1, $2, $3)",
                [(chave, valor["tipo"], json.dumps(valor)) for chave, valor in eventos.items()],
            )
        indisponivel = Publicador("amqp://matricula:matricula@localhost:1/")
        assert await publicar_lote(pool, indisponivel.publicar) == (0, True)
        async with pool.acquire() as banco:
            assert (
                await banco.fetchval(
                    "SELECT sum(tentativas) FROM outbox WHERE evento_id = ANY($1::uuid[])",
                    list(eventos),
                )
                == 1
            )

        async def drenar(publicador):
            while True:
                quantidade, falhou = await publicar_lote(pool, publicador.publicar)
                assert not falhou
                if quantidade == 0:
                    return

        await asyncio.gather(*(drenar(p) for p in publicadores))
        recebidos = []
        while mensagem := await fila.get(fail=False, timeout=5):
            try:
                assert mensagem.message_id in eventos
                assert json.loads(mensagem.body) == eventos[mensagem.message_id]
                assert mensagem.delivery_mode == 2
                recebidos.append(mensagem.message_id)
            finally:
                await mensagem.ack()
        assert len(recebidos) == len(set(recebidos)) == 1000
        async with pool.acquire() as banco:
            assert (
                await banco.fetchval(
                    "SELECT count(*) FROM outbox WHERE evento_id = ANY($1::uuid[]) "
                    "AND publicado_em IS NOT NULL",
                    list(eventos),
                )
                == 1000
            )
    finally:
        async with pool.acquire() as banco:
            await banco.execute(
                "DELETE FROM outbox WHERE evento_id = ANY($1::uuid[])", list(eventos)
            )
        for publicador in publicadores:
            await publicador.fechar()
        await conexao.close()
        await pool.close()
