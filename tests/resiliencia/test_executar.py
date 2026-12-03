"""Garantias do ensaio: idempotência do cliente, falha visível e restauração."""

import asyncio
from unittest.mock import AsyncMock

import executar
import httpx
import pytest
from executar import Ensaio


@pytest.fixture
async def ensaio():
    instancia = Ensaio(10)
    yield instancia
    await instancia.fechar(limpar=False)


async def test_timeout_e_503_repetem_a_mesma_chave_sem_novo_pedido(ensaio, monkeypatch):
    requisicoes = []

    def responder(request):
        requisicoes.append(request)
        if len(requisicoes) == 1:
            raise httpx.ReadTimeout("resposta perdida depois do aceite", request=request)
        if len(requisicoes) == 2:
            return httpx.Response(503)
        return httpx.Response(202, json={"pedido_id": "pedido-original"})

    await ensaio.http.aclose()
    ensaio.http = httpx.AsyncClient(transport=httpx.MockTransport(responder))
    monkeypatch.setattr(executar.asyncio, "sleep", AsyncMock())
    aluno = {"aluno": "aluno1", "auth": {}, "chave": "chave-original"}
    resultado = await ensaio.matricular("turma", aluno)
    assert resultado["pedido_id"] == "pedido-original"
    assert resultado["respostas"] == ["transporte", 503, 202]
    assert {r.headers["Idempotency-Key"] for r in requisicoes} == {"chave-original"}
    assert len({r.content for r in requisicoes}) == 1


async def test_erro_permanente_nao_e_contado_como_sucesso(ensaio):
    await ensaio.http.aclose()
    ensaio.http = httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(422)))
    with pytest.raises(AssertionError):
        await ensaio.matricular("turma", {"aluno": "aluno9", "auth": {}, "chave": "x"})


async def test_parte_da_carga_aguarda_a_falha_confirmada(ensaio, monkeypatch):
    marco, liberar = asyncio.Event(), asyncio.Event()
    enviar = AsyncMock(side_effect=lambda turma, aluno: aluno)
    monkeypatch.setattr(ensaio, "matricular", enviar)
    tarefa = asyncio.create_task(ensaio.carga("turma", list(range(10)), marco, liberar))
    try:
        await asyncio.wait_for(marco.wait(), 1)
        assert enviar.call_count < 10
        liberar.set()
        assert await tarefa == list(range(10))
    finally:
        tarefa.cancel()
        await asyncio.gather(tarefa, return_exceptions=True)


async def test_restaura_provedor_e_notificacao_mesmo_se_assertiva_falhar(ensaio, monkeypatch):
    monkeypatch.setattr(ensaio, "preparar", AsyncMock(return_value=("turma", [])))
    monkeypatch.setattr(ensaio, "carga", AsyncMock(return_value=[]))
    monkeypatch.setattr(ensaio, "verificar", AsyncMock(side_effect=AssertionError("perda")))
    modo, compose = AsyncMock(), AsyncMock()
    monkeypatch.setattr(ensaio, "modo", modo)
    monkeypatch.setattr(executar, "compose", compose)
    with pytest.raises(AssertionError, match="perda"):
        await ensaio.criterio5()
    assert [c.args for c in modo.await_args_list] == [("fora",), ("normal",)]
    compose.assert_awaited_once_with("start", "notificacao")
