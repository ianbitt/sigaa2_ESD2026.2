import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import httpx
import jsonschema
import pytest

from app.circuit_breaker import CircuitBreaker
from app.consumidor import processar
from app.email import EVENTO

RAIZ = Path(__file__).resolve().parents[3]


def exemplo(tipo="matricula_confirmada"):
    return (RAIZ / f"contracts/exemplos/{tipo}.json").read_bytes()


def mensagem(corpo=None):
    return Mock(body=corpo or exemplo(), ack=AsyncMock(), nack=AsyncMock())


async def test_estados_breaker():
    breaker = CircuitBreaker(limite=2, recuperacao_s=0)
    assert breaker.estado == "fechado"
    breaker.falha()
    assert breaker.estado == "fechado"
    breaker.falha()
    assert breaker.estado == "aberto"
    await breaker.aguardar()
    assert breaker.estado == "meio-aberto"
    breaker.falha()
    assert breaker.estado == "aberto"
    await breaker.aguardar()
    breaker.sucesso()
    assert breaker.estado == "fechado"
    assert breaker.falhas == 0


@pytest.mark.parametrize("tipo", ["matricula_confirmada", "matricula_recusada"])
async def test_envio_contrato_idempotencia(tipo):
    corpo = exemplo(tipo)
    evento = json.loads(corpo)
    schema = json.loads((RAIZ / f"contracts/mensagens/{tipo}.schema.json").read_text())
    jsonschema.validate(evento, schema, format_checker=jsonschema.FormatChecker())
    EVENTO.validate_json(corpo)
    enviados = {}

    def provedor(request):
        dados = json.loads(request.content)
        assert dados["para"] == evento["dados"]["aluno_id"] + "@aluno.ufpb.br"
        assert dados["chave_idempotencia"] == evento["evento_id"]
        enviados.setdefault(dados["chave_idempotencia"], dados)
        return httpx.Response(202)

    async with httpx.AsyncClient(
        base_url="http://email", transport=httpx.MockTransport(provedor)
    ) as c:
        for _ in range(2):
            msg = mensagem(corpo)
            await processar(msg, c, CircuitBreaker(), guardar=AsyncMock())
            msg.ack.assert_awaited_once()
            msg.nack.assert_not_awaited()
    assert len(enviados) == 1


@pytest.mark.parametrize("status", [503, 429, 401, 403])
async def test_cinco_falhas_vai_para_retry(status):
    chamadas = 0

    def provedor(request):
        nonlocal chamadas
        chamadas += 1
        return httpx.Response(status)

    async with httpx.AsyncClient(
        base_url="http://email", transport=httpx.MockTransport(provedor)
    ) as c:
        msg = mensagem()
        guardar = AsyncMock()
        assert (
            await processar(
                msg, c, CircuitBreaker(recuperacao_s=0), espera_base_s=0, guardar=guardar
            )
            == "retry"
        )
        guardar.assert_awaited_once_with(msg)
        msg.nack.assert_not_awaited()
        msg.ack.assert_not_awaited()
    assert chamadas == 5


async def test_recuperacao_antes_do_limite():
    respostas = iter([503, 503, 503, 202])
    async with httpx.AsyncClient(
        base_url="http://email",
        transport=httpx.MockTransport(lambda request: httpx.Response(next(respostas))),
    ) as c:
        msg = mensagem()
        breaker = CircuitBreaker(recuperacao_s=0)
        await processar(msg, c, breaker, espera_base_s=0, guardar=AsyncMock())
        assert breaker.estado == "fechado"
        msg.ack.assert_awaited_once()
        msg.nack.assert_not_awaited()


@pytest.mark.parametrize("corpo", [b"{", b"{}", b'{"tipo":"turma_aberta"}'])
async def test_invalido_dlq(corpo):
    c = AsyncMock()
    msg = mensagem(corpo)
    await processar(msg, c, CircuitBreaker(), guardar=AsyncMock())
    msg.nack.assert_awaited_once_with(requeue=False)
    c.post.assert_not_awaited()


async def test_cancelamento_nao_confirma():
    c = AsyncMock()
    c.post.side_effect = asyncio.CancelledError
    msg = mensagem()
    with pytest.raises(asyncio.CancelledError):
        await processar(msg, c, CircuitBreaker(), guardar=AsyncMock())
    msg.ack.assert_not_awaited()
    msg.nack.assert_not_awaited()


async def test_erro_http_permanente_sem_retry():
    chamadas = 0

    def provedor(request):
        nonlocal chamadas
        chamadas += 1
        return httpx.Response(422)

    async with httpx.AsyncClient(
        base_url="http://email", transport=httpx.MockTransport(provedor)
    ) as c:
        msg = mensagem()
        await processar(msg, c, CircuitBreaker(), guardar=AsyncMock())
        msg.nack.assert_awaited_once_with(requeue=False)
        msg.ack.assert_not_awaited()
    assert chamadas == 1


async def test_timeout_recupera():
    chamadas = 0

    def provedor(request):
        nonlocal chamadas
        chamadas += 1
        if chamadas == 1:
            raise httpx.ReadTimeout("timeout", request=request)
        return httpx.Response(202)

    async with httpx.AsyncClient(
        base_url="http://email", transport=httpx.MockTransport(provedor)
    ) as c:
        msg = mensagem()
        await processar(msg, c, CircuitBreaker(), espera_base_s=0, guardar=AsyncMock())
        msg.ack.assert_awaited_once()
        msg.nack.assert_not_awaited()


def test_metrica_do_circuito():
    from fastapi.testclient import TestClient

    from app.main import app

    breaker = CircuitBreaker(limite=1)
    breaker.falha()
    assert "notificacao_circuit_breaker_estado 1.0" in TestClient(app).get("/metrics").text
    breaker.sucesso()
