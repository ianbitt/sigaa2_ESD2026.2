import jwt
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)

# Igual ao padrão de JWT_SECRET do docker-compose.yml, usado quando a env var não está setada.
SEGREDO_DEV = "dev-secret-troque-em-producao"


def test_aluno_recebe_token_com_role_aluno_e_sub_igual_ao_usuario():
    resposta = client.post("/login", json={"usuario": "aluno0042", "senha": "123456"})

    assert resposta.status_code == 200
    corpo = resposta.json()
    assert corpo["token_type"] == "bearer"
    assert corpo["expires_in"] == 3600

    claims = jwt.decode(corpo["access_token"], SEGREDO_DEV, algorithms=["HS256"])
    assert claims["sub"] == "aluno0042"
    assert claims["role"] == "aluno"


def test_coord_recebe_role_coordenacao():
    resposta = client.post("/login", json={"usuario": "coord", "senha": "123456"})

    claims = jwt.decode(resposta.json()["access_token"], SEGREDO_DEV, algorithms=["HS256"])
    assert claims["role"] == "coordenacao"


def test_senha_errada_responde_401_credenciais_invalidas():
    resposta = client.post("/login", json={"usuario": "aluno0042", "senha": "errada"})

    assert resposta.status_code == 401
    assert resposta.json()["erro"] == "credenciais_invalidas"


def test_usuario_fora_do_padrao_responde_401():
    resposta = client.post("/login", json={"usuario": "professor1", "senha": "123456"})

    assert resposta.status_code == 401
    assert resposta.json()["erro"] == "credenciais_invalidas"


def test_token_assinado_hs256_com_issuer_identidade_e_expira_em_1_hora():
    resposta = client.post("/login", json={"usuario": "aluno0042", "senha": "123456"})

    claims = jwt.decode(resposta.json()["access_token"], SEGREDO_DEV, algorithms=["HS256"])
    assert claims["iss"] == "identidade"
    assert claims["exp"] - claims["iat"] == 3600
