import asyncio
from unittest.mock import AsyncMock, Mock

import pytest
from pamqp.commands import Basic
from test_notificacao import mensagem

from app.circuit_breaker import CircuitBreaker
from app.consumidor import atender, drenar_retry, guardar_retry, processar


async def test_copia_confirmada_antes_do_ack():
    msg = mensagem()

    async def publicar(copia, **opcoes):
        msg.ack.assert_not_awaited()
        assert copia.body == msg.body
        assert copia.delivery_mode == 2
        assert copia.content_type == "application/json"
        assert copia.message_id
        assert opcoes["mandatory"] is True
        assert opcoes["routing_key"] == "notificacao.eventos.retry"
        return Basic.Ack()

    await guardar_retry(Mock(publish=AsyncMock(side_effect=publicar)), msg)
    msg.ack.assert_awaited_once()


@pytest.mark.parametrize("confirmacao", [None, Basic.Nack()])
async def test_sem_confirmacao_nao_remove_origem(confirmacao):
    msg = mensagem()
    with pytest.raises(RuntimeError):
        await guardar_retry(Mock(publish=AsyncMock(return_value=confirmacao)), msg)
    msg.ack.assert_not_awaited()
    msg.nack.assert_not_awaited()


async def test_falha_de_publicacao_nao_remove_origem():
    msg = mensagem()
    with pytest.raises(ConnectionError):
        await guardar_retry(Mock(publish=AsyncMock(side_effect=ConnectionError)), msg)
    msg.ack.assert_not_awaited()
    msg.nack.assert_not_awaited()


async def test_circuito_aberto_guarda_sem_http():
    breaker = CircuitBreaker(limite=1)
    breaker.falha()
    msg, cliente, guardar = mensagem(), AsyncMock(), AsyncMock()
    assert await processar(msg, cliente, breaker, guardar) == "retry"
    cliente.post.assert_not_awaited()
    guardar.assert_awaited_once_with(msg)


async def test_retry_interrompe_lote_ao_falhar(monkeypatch):
    from app import consumidor

    fila = Mock(get=AsyncMock(return_value=mensagem()))
    tratar = AsyncMock(return_value="retry")
    monkeypatch.setattr(consumidor, "processar", tratar)
    assert not await drenar_retry(fila, AsyncMock(), CircuitBreaker(), AsyncMock())
    fila.get.assert_awaited_once()


@pytest.mark.parametrize("novo_email", [False, True])
async def test_gatilho_periodico_ou_sucesso(monkeypatch, novo_email):
    from app import consumidor

    fila = Mock(channel=Mock(is_closed=False), cancel=AsyncMock())

    async def consumir(callback, **opcoes):
        if novo_email:
            await callback(mensagem())
        return "tag"

    fila.consume = AsyncMock(side_effect=consumir)
    enviado = AsyncMock(return_value="enviado")
    monkeypatch.setattr(consumidor, "processar", enviado)
    disparou = asyncio.Event()

    async def drenar(*args):
        disparou.set()
        return False

    drenar_mock = AsyncMock(side_effect=drenar)
    monkeypatch.setattr(consumidor, "drenar_retry", drenar_mock)
    tarefa = asyncio.create_task(
        atender(
            fila,
            Mock(),
            AsyncMock(),
            CircuitBreaker(),
            AsyncMock(),
            intervalo_s=3600 if novo_email else 0.01,
        )
    )
    try:
        await asyncio.wait_for(disparou.wait(), 1)
        assert enviado.await_count == int(novo_email)
        drenar_mock.assert_awaited_once()
    finally:
        tarefa.cancel()
        with pytest.raises(asyncio.CancelledError):
            await tarefa
    fila.cancel.assert_awaited_once_with("tag")
