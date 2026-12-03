"""Fixtures dos testes de ponta a ponta (issue #18).

Os testes rodam contra o ambiente inteiro do Compose, já de pé
(`docker compose up -d --build --wait`), e falam só HTTP: com o Gateway, como um
cliente real, e com o Provedor de E-mail simulado, para ler os e-mails enviados.
Turmas e alunos têm ids únicos por execução, então dá para repetir os testes num
ambiente que já tem dados de execuções anteriores.
"""

import os
import random
import time
import uuid
from collections.abc import Callable, Iterator
from typing import TypeVar

import httpx
import pytest

GATEWAY_URL = os.getenv("E2E_GATEWAY_URL", "http://localhost:8000")
PROVEDOR_EMAIL_URL = os.getenv("E2E_PROVEDOR_EMAIL_URL", "http://localhost:8008")

SENHA = "123456"
INTERVALO_POLLING_S = 0.25

T = TypeVar("T")


def esperar(consulta: Callable[[], T | None], timeout_s: float, descricao: str) -> T:
    """Repete `consulta` até ela devolver algo diferente de None, ou falha no timeout."""
    limite = time.monotonic() + timeout_s
    while True:
        resultado = consulta()
        if resultado is not None:
            return resultado
        if time.monotonic() >= limite:
            pytest.fail(f"{descricao}: não aconteceu em {timeout_s} s")
        time.sleep(INTERVALO_POLLING_S)


def novo_aluno(final: int | None = None) -> str:
    """Id de aluno simulado único. O último dígito decide a elegibilidade (9 = inelegível)."""
    if final is None:
        final = random.randint(0, 8)
    return f"aluno{random.randint(10**9, 10**10 - 1)}{final}"


def nova_turma_id() -> str:
    return f"E2E-{uuid.uuid4().hex[:12]}"


def login(gateway: httpx.Client, usuario: str) -> dict[str, str]:
    resposta = gateway.post("/auth/login", json={"usuario": usuario, "senha": SENHA})
    assert resposta.status_code == 200, resposta.text
    corpo = resposta.json()
    assert corpo["token_type"] == "bearer"
    return {"Authorization": f"Bearer {corpo['access_token']}"}


def _cliente_no_ar(base_url: str, nome: str) -> httpx.Client:
    cliente = httpx.Client(base_url=base_url, timeout=5.0)
    try:
        cliente.get("/health").raise_for_status()
    except httpx.HTTPError as erro:
        cliente.close()
        pytest.fail(
            f"{nome} fora do ar em {base_url} ({erro}). "
            "Suba o ambiente com `docker compose up -d --build --wait`."
        )
    return cliente


@pytest.fixture(scope="session")
def gateway() -> Iterator[httpx.Client]:
    cliente = _cliente_no_ar(GATEWAY_URL, "Gateway")
    yield cliente
    cliente.close()


@pytest.fixture(scope="session")
def provedor_email() -> Iterator[httpx.Client]:
    cliente = _cliente_no_ar(PROVEDOR_EMAIL_URL, "Provedor de E-mail")
    yield cliente
    cliente.close()


@pytest.fixture(scope="session")
def coordenacao(gateway: httpx.Client) -> dict[str, str]:
    return login(gateway, "coord")


@pytest.fixture
def abrir_turma(
    gateway: httpx.Client, coordenacao: dict[str, str]
) -> Callable[[int], dict[str, object]]:
    def abrir(capacidade: int) -> dict[str, object]:
        turma = {
            "turma_id": nova_turma_id(),
            "nome": "Turma E2E",
            "capacidade": capacidade,
        }
        resposta = gateway.post("/turmas", json=turma, headers=coordenacao)
        assert resposta.status_code == 201, resposta.text
        return turma

    return abrir
