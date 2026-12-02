import json
from pathlib import Path

import jsonschema
import pytest

from app.consumidor import (
    TENTATIVAS,
    EventoInvalido,
    MatriculaConfirmada,
    MatriculaRecusada,
    TurmaAberta,
    interpretar,
    processar,
    ttl_com_jitter_ms,
)

CONTRATOS = Path(__file__).resolve().parents[3] / "contracts"
TIPOS = {
    "turma_aberta": TurmaAberta,
    "matricula_confirmada": MatriculaConfirmada,
    "matricula_recusada": MatriculaRecusada,
}


def _exemplo(tipo: str) -> dict:
    return json.loads((CONTRATOS / "exemplos" / f"{tipo}.json").read_text())


def _validar_contra_schema(evento: dict, tipo: str) -> None:
    schema = json.loads((CONTRATOS / "mensagens" / f"{tipo}.schema.json").read_text())
    # Sem format_checker, o jsonschema ignora "format" (uuid, date-time).
    jsonschema.validate(
        evento, schema, format_checker=jsonschema.Draft202012Validator.FORMAT_CHECKER
    )


# ---------- Formato dos eventos ----------


@pytest.mark.parametrize("tipo", TIPOS)
def test_exemplos_do_contrato_sao_aceitos(tipo):
    exemplo = _exemplo(tipo)
    _validar_contra_schema(exemplo, tipo)

    evento = interpretar(json.dumps(exemplo).encode())

    assert isinstance(evento, TIPOS[tipo])
    assert evento.dados.turma_id == exemplo["dados"]["turma_id"]


def _alterado(tipo: str, caminho: tuple[str, ...], valor) -> dict:
    exemplo = _exemplo(tipo)
    alvo = exemplo
    for chave in caminho[:-1]:
        alvo = alvo[chave]
    alvo[caminho[-1]] = valor
    return exemplo


INVALIDOS = {
    "campo-extra": _alterado("turma_aberta", ("dados", "professor"), "x"),
    "versao-zero": _alterado("turma_aberta", ("dados", "versao"), 0),
    "versao-como-texto": _alterado("matricula_confirmada", ("dados", "versao"), "2"),
    "vagas-negativas": _alterado("matricula_confirmada", ("dados", "vagas_restantes"), -1),
    "pedido-id-nao-uuid": _alterado("matricula_confirmada", ("dados", "pedido_id"), "p1"),
    "motivo-fora-da-lista": _alterado("matricula_recusada", ("dados", "motivo"), "outro"),
    "turma-id-vazio": _alterado("matricula_recusada", ("dados", "turma_id"), ""),
    "tipo-desconhecido": _alterado("turma_aberta", ("tipo",), "turma_fechada"),
}


@pytest.mark.parametrize("evento", INVALIDOS.values(), ids=INVALIDOS.keys())
def test_eventos_fora_do_contrato_sao_rejeitados(evento):
    tipo = evento["tipo"] if evento["tipo"] in TIPOS else "turma_aberta"
    with pytest.raises(jsonschema.ValidationError):
        _validar_contra_schema(evento, tipo)

    with pytest.raises(EventoInvalido):
        interpretar(json.dumps(evento).encode())


@pytest.mark.parametrize("corpo", [b"", b"nao e json", b"[]", b'{"tipo": "turma_aberta"}'])
def test_corpo_malformado_e_rejeitado(corpo):
    with pytest.raises(EventoInvalido):
        interpretar(corpo)


def test_ttl_do_cache_tem_jitter_de_20_por_cento():
    ttls = [ttl_com_jitter_ms(5) for _ in range(500)]

    assert all(4000 <= ttl <= 6000 for ttl in ttls)
    assert len(set(ttls)) > 1


# ---------- Ack, retry e DLQ ----------


class MensagemFalsa:
    def __init__(self, corpo: bytes) -> None:
        self.body = corpo
        self.message_id = "m1"
        self.acks = 0
        self.nacks: list[bool] = []

    async def ack(self) -> None:
        self.acks += 1

    async def nack(self, requeue: bool = True) -> None:
        self.nacks.append(requeue)


def _mensagem_valida() -> MensagemFalsa:
    return MensagemFalsa(json.dumps(_exemplo("matricula_confirmada")).encode())


class AplicarFalso:
    def __init__(self, falhas: int) -> None:
        self.falhas = falhas
        self.chamadas = 0

    async def __call__(self, _evento) -> None:
        self.chamadas += 1
        if self.chamadas <= self.falhas:
            raise ConnectionError("banco fora")


async def test_ack_depois_de_aplicar():
    mensagem, aplicar = _mensagem_valida(), AplicarFalso(falhas=0)

    await processar(mensagem, aplicar, espera_base_s=0)

    assert aplicar.chamadas == 1
    assert (mensagem.acks, mensagem.nacks) == (1, [])


async def test_evento_invalido_vai_para_a_dlq_sem_aplicar():
    mensagem, aplicar = MensagemFalsa(b"nao e json"), AplicarFalso(falhas=0)

    await processar(mensagem, aplicar, espera_base_s=0)

    assert aplicar.chamadas == 0
    assert (mensagem.acks, mensagem.nacks) == (0, [False])


async def test_falha_temporaria_tenta_de_novo_e_da_ack():
    mensagem, aplicar = _mensagem_valida(), AplicarFalso(falhas=2)

    await processar(mensagem, aplicar, espera_base_s=0)

    assert aplicar.chamadas == 3
    assert (mensagem.acks, mensagem.nacks) == (1, [])


async def test_falha_que_nao_passa_vai_para_a_dlq_depois_de_5_tentativas():
    mensagem, aplicar = _mensagem_valida(), AplicarFalso(falhas=99)

    await processar(mensagem, aplicar, espera_base_s=0)

    assert aplicar.chamadas == TENTATIVAS == 5
    assert (mensagem.acks, mensagem.nacks) == (0, [False])
