from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from app.main import criar_app


def test_idempotencia_filtro_e_recuperacao():
    with TestClient(criar_app()) as cliente:
        email = dict(
            para="a@aluno.ufpb.br", assunto="Matrícula", corpo="OK", chave_idempotencia="1"
        )
        for _ in range(2):
            assert cliente.post("/emails", json=email).status_code == 202
        assert cliente.get("/emails", params={"para": email["para"]}).json() == [email]
        assert cliente.get("/emails", params={"para": "outro"}).json() == []
        cliente.post("/admin/modo", json={"modo": "fora"})
        assert cliente.post("/emails", json=email).status_code == 503
        assert cliente.get("/health").status_code == 200
        cliente.post("/admin/modo", json={"modo": "normal"})
        assert cliente.post("/emails", json=email).status_code == 202


def test_falha_latencia_e_validacao():
    with TestClient(criar_app()) as cliente:
        cliente.post("/admin/modo", json={"taxa_falha": 1, "latencia_ms": 50})
        with patch("app.main.asyncio.sleep", new_callable=AsyncMock) as dormir:
            resposta = cliente.post(
                "/emails", json=dict(para="a", assunto="s", corpo="c", chave_idempotencia="1")
            )
            assert resposta.status_code == 503
            dormir.assert_awaited_once_with(0.05)
        for dados in ({"taxa_falha": 2}, {"latencia_ms": -1}, {"modo": "inexistente"}):
            assert cliente.post("/admin/modo", json=dados).status_code == 422
