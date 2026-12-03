"""Fluxo completo pelo Gateway, com todos os serviços reais (critérios de aceite da issue #18)."""

import time
import uuid
from collections.abc import Callable
from typing import Any

import httpx
from conftest import esperar, login, novo_aluno

# Critério da issue: o pedido chega a um estado final em até 10 s depois do 202.
PRAZO_PEDIDO_S = 10.0
# O evento turma_aberta passa por outbox, relay, RabbitMQ e Consulta.
PRAZO_EVENTO_S = 10.0
# O e-mail sai da Notificação depois do mesmo evento que confirma o pedido.
PRAZO_EMAIL_S = 10.0


def _pedir_matricula(gateway: httpx.Client, aluno: dict[str, str], turma_id: str) -> httpx.Response:
    return gateway.post(
        "/matriculas",
        json={"turma_id": turma_id},
        headers={**aluno, "Idempotency-Key": str(uuid.uuid4())},
    )


def _aceitar_pedido(gateway: httpx.Client, aluno: dict[str, str], turma_id: str) -> str:
    resposta = _pedir_matricula(gateway, aluno, turma_id)
    assert resposta.status_code == 202, resposta.text
    corpo = resposta.json()
    assert corpo["status"] == "em_processamento"
    uuid.UUID(corpo["pedido_id"])
    return corpo["pedido_id"]


def _esperar_pedido_final(
    gateway: httpx.Client, aluno: dict[str, str], pedido_id: str
) -> dict[str, Any]:
    def consultar() -> dict[str, Any] | None:
        resposta = gateway.get(f"/matriculas/{pedido_id}", headers=aluno)
        assert resposta.status_code == 200, resposta.text
        pedido = resposta.json()
        return None if pedido["status"] == "em_processamento" else pedido

    return esperar(consultar, PRAZO_PEDIDO_S, f"pedido {pedido_id} sair de em_processamento")


def test_coordenacao_abre_turma_que_aparece_em_get_turmas(
    gateway: httpx.Client,
    coordenacao: dict[str, str],
    abrir_turma: Callable[[int], dict[str, Any]],
) -> None:
    turma = abrir_turma(30)

    def listada() -> dict[str, Any] | None:
        resposta = gateway.get("/turmas", headers=coordenacao)
        assert resposta.status_code == 200, resposta.text
        return next((t for t in resposta.json() if t["turma_id"] == turma["turma_id"]), None)

    listada_em = esperar(listada, PRAZO_EVENTO_S, f"turma {turma['turma_id']} em GET /turmas")
    assert listada_em == {**turma, "vagas_restantes": 30, "versao": 1}

    resposta = gateway.get(f"/turmas/{turma['turma_id']}", headers=coordenacao)
    assert resposta.status_code == 200, resposta.text
    assert resposta.json() == listada_em

    repetida = gateway.post("/turmas", json=turma, headers=coordenacao)
    assert repetida.status_code == 409, repetida.text
    assert repetida.json()["erro"] == "turma_existente"


def test_aluno_tem_matricula_confirmada_e_recebe_email(
    gateway: httpx.Client,
    provedor_email: httpx.Client,
    abrir_turma: Callable[[int], dict[str, Any]],
) -> None:
    turma = abrir_turma(5)
    aluno_id = novo_aluno()
    aluno = login(gateway, aluno_id)

    inicio = time.monotonic()
    pedido_id = _aceitar_pedido(gateway, aluno, turma["turma_id"])
    pedido = _esperar_pedido_final(gateway, aluno, pedido_id)
    decorrido = time.monotonic() - inicio

    assert pedido == {
        "pedido_id": pedido_id,
        "turma_id": turma["turma_id"],
        "status": "confirmada",
        "motivo": None,
    }
    assert decorrido <= PRAZO_PEDIDO_S

    para = f"{aluno_id}@aluno.ufpb.br"

    def emails_recebidos() -> list[dict[str, Any]] | None:
        resposta = provedor_email.get("/emails", params={"para": para})
        assert resposta.status_code == 200, resposta.text
        return resposta.json() or None

    emails = esperar(emails_recebidos, PRAZO_EMAIL_S, f"e-mail para {para}")
    # O aluno é novo e fez um único pedido: exatamente um e-mail, o da confirmação.
    assert len(emails) == 1, emails
    email = emails[0]
    assert email["para"] == para
    assert "confirmada" in f"{email['assunto']} {email['corpo']}".lower()
    assert turma["turma_id"] in email["corpo"]

    def vaga_descontada() -> dict[str, Any] | None:
        resposta = gateway.get(f"/turmas/{turma['turma_id']}", headers=aluno)
        if resposta.status_code != 200:
            return None
        atual = resposta.json()
        return atual if atual["vagas_restantes"] == 4 else None

    # A Consulta lê a turma pelo Cache-Aside; o evento de confirmação atualiza a chave.
    atual = esperar(vaga_descontada, PRAZO_EVENTO_S, "vaga descontada em GET /turmas/{id}")
    assert atual["versao"] == 2


def test_turma_lotada_recusa_o_pedido_seguinte_com_sem_vaga(
    gateway: httpx.Client,
    provedor_email: httpx.Client,
    abrir_turma: Callable[[int], dict[str, Any]],
) -> None:
    turma = abrir_turma(1)

    primeiro = login(gateway, novo_aluno())
    pedido_primeiro = _aceitar_pedido(gateway, primeiro, turma["turma_id"])
    assert _esperar_pedido_final(gateway, primeiro, pedido_primeiro)["status"] == "confirmada"

    segundo_id = novo_aluno()
    segundo = login(gateway, segundo_id)
    pedido_segundo = _aceitar_pedido(gateway, segundo, turma["turma_id"])
    assert _esperar_pedido_final(gateway, segundo, pedido_segundo) == {
        "pedido_id": pedido_segundo,
        "turma_id": turma["turma_id"],
        "status": "recusada",
        "motivo": "sem_vaga",
    }

    # Outro aluno não enxerga o pedido (404, não 403).
    alheio = gateway.get(f"/matriculas/{pedido_segundo}", headers=primeiro)
    assert alheio.status_code == 404, alheio.text


def test_aluno_com_id_terminado_em_9_recebe_422(
    gateway: httpx.Client,
    abrir_turma: Callable[[int], dict[str, Any]],
) -> None:
    turma = abrir_turma(5)
    aluno = login(gateway, novo_aluno(final=9))

    resposta = _pedir_matricula(gateway, aluno, turma["turma_id"])

    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["erro"] == "prerequisito_pendente"


def test_coordenacao_nao_pede_matricula_e_aluno_nao_abre_turma(
    gateway: httpx.Client,
    coordenacao: dict[str, str],
) -> None:
    aluno = login(gateway, novo_aluno())

    resposta = gateway.post(
        "/turmas", json={"turma_id": "X", "nome": "X", "capacidade": 1}, headers=aluno
    )
    assert resposta.status_code == 403, resposta.text
    assert resposta.json()["erro"] == "sem_permissao"

    resposta = _pedir_matricula(gateway, coordenacao, "X")
    assert resposta.status_code == 403, resposta.text
    assert resposta.json()["erro"] == "sem_permissao"
