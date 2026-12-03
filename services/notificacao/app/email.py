"""Valida o contrato e envia uma mensagem idempotente ao provedor."""

from typing import Annotated, Literal
from uuid import UUID

import httpx
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, TypeAdapter


class Estrito(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class DadosConfirmada(Estrito):
    pedido_id: UUID
    aluno_id: str = Field(min_length=1)
    turma_id: str = Field(min_length=1)
    vagas_restantes: int = Field(ge=0)
    versao: int = Field(ge=1)


class DadosRecusada(Estrito):
    pedido_id: UUID
    aluno_id: str = Field(min_length=1)
    turma_id: str = Field(min_length=1)
    motivo: Literal["sem_vaga", "ja_matriculado", "turma_inexistente"]


class Confirmada(Estrito):
    evento_id: UUID
    tipo: Literal["matricula_confirmada"]
    ocorrido_em: AwareDatetime
    dados: DadosConfirmada


class Recusada(Estrito):
    evento_id: UUID
    tipo: Literal["matricula_recusada"]
    ocorrido_em: AwareDatetime
    dados: DadosRecusada


EVENTO = TypeAdapter(Annotated[Confirmada | Recusada, Field(discriminator="tipo")])


class FalhaPermanente(Exception):
    pass


async def enviar(cliente: httpx.AsyncClient, evento):
    confirmada = isinstance(evento, Confirmada)
    assunto = "Matrícula confirmada" if confirmada else "Matrícula recusada"
    corpo = f"{assunto} na turma {evento.dados.turma_id}."
    if not confirmada:
        corpo += f" Motivo: {evento.dados.motivo}."
    resposta = await cliente.post(
        "/emails",
        json={
            "para": f"{evento.dados.aluno_id}@aluno.ufpb.br",
            "assunto": assunto,
            "corpo": corpo,
            "chave_idempotencia": str(evento.evento_id),
        },
    )
    if 400 <= resposta.status_code < 500 and resposta.status_code not in (408, 429):
        raise FalhaPermanente(f"Provedor recusou o e-mail: {resposta.status_code}")
    if resposta.status_code != 202:
        raise httpx.HTTPStatusError(
            "Provedor não aceitou o e-mail", request=resposta.request, response=resposta
        )
