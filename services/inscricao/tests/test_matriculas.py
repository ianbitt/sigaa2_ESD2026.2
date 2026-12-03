import json
import uuid
from collections.abc import Iterator
from pathlib import Path

import httpx
import jsonschema
import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.matriculas import TTL_IDEMPOTENCIA_S, Dependencias, chave_idempotencia

CONTRATOS = Path(__file__).resolve().parents[3] / "contracts"
SCHEMA = json.loads((CONTRATOS / "mensagens" / "pedido_matricula.schema.json").read_text())
ALUNO = "aluno0042"


class RedisFalso:
    def __init__(self) -> None:
        self.valores: dict[str, str] = {}
        self.ttls: dict[str, int] = {}

    async def get(self, chave: str) -> str | None:
        return self.valores.get(chave)

    async def set(self, chave: str, valor: str, nx: bool = False, ex: int | None = None):
        if nx and chave in self.valores:
            return None
        self.valores[chave] = valor
        if ex is not None:
            self.ttls[chave] = ex
        return True

    async def delete(self, chave: str) -> None:
        self.valores.pop(chave, None)


class PublicadorFalso:
    def __init__(self) -> None:
        self.publicadas: list[dict] = []
        self.falha: Exception | None = None

    async def publicar(self, pedido: dict) -> None:
        if self.falha:
            raise self.falha
        self.publicadas.append(pedido)


class BaseAcademicaFalsa:
    """Simula GET /alunos/{id}/elegibilidade: ids terminados em 9 não são elegíveis."""

    def __init__(self) -> None:
        self.requisicoes: list[httpx.Request] = []
        self.resposta: httpx.Response | Exception | None = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requisicoes.append(request)
        if isinstance(self.resposta, Exception):
            raise self.resposta
        if self.resposta is not None:
            return self.resposta
        elegivel = not request.url.path.split("/")[2].endswith("9")
        motivo = None if elegivel else "prerequisito_pendente"
        return httpx.Response(200, json={"elegivel": elegivel, "motivo": motivo})


@pytest.fixture
def redis_falso() -> RedisFalso:
    return RedisFalso()


@pytest.fixture
def publicador() -> PublicadorFalso:
    return PublicadorFalso()


@pytest.fixture
def base() -> BaseAcademicaFalsa:
    return BaseAcademicaFalsa()


@pytest.fixture
def client(redis_falso, publicador, base) -> Iterator[TestClient]:
    # Sem `with TestClient(...)`: o lifespan não roda, então não há conexão real.
    cliente_base = httpx.AsyncClient(
        base_url="http://base-academica:8000", transport=httpx.MockTransport(base)
    )
    app.state.dependencias = Dependencias(redis_falso, cliente_base, publicador)
    yield TestClient(app)
    del app.state.dependencias


def _pedir(client: TestClient, chave: str | None = None, aluno: str | None = ALUNO, **corpo):
    headers = {"Idempotency-Key": chave or str(uuid.uuid4())}
    if aluno is not None:
        headers["X-Usuario-Id"] = aluno
    return client.post("/matriculas", json=corpo or {"turma_id": "ESD-T01"}, headers=headers)


def test_pedido_valido_responde_202_e_publica(client, publicador):
    resposta = _pedir(client)

    assert resposta.status_code == 202
    corpo = resposta.json()
    assert corpo["status"] == "em_processamento"
    uuid.UUID(corpo["pedido_id"])
    assert len(publicador.publicadas) == 1
    assert publicador.publicadas[0]["pedido_id"] == corpo["pedido_id"]


def test_mensagem_publicada_valida_contra_o_schema(client, publicador):
    _pedir(client, turma_id="ESD-T01")

    mensagem = publicador.publicadas[0]
    jsonschema.validate(mensagem, SCHEMA, format_checker=jsonschema.FormatChecker())
    assert mensagem["aluno_id"] == ALUNO
    assert mensagem["turma_id"] == "ESD-T01"


def test_exemplo_do_contrato_valida_no_mesmo_schema():
    exemplo = json.loads((CONTRATOS / "exemplos" / "pedido_matricula.json").read_text())

    jsonschema.validate(exemplo, SCHEMA, format_checker=jsonschema.FormatChecker())


def test_mesma_chave_devolve_o_mesmo_pedido_e_publica_uma_vez(client, publicador, base):
    chave = str(uuid.uuid4())

    primeira = _pedir(client, chave)
    segunda = _pedir(client, chave)

    assert segunda.status_code == 202
    assert segunda.json() == primeira.json()
    assert len(publicador.publicadas) == 1
    assert len(base.requisicoes) == 1


def test_chaves_diferentes_geram_pedidos_diferentes(client, publicador):
    a = _pedir(client).json()["pedido_id"]
    b = _pedir(client).json()["pedido_id"]

    assert a != b
    assert len(publicador.publicadas) == 2


def test_chave_de_idempotencia_tem_ttl_de_24h(client, redis_falso):
    chave = str(uuid.uuid4())

    _pedir(client, chave)

    assert redis_falso.ttls[chave_idempotencia(ALUNO, chave)] == TTL_IDEMPOTENCIA_S == 86400


def test_chave_reservada_por_outra_requisicao_devolve_o_pedido_dela(
    client, redis_falso, publicador
):
    # Simula a corrida: a chave aparece entre o GET inicial e o SET NX.
    chave = str(uuid.uuid4())
    original_get = redis_falso.get
    chamadas = 0

    async def get_atrasado(k):
        nonlocal chamadas
        chamadas += 1
        if chamadas == 1:
            return None
        return await original_get(k)

    redis_falso.get = get_atrasado
    redis_falso.valores[chave_idempotencia(ALUNO, chave)] = "pedido-do-vencedor"

    resposta = _pedir(client, chave)

    assert resposta.status_code == 202
    assert resposta.json()["pedido_id"] == "pedido-do-vencedor"
    assert publicador.publicadas == []


@pytest.mark.parametrize("chave", ["nao-e-uuid", ""])
def test_idempotency_key_invalida_responde_422(client, publicador, chave):
    resposta = client.post(
        "/matriculas",
        json={"turma_id": "T1"},
        headers={"X-Usuario-Id": ALUNO, "Idempotency-Key": chave},
    )

    assert resposta.status_code == 422
    assert resposta.json()["erro"] == "idempotency_key_invalida"
    assert publicador.publicadas == []


def test_sem_idempotency_key_responde_422(client, publicador):
    resposta = client.post("/matriculas", json={"turma_id": "T1"}, headers={"X-Usuario-Id": ALUNO})

    assert resposta.status_code == 422
    assert resposta.json()["erro"] == "idempotency_key_invalida"
    assert publicador.publicadas == []


def test_sem_usuario_responde_422(client, publicador):
    resposta = _pedir(client, aluno=None)

    assert resposta.status_code == 422
    assert resposta.json()["erro"] == "usuario_ausente"


def test_corpo_invalido_responde_422_no_formato_do_contrato(client, publicador):
    resposta = _pedir(client, nome="sem turma_id")

    assert resposta.status_code == 422
    assert set(resposta.json()) == {"erro", "mensagem"}
    assert publicador.publicadas == []


def test_aluno_nao_elegivel_recebe_422_sem_publicar(client, publicador, redis_falso):
    resposta = _pedir(client, aluno="aluno0049")

    assert resposta.status_code == 422
    assert resposta.json()["erro"] == "prerequisito_pendente"
    assert publicador.publicadas == []
    assert redis_falso.valores == {}


def test_consulta_a_elegibilidade_com_aluno_e_turma(client, base):
    _pedir(client, turma_id="ESD-T01")

    requisicao = base.requisicoes[0]
    assert requisicao.url.path == f"/alunos/{ALUNO}/elegibilidade"
    assert requisicao.url.params["turma_id"] == "ESD-T01"


@pytest.mark.parametrize(
    "resposta",
    [
        httpx.ConnectError("fora"),
        httpx.ReadTimeout("lenta"),
        httpx.Response(500),
        httpx.Response(200, content=b"nao e json"),
        httpx.Response(200, json={"motivo": None}),
    ],
    ids=["fora", "timeout", "500", "json_invalido", "sem_elegivel"],
)
def test_base_academica_fora_responde_503_sem_publicar(client, base, publicador, resposta):
    base.resposta = resposta

    resultado = _pedir(client)

    assert resultado.status_code == 503
    assert set(resultado.json()) == {"erro", "mensagem"}
    assert publicador.publicadas == []


def test_base_academica_tem_timeout_de_500ms():
    from app.matriculas import TIMEOUT_BASE_ACADEMICA

    assert TIMEOUT_BASE_ACADEMICA.read == 0.5
    assert TIMEOUT_BASE_ACADEMICA.connect == 0.5


def test_falha_na_publicacao_apaga_a_chave_e_responde_503(client, publicador, redis_falso):
    chave = str(uuid.uuid4())
    publicador.falha = RuntimeError("broker fora")

    resposta = _pedir(client, chave)

    assert resposta.status_code == 503
    assert redis_falso.valores == {}

    # Com o broker de volta, repetir a mesma chave publica de verdade.
    publicador.falha = None
    nova = _pedir(client, chave)
    assert nova.status_code == 202
    assert len(publicador.publicadas) == 1
