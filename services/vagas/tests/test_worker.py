import json
from pathlib import Path

from app.worker import TENTATIVAS, processar

CONTRATOS = Path(__file__).resolve().parents[3] / "contracts"


class MensagemFalsa:
    def __init__(self, corpo: bytes, ordem: list[str] | None = None) -> None:
        self.body = corpo
        self.message_id = "m1"
        self.acks = 0
        self.nacks: list[bool] = []
        self.ordem = ordem if ordem is not None else []

    async def ack(self) -> None:
        self.acks += 1
        self.ordem.append("ack")

    async def nack(self, requeue: bool = True) -> None:
        self.nacks.append(requeue)
        self.ordem.append("nack")


def _mensagem_valida(ordem: list[str] | None = None) -> MensagemFalsa:
    corpo = (CONTRATOS / "exemplos" / "pedido_matricula.json").read_bytes()
    return MensagemFalsa(corpo, ordem)


class EfetivarFalso:
    def __init__(self, falhas: int, ordem: list[str] | None = None) -> None:
        self.falhas = falhas
        self.chamadas = 0
        self.ordem = ordem if ordem is not None else []

    async def __call__(self, _pedido) -> None:
        self.chamadas += 1
        if self.chamadas <= self.falhas:
            raise ConnectionError("banco fora")
        self.ordem.append("commit")


async def test_ack_so_depois_do_commit():
    ordem: list[str] = []
    mensagem, efetivar = _mensagem_valida(ordem), EfetivarFalso(falhas=0, ordem=ordem)

    await processar(mensagem, efetivar, espera_base_s=0)

    assert ordem == ["commit", "ack"]
    assert (mensagem.acks, mensagem.nacks) == (1, [])


async def test_pedido_invalido_vai_para_a_dlq_sem_tocar_no_banco():
    mensagem, efetivar = MensagemFalsa(b"nao e json"), EfetivarFalso(falhas=0)

    await processar(mensagem, efetivar, espera_base_s=0)

    assert efetivar.chamadas == 0
    assert (mensagem.acks, mensagem.nacks) == (0, [False])


async def test_pedido_fora_do_schema_vai_para_a_dlq():
    pedido = json.loads((CONTRATOS / "exemplos" / "pedido_matricula.json").read_text())
    pedido["pedido_id"] = "nao-e-uuid"
    mensagem, efetivar = MensagemFalsa(json.dumps(pedido).encode()), EfetivarFalso(falhas=0)

    await processar(mensagem, efetivar, espera_base_s=0)

    assert efetivar.chamadas == 0
    assert (mensagem.acks, mensagem.nacks) == (0, [False])


async def test_falha_temporaria_tenta_de_novo_e_da_ack():
    mensagem, efetivar = _mensagem_valida(), EfetivarFalso(falhas=2)

    await processar(mensagem, efetivar, espera_base_s=0)

    assert efetivar.chamadas == 3
    assert (mensagem.acks, mensagem.nacks) == (1, [])


async def test_falha_que_nao_passa_vai_para_a_dlq_depois_de_5_tentativas():
    mensagem, efetivar = _mensagem_valida(), EfetivarFalso(falhas=99)

    await processar(mensagem, efetivar, espera_base_s=0)

    assert efetivar.chamadas == TENTATIVAS == 5
    assert (mensagem.acks, mensagem.nacks) == (0, [False])


async def test_backoff_dobra_a_cada_tentativa(monkeypatch):
    esperas: list[float] = []

    async def dormir(segundos: float) -> None:
        esperas.append(segundos)

    monkeypatch.setattr("app.worker.asyncio.sleep", dormir)

    await processar(_mensagem_valida(), EfetivarFalso(falhas=99), espera_base_s=0.1)

    assert esperas == [0.1, 0.2, 0.4, 0.8]
