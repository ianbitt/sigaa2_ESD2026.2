"""Transação de matrícula do Vagas worker (ADR-001).

Um pedido vira, numa única transação no db `vagas`, o desconto da vaga, a linha em
`matriculas` e o evento no outbox; ou só o evento `matricula_recusada`. Quem decide o
ack da mensagem é `app/worker.py`, depois que `Processador.efetivar` retorna (COMMIT feito).
"""

import json
import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any
from uuid import UUID

import asyncpg
from pydantic import BaseModel, ConfigDict, Field, ValidationError

log = logging.getLogger(__name__)


# ---------- Formato do pedido ----------
# Espelha contracts/mensagens/pedido_matricula.schema.json. Como na Consulta, a validação
# em produção usa Pydantic (contracts/ fica fora da imagem e o jsonschema é só de dev), e
# os testes conferem que o exemplo do contrato e os casos inválidos concordam com o schema.


class PedidoMatricula(BaseModel):
    # strict + extra=forbid: mesmo comportamento do JSON Schema (additionalProperties false).
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    pedido_id: UUID
    aluno_id: str = Field(min_length=1)
    turma_id: str = Field(min_length=1)
    criado_em: datetime


class PedidoInvalido(Exception):
    """JSON malformado ou fora do contrato: falha permanente, vai para a DLQ."""


def interpretar(corpo: bytes) -> PedidoMatricula:
    try:
        return PedidoMatricula.model_validate_json(corpo)
    except ValidationError as erro:
        raise PedidoInvalido(str(erro)) from erro


# ---------- Eventos gravados no outbox ----------


class Motivo(StrEnum):
    SEM_VAGA = "sem_vaga"
    JA_MATRICULADO = "ja_matriculado"
    TURMA_INEXISTENTE = "turma_inexistente"


def evento_id(pedido_id: UUID, tipo: str) -> UUID:
    # Determinístico: a reentrega de um pedido gera o mesmo evento_id, e o UNIQUE de
    # outbox.evento_id (com ON CONFLICT DO NOTHING) impede o evento duplicado.
    return uuid.uuid5(pedido_id, tipo)


def _agora() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def evento_confirmada(pedido: PedidoMatricula, vagas_restantes: int, versao: int) -> dict[str, Any]:
    return {
        "evento_id": str(evento_id(pedido.pedido_id, "matricula_confirmada")),
        "tipo": "matricula_confirmada",
        "ocorrido_em": _agora(),
        "dados": {
            "pedido_id": str(pedido.pedido_id),
            "aluno_id": pedido.aluno_id,
            "turma_id": pedido.turma_id,
            "vagas_restantes": vagas_restantes,
            "versao": versao,
        },
    }


def evento_recusada(pedido: PedidoMatricula, motivo: Motivo) -> dict[str, Any]:
    return {
        "evento_id": str(evento_id(pedido.pedido_id, "matricula_recusada")),
        "tipo": "matricula_recusada",
        "ocorrido_em": _agora(),
        "dados": {
            "pedido_id": str(pedido.pedido_id),
            "aluno_id": pedido.aluno_id,
            "turma_id": pedido.turma_id,
            "motivo": motivo.value,
        },
    }


# ---------- Transação ----------

# UPDATE condicional (ADR-001): o lock da linha da turma serializa os workers, e o
# `vagas > 0` é reavaliado depois da espera pelo lock, então a vaga nunca fica negativa.
DESCONTAR_VAGA = """
UPDATE turmas SET vagas = vagas - 1, versao = versao + 1
 WHERE id = $1 AND vagas > 0
RETURNING vagas, versao
"""

INSERIR_MATRICULA = """
INSERT INTO matriculas (pedido_id, aluno_id, turma_id) VALUES ($1, $2, $3)
"""

INSERIR_OUTBOX = """
INSERT INTO outbox (evento_id, tipo, payload) VALUES ($1, $2, $3::jsonb)
ON CONFLICT (evento_id) DO NOTHING
"""

SITUACAO_DO_PEDIDO = """
SELECT EXISTS (SELECT 1 FROM matriculas WHERE pedido_id = $1)                    AS reentrega,
       EXISTS (SELECT 1 FROM matriculas WHERE aluno_id = $2 AND turma_id = $3) AS ja_matriculado,
       EXISTS (SELECT 1 FROM turmas WHERE id = $3)                               AS turma_existe
"""


class Desfecho(StrEnum):
    CONFIRMADA = "confirmada"
    RECUSADA = "recusada"
    REENTREGA = "reentrega"  # o pedido já tinha virado matrícula: nada é gravado


@dataclass(frozen=True)
class Resultado:
    desfecho: Desfecho
    motivo: Motivo | None = None


class ConflitoInesperado(Exception):
    """UNIQUE violado, mas a matrícula que causou o conflito não aparece: tenta de novo."""


class Processador:
    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def efetivar(self, pedido: PedidoMatricula) -> Resultado:
        """Executa a transação do ADR-001. Retornar significa que o COMMIT foi feito."""
        async with self._pool.acquire() as conexao:
            try:
                async with conexao.transaction():
                    linha = await conexao.fetchrow(DESCONTAR_VAGA, pedido.turma_id)
                    if linha is None:
                        return await self._sem_desconto(conexao, pedido, apos_conflito=False)
                    await conexao.execute(
                        INSERIR_MATRICULA, pedido.pedido_id, pedido.aluno_id, pedido.turma_id
                    )
                    evento = evento_confirmada(pedido, linha["vagas"], linha["versao"])
                    await self._gravar_evento(conexao, evento)
                    return Resultado(Desfecho.CONFIRMADA)
            except asyncpg.UniqueViolationError:
                # O rollback devolveu a vaga; a decisão sai numa transação nova.
                pass

            async with conexao.transaction():
                return await self._sem_desconto(conexao, pedido, apos_conflito=True)

    async def _sem_desconto(
        self, conexao: asyncpg.Connection, pedido: PedidoMatricula, apos_conflito: bool
    ) -> Resultado:
        situacao = await conexao.fetchrow(
            SITUACAO_DO_PEDIDO, pedido.pedido_id, pedido.aluno_id, pedido.turma_id
        )
        # A reentrega e o "já matriculado" são checados também quando não há vaga: um pedido
        # confirmado e reentregue depois que a turma lotou não pode virar recusa por sem_vaga.
        if situacao["reentrega"]:
            log.info("pedido %s reentregue; já era matrícula", pedido.pedido_id)
            return Resultado(Desfecho.REENTREGA)
        if situacao["ja_matriculado"]:
            motivo = Motivo.JA_MATRICULADO
        elif apos_conflito:
            # Linhas de matriculas nunca são apagadas, então o conflito tem de aparecer aqui.
            raise ConflitoInesperado(str(pedido.pedido_id))
        elif not situacao["turma_existe"]:
            motivo = Motivo.TURMA_INEXISTENTE
        else:
            motivo = Motivo.SEM_VAGA

        await self._gravar_evento(conexao, evento_recusada(pedido, motivo))
        return Resultado(Desfecho.RECUSADA, motivo)

    @staticmethod
    async def _gravar_evento(conexao: asyncpg.Connection, evento: dict[str, Any]) -> None:
        await conexao.execute(
            INSERIR_OUTBOX,
            UUID(evento["evento_id"]),
            evento["tipo"],
            json.dumps(evento, ensure_ascii=False),
        )
