import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field

import httpx
import jwt
import pytest
from fastapi.testclient import TestClient

from app.main import DESTINOS, app

# 32+ bytes: o PyJWT avisa (InsecureKeyLengthWarning) quando a chave HS256 é mais curta.
SEGREDO = "segredo-de-teste-do-gateway-com-32-bytes"

Handler = Callable[[httpx.Request], httpx.Response]


@dataclass
class Destinos:
    """Serviços internos simulados: guarda as requisições e responde por host."""

    recebidas: list[httpx.Request] = field(default_factory=list)
    respostas: dict[str, Handler] = field(default_factory=dict)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.recebidas.append(request)
        handler = self.respostas.get(request.url.host, lambda _: httpx.Response(200, json={}))
        return handler(request)

    @property
    def ultima(self) -> httpx.Request:
        return self.recebidas[-1]


@pytest.fixture
def destinos() -> Destinos:
    return Destinos()


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, destinos: Destinos) -> Iterator[TestClient]:
    monkeypatch.setenv("JWT_SECRET", SEGREDO)
    # Garante os hosts padrão (identidade, inscricao, vagas, consulta) mesmo que o
    # ambiente de quem roda os testes tenha essas variáveis definidas.
    for variavel, _ in DESTINOS.values():
        monkeypatch.delenv(variavel, raising=False)

    app.state.transport = httpx.MockTransport(destinos)
    with TestClient(app) as c:
        yield c
    del app.state.transport


def _token(
    sub: str = "aluno0042",
    role: str = "aluno",
    segredo: str = SEGREDO,
    expira_em: int = 3600,
) -> str:
    agora = int(time.time())
    claims = {"sub": sub, "role": role, "iss": "identidade", "iat": agora, "exp": agora + expira_em}
    return jwt.encode(claims, segredo, algorithm="HS256")


def _auth(**kwargs) -> dict[str, str]:
    return {"Authorization": f"Bearer {_token(**kwargs)}"}


ALUNO = {"sub": "aluno0042", "role": "aluno"}
COORD = {"sub": "coord", "role": "coordenacao"}


# ---------- Autenticação ----------


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer"},
        {"Authorization": f"Basic {_token()}"},
        {"Authorization": "Bearer nao-e-um-jwt"},
        {"Authorization": f"Bearer {_token(segredo='outro-segredo-com-mais-de-32-bytes!')}"},
        {"Authorization": f"Bearer {_token(expira_em=-10)}"},
    ],
    ids=[
        "sem-token",
        "bearer-vazio",
        "esquema-errado",
        "malformado",
        "assinatura-errada",
        "expirado",
    ],
)
def test_token_ausente_ou_invalido_responde_401(client, destinos, headers):
    resposta = client.get("/turmas", headers=headers)

    assert resposta.status_code == 401
    assert resposta.json()["erro"] == "token_invalido"
    assert "mensagem" in resposta.json()
    assert destinos.recebidas == []


def test_token_de_outro_emissor_responde_401(client):
    agora = int(time.time())
    token = jwt.encode(
        {"sub": "aluno0042", "role": "aluno", "iss": "outro", "exp": agora + 60},
        SEGREDO,
        algorithm="HS256",
    )

    resposta = client.get("/turmas", headers={"Authorization": f"Bearer {token}"})

    assert resposta.status_code == 401
    assert resposta.json()["erro"] == "token_invalido"


@pytest.mark.parametrize(
    "metodo, caminho, headers, status",
    [
        ("GET", "/turmas", _auth(**ALUNO), 200),
        ("GET", "/turmas", {"Authorization": "Bearer nao-e-um-jwt"}, 401),
        ("POST", "/turmas", _auth(**ALUNO), 403),
        ("POST", "/matriculas", _auth(**ALUNO), 200),
    ],
    ids=["aceito", "invalido", "sem-permissao", "matricula"],
)
def test_token_e_validado_uma_vez_por_requisicao(
    client, monkeypatch, metodo, caminho, headers, status
):
    # O ProtecaoMiddleware valida o token e a rota reaproveita o resultado.
    chamadas = []
    decode_original = jwt.decode

    def decode_contando(*args, **kwargs):
        chamadas.append(1)
        return decode_original(*args, **kwargs)

    monkeypatch.setattr(jwt, "decode", decode_contando)

    resposta = client.request(metodo, caminho, json={"turma_id": "t1"}, headers=headers)

    assert resposta.status_code == status
    assert len(chamadas) == 1


def test_aluno_nao_abre_turma(client, destinos):
    resposta = client.post("/turmas", json={"turma_id": "t1"}, headers=_auth(**ALUNO))

    assert resposta.status_code == 403
    assert resposta.json()["erro"] == "sem_permissao"
    assert destinos.recebidas == []


@pytest.mark.parametrize("metodo, caminho", [("POST", "/matriculas"), ("GET", "/matriculas/p1")])
def test_coordenacao_nao_usa_rotas_de_aluno(client, destinos, metodo, caminho):
    resposta = client.request(metodo, caminho, json={"turma_id": "t1"}, headers=_auth(**COORD))

    assert resposta.status_code == 403
    assert resposta.json()["erro"] == "sem_permissao"
    assert destinos.recebidas == []


# ---------- Encaminhamento ----------


def test_login_encaminha_sem_token_e_devolve_resposta_da_identidade(client, destinos):
    destinos.respostas["identidade"] = lambda _: httpx.Response(
        401, json={"erro": "credenciais_invalidas", "mensagem": "x"}
    )
    corpo = {"usuario": "aluno0042", "senha": "errada"}

    resposta = client.post("/auth/login", json=corpo)

    assert resposta.status_code == 401
    assert resposta.json()["erro"] == "credenciais_invalidas"
    assert destinos.ultima.method == "POST"
    assert destinos.ultima.url.path == "/login"
    assert destinos.ultima.read() == resposta.request.content


def test_coordenacao_abre_turma_em_vagas(client, destinos):
    destinos.respostas["vagas"] = lambda _: httpx.Response(201, json={"turma_id": "t1"})

    resposta = client.post(
        "/turmas",
        json={"turma_id": "t1", "nome": "SD", "capacidade": 40},
        headers=_auth(**COORD),
    )

    assert resposta.status_code == 201
    assert resposta.json() == {"turma_id": "t1"}
    enviada = destinos.ultima
    assert (enviada.url.host, enviada.url.path) == ("vagas", "/turmas")
    assert enviada.headers["X-Usuario-Id"] == "coord"
    assert enviada.headers["X-Usuario-Role"] == "coordenacao"
    assert enviada.headers["Content-Type"] == "application/json"
    assert b'"capacidade":40' in enviada.read().replace(b" ", b"")


def test_turma_existente_repassa_409_de_vagas(client, destinos):
    destinos.respostas["vagas"] = lambda _: httpx.Response(
        409, json={"erro": "turma_existente", "mensagem": "x"}
    )

    resposta = client.post("/turmas", json={"turma_id": "t1"}, headers=_auth(**COORD))

    assert resposta.status_code == 409
    assert resposta.json()["erro"] == "turma_existente"


@pytest.mark.parametrize("usuario", [ALUNO, COORD], ids=["aluno", "coordenacao"])
def test_listar_turmas_vai_para_consulta(client, destinos, usuario):
    destinos.respostas["consulta"] = lambda _: httpx.Response(200, json=[{"turma_id": "t1"}])

    resposta = client.get("/turmas", headers=_auth(**usuario))

    assert resposta.status_code == 200
    assert resposta.json() == [{"turma_id": "t1"}]
    assert (destinos.ultima.url.host, destinos.ultima.url.path) == ("consulta", "/turmas")


def test_turma_inexistente_repassa_404_da_consulta(client, destinos):
    destinos.respostas["consulta"] = lambda _: httpx.Response(
        404, json={"erro": "turma_inexistente", "mensagem": "x"}
    )

    resposta = client.get("/turmas/t9", headers=_auth(**ALUNO))

    assert resposta.status_code == 404
    assert resposta.json()["erro"] == "turma_inexistente"
    assert destinos.ultima.url.path == "/turmas/t9"


def test_pedido_de_matricula_repassa_identidade_e_idempotency_key(client, destinos):
    destinos.respostas["inscricao"] = lambda _: httpx.Response(
        202, json={"pedido_id": "p1", "status": "em_processamento"}
    )

    resposta = client.post(
        "/matriculas",
        json={"turma_id": "t1"},
        headers={**_auth(**ALUNO), "Idempotency-Key": "c1a5e0b4-0000-4000-8000-000000000001"},
    )

    assert resposta.status_code == 202
    assert resposta.json()["status"] == "em_processamento"
    enviada = destinos.ultima
    assert (enviada.url.host, enviada.url.path) == ("inscricao", "/matriculas")
    assert enviada.headers["X-Usuario-Id"] == "aluno0042"
    assert enviada.headers["X-Usuario-Role"] == "aluno"
    assert enviada.headers["Idempotency-Key"] == "c1a5e0b4-0000-4000-8000-000000000001"
    # O token não vaza para os serviços internos: eles confiam só nos headers X-Usuario-*.
    assert "Authorization" not in enviada.headers


def test_prerequisito_pendente_repassa_422_da_inscricao(client, destinos):
    destinos.respostas["inscricao"] = lambda _: httpx.Response(
        422, json={"erro": "prerequisito_pendente", "mensagem": "x"}
    )

    resposta = client.post(
        "/matriculas",
        json={"turma_id": "t1"},
        headers={**_auth(sub="aluno0049", role="aluno"), "Idempotency-Key": "k"},
    )

    assert resposta.status_code == 422
    assert resposta.json()["erro"] == "prerequisito_pendente"


def test_retry_after_do_destino_chega_ao_cliente(client, destinos):
    destinos.respostas["inscricao"] = lambda _: httpx.Response(
        503, json={"erro": "sobrecarga", "mensagem": "x"}, headers={"Retry-After": "2"}
    )

    resposta = client.post(
        "/matriculas", json={"turma_id": "t1"}, headers={**_auth(**ALUNO), "Idempotency-Key": "k"}
    )

    assert resposta.status_code == 503
    assert resposta.headers["Retry-After"] == "2"


def test_status_do_pedido_vai_para_consulta_com_id_do_aluno(client, destinos):
    destinos.respostas["consulta"] = lambda _: httpx.Response(
        200, json={"pedido_id": "p1", "turma_id": None, "status": "em_processamento"}
    )

    resposta = client.get("/matriculas/p1", headers=_auth(**ALUNO))

    assert resposta.status_code == 200
    enviada = destinos.ultima
    assert (enviada.url.host, enviada.url.path) == ("consulta", "/matriculas/p1")
    assert enviada.headers["X-Usuario-Id"] == "aluno0042"


# ---------- Destino indisponível ----------


def _fora_do_ar(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("conexão recusada", request=request)


def _timeout(request: httpx.Request) -> httpx.Response:
    raise httpx.ReadTimeout("demorou demais", request=request)


@pytest.mark.parametrize("falha", [_fora_do_ar, _timeout], ids=["fora-do-ar", "timeout"])
def test_destino_indisponivel_vira_502(client, destinos, falha):
    destinos.respostas["consulta"] = falha

    resposta = client.get("/turmas", headers=_auth(**ALUNO))

    assert resposta.status_code == 502
    assert resposta.json()["erro"] == "servico_indisponivel"


def test_um_destino_fora_nao_derruba_os_outros(client, destinos):
    destinos.respostas["consulta"] = _fora_do_ar
    destinos.respostas["inscricao"] = lambda _: httpx.Response(202, json={"pedido_id": "p1"})

    fora = client.get("/turmas", headers=_auth(**ALUNO))
    ok = client.post(
        "/matriculas", json={"turma_id": "t1"}, headers={**_auth(**ALUNO), "Idempotency-Key": "k"}
    )

    assert fora.status_code == 502
    assert ok.status_code == 202


def test_um_cliente_http_por_destino_com_timeout(client):
    clientes = app.state.clientes

    assert set(clientes) == {"identidade", "inscricao", "vagas", "consulta"}
    assert len({id(c) for c in clientes.values()}) == 4
    assert all(c.timeout.read is not None for c in clientes.values())
