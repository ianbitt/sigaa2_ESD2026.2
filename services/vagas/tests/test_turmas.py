import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator

from app.main import app

RAIZ = Path(__file__).resolve().parents[3]
SCHEMA = json.loads((RAIZ / "contracts/mensagens/turma_aberta.schema.json").read_text())
EXEMPLO = json.loads((RAIZ / "contracts/exemplos/turma_aberta.json").read_text())

CORPO = {"turma_id": "ESD-T01", "nome": "Sistemas Distribuídos", "capacidade": 200}


class ConexaoFalsa:
    def __init__(self, turma_existe: bool) -> None:
        self.turma_existe = turma_existe
        self.execucoes: list[tuple] = []
        self.transacao_aberta = False
        self.transacoes_concluidas = 0

    def transaction(self):
        return Transacao(self)

    async def fetchrow(self, _sql, *args):
        assert self.transacao_aberta
        return None if self.turma_existe else {"id": args[0]}

    async def execute(self, _sql, *args):
        assert self.transacao_aberta
        self.execucoes.append(args)


class Transacao:
    def __init__(self, conexao: ConexaoFalsa) -> None:
        self.conexao = conexao

    async def __aenter__(self):
        self.conexao.transacao_aberta = True

    async def __aexit__(self, tipo, *_):
        self.conexao.transacao_aberta = False
        if tipo is None:
            self.conexao.transacoes_concluidas += 1


class Aquisicao:
    def __init__(self, conexao: ConexaoFalsa) -> None:
        self.conexao = conexao

    async def __aenter__(self):
        return self.conexao

    async def __aexit__(self, *_):
        return None


class PoolFalso:
    def __init__(self, turma_existe: bool = False) -> None:
        self.conexao = ConexaoFalsa(turma_existe)

    def acquire(self):
        return Aquisicao(self.conexao)


def _cliente(pool: PoolFalso) -> Iterator[TestClient]:
    # Sem `with TestClient(...)`: o lifespan não roda e o pool real não é aberto.
    app.state.pool = pool
    yield TestClient(app)
    del app.state.pool


@pytest.fixture
def pool() -> PoolFalso:
    return PoolFalso()


@pytest.fixture
def client(pool) -> Iterator[TestClient]:
    yield from _cliente(pool)


def test_exemplo_do_contrato_valida_no_schema():
    Draft202012Validator(SCHEMA, format_checker=Draft202012Validator.FORMAT_CHECKER).validate(
        EXEMPLO
    )


def test_cria_turma_e_grava_evento_valido_na_mesma_transacao(client, pool):
    resposta = client.post("/turmas", json=CORPO)

    assert resposta.status_code == 201
    assert resposta.json() == {
        "turma_id": "ESD-T01",
        "nome": "Sistemas Distribuídos",
        "capacidade": 200,
        "vagas_restantes": 200,
        "versao": 1,
    }
    assert pool.conexao.transacoes_concluidas == 1
    assert len(pool.conexao.execucoes) == 1
    evento_id, payload = pool.conexao.execucoes[0]
    evento = json.loads(payload)
    assert evento["evento_id"] == str(evento_id)
    assert evento["dados"] == {**resposta.json(), "vagas_restantes": 200}
    Draft202012Validator(SCHEMA, format_checker=Draft202012Validator.FORMAT_CHECKER).validate(
        evento
    )


def test_turma_repetida_responde_409_sem_gravar_no_outbox():
    pool = PoolFalso(turma_existe=True)
    for client in _cliente(pool):
        resposta = client.post("/turmas", json=CORPO)

    assert resposta.status_code == 409
    assert resposta.json()["erro"] == "turma_existente"
    assert pool.conexao.execucoes == []


@pytest.mark.parametrize("capacidade", [0, -5])
def test_capacidade_menor_que_1_responde_422(client, pool, capacidade):
    resposta = client.post("/turmas", json={**CORPO, "capacidade": capacidade})

    assert resposta.status_code == 422
    assert pool.conexao.execucoes == []


@pytest.mark.parametrize("campo", ["turma_id", "nome", "capacidade"])
def test_campo_ausente_responde_422(client, campo):
    corpo = {k: v for k, v in CORPO.items() if k != campo}

    assert client.post("/turmas", json=corpo).status_code == 422
