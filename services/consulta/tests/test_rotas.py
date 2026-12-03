import uuid
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from tests.test_cache import BancoFalso, RedisFalso

from app.cache import CacheTurmas
from app.main import app
from app.rotas import Leitura

PEDIDO_CONFIRMADO = str(uuid.uuid4())
PEDIDO_RECUSADO = str(uuid.uuid4())


def _turma(turma_id: str, vagas: int = 40) -> dict:
    return {
        "turma_id": turma_id,
        "nome": f"Turma {turma_id}",
        "capacidade": 40,
        "vagas_restantes": vagas,
        "versao": 1,
    }


class RepositorioFalso:
    def __init__(self) -> None:
        self.banco = BancoFalso(_turma("T2", vagas=3), _turma("T1"))
        self.pedidos = {
            PEDIDO_CONFIRMADO: {
                "pedido_id": PEDIDO_CONFIRMADO,
                "aluno_id": "aluno0042",
                "turma_id": "T1",
                "status": "confirmada",
                "motivo": None,
            },
            PEDIDO_RECUSADO: {
                "pedido_id": PEDIDO_RECUSADO,
                "aluno_id": "aluno0042",
                "turma_id": "T2",
                "status": "recusada",
                "motivo": "sem_vaga",
            },
        }

    async def turma(self, turma_id):
        return await self.banco(turma_id)

    async def ids_das_turmas(self):
        return sorted(self.banco.turmas)

    async def pedido(self, pedido_id: uuid.UUID):
        pedido = self.pedidos.get(str(pedido_id))
        return dict(pedido) if pedido else None


@pytest.fixture
def client() -> Iterator[TestClient]:
    # Sem `with TestClient(...)`: o lifespan não roda, então nem o consumidor nem as
    # conexões reais sobem; as rotas usam o read model falso abaixo.
    repositorio = RepositorioFalso()
    app.state.leitura = Leitura(repositorio, CacheTurmas(RedisFalso(), repositorio.turma))
    yield TestClient(app)
    del app.state.leitura


def test_lista_de_turmas_no_formato_do_contrato(client):
    resposta = client.get("/turmas")

    assert resposta.status_code == 200
    assert resposta.json() == [_turma("T1"), _turma("T2", vagas=3)]


def test_turma_por_id(client):
    resposta = client.get("/turmas/T2")

    assert resposta.status_code == 200
    assert resposta.json() == _turma("T2", vagas=3)


def test_turma_inexistente_responde_404(client):
    resposta = client.get("/turmas/T9")

    assert resposta.status_code == 404
    assert resposta.json()["erro"] == "turma_inexistente"
    assert "mensagem" in resposta.json()


def test_pedido_do_proprio_aluno(client):
    resposta = client.get(f"/matriculas/{PEDIDO_RECUSADO}", headers={"X-Usuario-Id": "aluno0042"})

    assert resposta.status_code == 200
    assert resposta.json() == {
        "pedido_id": PEDIDO_RECUSADO,
        "turma_id": "T2",
        "status": "recusada",
        "motivo": "sem_vaga",
    }


def test_pedido_que_ainda_nao_chegou_esta_em_processamento(client):
    pedido_id = str(uuid.uuid4())

    resposta = client.get(f"/matriculas/{pedido_id}", headers={"X-Usuario-Id": "aluno0042"})

    assert resposta.status_code == 200
    assert resposta.json() == {
        "pedido_id": pedido_id,
        "turma_id": None,
        "status": "em_processamento",
        "motivo": None,
    }


@pytest.mark.parametrize(
    "headers", [{"X-Usuario-Id": "aluno0099"}, {}], ids=["outro-aluno", "sem-header"]
)
def test_pedido_de_outro_aluno_responde_404(client, headers):
    resposta = client.get(f"/matriculas/{PEDIDO_CONFIRMADO}", headers=headers)

    assert resposta.status_code == 404
    assert resposta.json()["erro"] == "pedido_inexistente"


def test_pedido_id_que_nao_e_uuid_responde_404(client):
    resposta = client.get("/matriculas/abc", headers={"X-Usuario-Id": "aluno0042"})

    assert resposta.status_code == 404
    assert resposta.json()["erro"] == "pedido_inexistente"
