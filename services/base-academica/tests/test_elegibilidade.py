import pytest
from fastapi.testclient import TestClient

from app import main
from app.main import app

client = TestClient(app)


@pytest.fixture(autouse=True)
def _sem_latencia_nem_falha(monkeypatch):
    monkeypatch.delenv("BASE_LATENCIA_MS", raising=False)
    monkeypatch.delenv("BASE_TAXA_FALHA", raising=False)


def test_aluno_com_id_terminado_em_9_nao_e_elegivel():
    resposta = client.get("/alunos/aluno-9/elegibilidade", params={"turma_id": "T1"})

    assert resposta.status_code == 200
    assert resposta.json() == {"elegivel": False, "motivo": "prerequisito_pendente"}


@pytest.mark.parametrize("aluno_id", ["aluno-1", "aluno-10", "aluno-98", "20260001"])
def test_demais_alunos_sao_elegiveis(aluno_id):
    resposta = client.get(f"/alunos/{aluno_id}/elegibilidade", params={"turma_id": "T1"})

    assert resposta.status_code == 200
    assert resposta.json() == {"elegivel": True, "motivo": None}


def test_turma_id_e_obrigatorio():
    resposta = client.get("/alunos/aluno-1/elegibilidade")

    assert resposta.status_code == 422


def test_taxa_de_falha_1_responde_503(monkeypatch):
    monkeypatch.setenv("BASE_TAXA_FALHA", "1")

    resposta = client.get("/alunos/aluno-1/elegibilidade", params={"turma_id": "T1"})

    assert resposta.status_code == 503


def test_taxa_de_falha_0_nunca_falha(monkeypatch):
    monkeypatch.setenv("BASE_TAXA_FALHA", "0")

    codigos = {
        client.get("/alunos/aluno-1/elegibilidade", params={"turma_id": "T1"}).status_code
        for _ in range(50)
    }

    assert codigos == {200}


def test_taxa_de_falha_parcial_segue_a_proporcao(monkeypatch):
    monkeypatch.setenv("BASE_TAXA_FALHA", "0.3")
    sorteios = iter([0.29, 0.30, 0.99])
    monkeypatch.setattr(main.random, "random", lambda: next(sorteios))

    codigos = [
        client.get("/alunos/aluno-1/elegibilidade", params={"turma_id": "T1"}).status_code
        for _ in range(3)
    ]

    assert codigos == [503, 200, 200]


def test_latencia_usa_asyncio_sleep(monkeypatch):
    esperas: list[float] = []

    async def sleep_falso(segundos: float) -> None:
        esperas.append(segundos)

    monkeypatch.setenv("BASE_LATENCIA_MS", "250")
    monkeypatch.setattr(main.asyncio, "sleep", sleep_falso)

    resposta = client.get("/alunos/aluno-1/elegibilidade", params={"turma_id": "T1"})

    assert resposta.status_code == 200
    assert esperas == [0.25]


def test_sem_latencia_configurada_nao_dorme(monkeypatch):
    esperas: list[float] = []

    async def sleep_falso(segundos: float) -> None:
        esperas.append(segundos)

    monkeypatch.setattr(main.asyncio, "sleep", sleep_falso)

    client.get("/alunos/aluno-1/elegibilidade", params={"turma_id": "T1"})

    assert esperas == []
