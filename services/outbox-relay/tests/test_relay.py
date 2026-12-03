from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import pytest

from app.relay import SELECIONAR, publicar_lote


class Banco:
    def __init__(self):
        self.fetch = AsyncMock(return_value=[{"id": 1, "evento_id": "a"}, {"id": 2}])
        self.execute = AsyncMock()

    @asynccontextmanager
    async def acquire(self):
        yield self

    @asynccontextmanager
    async def transaction(self):
        yield


async def test_confirma_antes_de_marcar():
    banco = Banco()

    async def publicar(linha):
        assert banco.execute.await_count == linha["id"] - 1

    assert await publicar_lote(banco, publicar) == (2, False)
    assert "ORDER BY id" in SELECIONAR
    assert "FOR UPDATE SKIP LOCKED" in SELECIONAR
    assert banco.execute.await_count == 2


async def test_falha_persiste_tentativa_sem_marcar():
    banco = Banco()
    assert await publicar_lote(banco, AsyncMock(side_effect=OSError())) == (0, True)
    assert "tentativas = tentativas + 1" in banco.execute.call_args.args[0]


async def test_lote_vazio():
    banco = Banco()
    banco.fetch.return_value = []
    publicar = AsyncMock()
    assert await publicar_lote(banco, publicar) == (0, False)
    publicar.assert_not_awaited()


async def test_loop_espera_quando_vazio(monkeypatch):
    import asyncio
    from unittest.mock import Mock

    from app import relay

    pool = Mock(close=AsyncMock())
    monkeypatch.setattr(relay.asyncpg, "create_pool", AsyncMock(return_value=pool))
    monkeypatch.setattr(relay, "publicar_lote", AsyncMock(return_value=(0, False)))
    dormir = AsyncMock(side_effect=asyncio.CancelledError)
    monkeypatch.setattr(relay.asyncio, "sleep", dormir)
    with pytest.raises(asyncio.CancelledError):
        await relay.executar()
    dormir.assert_awaited_once_with(0.2)
    pool.close.assert_awaited_once()
