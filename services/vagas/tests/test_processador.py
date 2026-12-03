import json
import uuid
from pathlib import Path

import jsonschema
import pytest

from app.processador import (
    Motivo,
    PedidoInvalido,
    PedidoMatricula,
    evento_confirmada,
    evento_id,
    evento_recusada,
    interpretar,
)

CONTRATOS = Path(__file__).resolve().parents[3] / "contracts"


def _exemplo(tipo: str) -> dict:
    return json.loads((CONTRATOS / "exemplos" / f"{tipo}.json").read_text())


def _validar_contra_schema(mensagem: dict, tipo: str) -> None:
    schema = json.loads((CONTRATOS / "mensagens" / f"{tipo}.schema.json").read_text())
    # Sem format_checker, o jsonschema ignora "format" (uuid, date-time).
    jsonschema.validate(
        mensagem, schema, format_checker=jsonschema.Draft202012Validator.FORMAT_CHECKER
    )


def _pedido() -> PedidoMatricula:
    return interpretar(json.dumps(_exemplo("pedido_matricula")).encode())


# ---------- Formato do pedido ----------


def test_exemplo_do_contrato_e_aceito():
    exemplo = _exemplo("pedido_matricula")
    _validar_contra_schema(exemplo, "pedido_matricula")

    pedido = interpretar(json.dumps(exemplo).encode())

    assert str(pedido.pedido_id) == exemplo["pedido_id"]
    assert (pedido.aluno_id, pedido.turma_id) == (exemplo["aluno_id"], exemplo["turma_id"])


def _alterado(**campos) -> dict:
    pedido = _exemplo("pedido_matricula")
    for campo, valor in campos.items():
        if valor is None:
            del pedido[campo]
        else:
            pedido[campo] = valor
    return pedido


INVALIDOS = {
    "campo-extra": _alterado(prioridade=1),
    "pedido-id-nao-uuid": _alterado(pedido_id="p1"),
    "aluno-id-vazio": _alterado(aluno_id=""),
    "turma-id-numero": _alterado(turma_id=7),
    "sem-criado-em": _alterado(criado_em=None),
}


@pytest.mark.parametrize("pedido", INVALIDOS.values(), ids=INVALIDOS.keys())
def test_pedidos_fora_do_contrato_sao_rejeitados(pedido):
    with pytest.raises(jsonschema.ValidationError):
        _validar_contra_schema(pedido, "pedido_matricula")

    with pytest.raises(PedidoInvalido):
        interpretar(json.dumps(pedido).encode())


@pytest.mark.parametrize("corpo", [b"", b"nao e json", b"[]", b"\xff", b'{"pedido_id": "x"}'])
def test_corpo_malformado_e_rejeitado(corpo):
    with pytest.raises(PedidoInvalido):
        interpretar(corpo)


def test_criado_em_que_nao_e_data_e_rejeitado():
    # Fora da lista acima porque o jsonschema só confere date-time com o pacote
    # rfc3339-validator, que não está em requirements-dev.txt.
    with pytest.raises(PedidoInvalido):
        interpretar(json.dumps(_alterado(criado_em="ontem")).encode())


# ---------- Eventos do outbox ----------


def test_matricula_confirmada_segue_o_schema():
    pedido = _pedido()

    evento = evento_confirmada(pedido, vagas_restantes=199, versao=2)

    _validar_contra_schema(evento, "matricula_confirmada")
    assert evento["dados"] == {
        "pedido_id": str(pedido.pedido_id),
        "aluno_id": pedido.aluno_id,
        "turma_id": pedido.turma_id,
        "vagas_restantes": 199,
        "versao": 2,
    }


@pytest.mark.parametrize("motivo", list(Motivo))
def test_matricula_recusada_segue_o_schema(motivo):
    evento = evento_recusada(_pedido(), motivo)

    _validar_contra_schema(evento, "matricula_recusada")
    assert evento["dados"]["motivo"] == motivo.value


def test_evento_id_e_o_mesmo_na_reentrega_e_muda_por_pedido_e_tipo():
    pedido = _pedido()
    outro = uuid.uuid4()

    primeiro = evento_recusada(pedido, Motivo.SEM_VAGA)["evento_id"]
    reentrega = evento_recusada(pedido, Motivo.SEM_VAGA)["evento_id"]

    assert primeiro == reentrega == str(evento_id(pedido.pedido_id, "matricula_recusada"))
    assert evento_confirmada(pedido, 0, 2)["evento_id"] != primeiro
    assert evento_id(outro, "matricula_recusada") != evento_id(
        pedido.pedido_id, "matricula_recusada"
    )
