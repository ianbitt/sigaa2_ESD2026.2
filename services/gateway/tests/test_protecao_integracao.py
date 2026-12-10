"""Rate limit do Gateway contra o Redis real.

Localmente: `docker compose up -d --wait redis` e `pytest -m integracao`. Cada teste
usa um aluno com id único e apaga a própria chave `rl:` no fim.
"""

import os
import time
import uuid
from collections.abc import AsyncIterator

import httpx
import jwt
import pytest
import redis.asyncio as redis

from app.main import DESTINOS, app, lifespan
from app.protecao import ContadorRedis

pytestmark = pytest.mark.integracao

REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
SEGREDO = "segredo-de-teste-do-gateway-com-32-bytes"
SEGUNDO = 1_800_000_000


@pytest.fixture
async def cliente_redis() -> AsyncIterator[redis.Redis]:
    cliente = redis.from_url(REDIS_URL)
    yield cliente
    await cliente.aclose()


@pytest.fixture
async def aluno(cliente_redis) -> AsyncIterator[str]:
    aluno = f"aluno{uuid.uuid4().int % 10**12}"
    yield aluno
    await cliente_redis.delete(f"rl:{aluno}:{SEGUNDO}")


def _auth(sub: str) -> dict[str, str]:
    claims = {"sub": sub, "role": "aluno", "iss": "identidade", "exp": int(time.time()) + 3600}
    return {"Authorization": f"Bearer {jwt.encode(claims, SEGREDO, algorithm='HS256')}"}


@pytest.fixture
async def gateway(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[httpx.AsyncClient]:
    monkeypatch.setenv("JWT_SECRET", SEGREDO)
    monkeypatch.setenv("REDIS_URL", REDIS_URL)
    monkeypatch.setenv("RATE_LIMIT_POR_SEGUNDO", "2")
    for variavel, _ in DESTINOS.values():
        monkeypatch.delenv(variavel, raising=False)
    app.state.transport = httpx.MockTransport(lambda _: httpx.Response(200, json=[]))
    try:
        async with lifespan(app):
            app.state.protecoes.relogio = lambda: SEGUNDO
            transporte = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transporte, base_url="http://gateway") as c:
                yield c
    finally:
        del app.state.transport


async def test_contador_por_aluno_e_segundo_com_ttl_de_2s(gateway, cliente_redis, aluno):
    respostas = [await gateway.get("/turmas", headers=_auth(aluno)) for _ in range(3)]

    assert [r.status_code for r in respostas] == [200, 200, 429]
    chave = f"rl:{aluno}:{SEGUNDO}"
    assert int(await cliente_redis.get(chave)) == 3
    assert 1 <= await cliente_redis.ttl(chave) <= 2


async def test_token_validado_uma_vez_com_o_rate_limit_no_redis(
    gateway, cliente_redis, aluno, monkeypatch
):
    chamadas = []
    decode_original = jwt.decode

    def decode_contando(*args, **kwargs):
        chamadas.append(1)
        return decode_original(*args, **kwargs)

    monkeypatch.setattr(jwt, "decode", decode_contando)

    resposta = await gateway.get("/turmas", headers=_auth(aluno))

    assert resposta.status_code == 200
    assert len(chamadas) == 1
    assert int(await cliente_redis.get(f"rl:{aluno}:{SEGUNDO}")) == 1


async def test_contador_redis_incrementa_e_poe_ttl_na_mesma_transacao(cliente_redis, aluno):
    contador = ContadorRedis(cliente_redis)
    chave = f"rl:{aluno}:{SEGUNDO}"

    assert [await contador.incrementar(chave) for _ in range(3)] == [1, 2, 3]
    assert 1 <= await cliente_redis.ttl(chave) <= 2


async def test_redis_fora_do_ar_deixa_a_requisicao_passar(monkeypatch, gateway, aluno):
    # Porta 1: nada escuta ali, então a conexão é recusada na hora, como um Redis caído.
    fora = redis.from_url("redis://localhost:1/0", socket_connect_timeout=0.2)
    app.state.protecoes.contador = ContadorRedis(fora)
    try:
        respostas = [await gateway.get("/turmas", headers=_auth(aluno)) for _ in range(3)]
    finally:
        await fora.aclose()

    assert [r.status_code for r in respostas] == [200, 200, 200]
