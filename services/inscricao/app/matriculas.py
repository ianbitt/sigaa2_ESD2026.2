"""POST /matriculas (ver docs/contratos.md: API interna, Inscrição).

Fluxo: valida os headers, devolve o pedido já aceito para a mesma chave de idempotência,
checa a elegibilidade na Base Acadêmica, reserva a chave no Redis e publica o pedido.
"""

import logging
import os
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Any
from urllib.parse import quote

import httpx
import redis.asyncio as redis
from fastapi import APIRouter, FastAPI, Header, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.fila import FILA, Publicador, publicador_em_funcionamento

log = logging.getLogger(__name__)

router = APIRouter()

TTL_IDEMPOTENCIA_S = 24 * 60 * 60

# A Base Acadêmica fica no caminho de toda matrícula: lenta, vira 503 rápido.
TIMEOUT_BASE_ACADEMICA = httpx.Timeout(0.5)
TIMEOUT_REDIS_S = 0.5


class PedidoMatricula(BaseModel):
    turma_id: str = Field(min_length=1)


@dataclass(frozen=True)
class Dependencias:
    redis: redis.Redis
    base_academica: httpx.AsyncClient
    publicador: Publicador


def chave_idempotencia(aluno_id: str, idempotency_key: str) -> str:
    return f"idem:{aluno_id}:{idempotency_key}"


def erro(status: int, codigo: str, mensagem: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"erro": codigo, "mensagem": mensagem})


def _indisponivel(servico: str) -> JSONResponse:
    return erro(503, "servico_indisponivel", f"{servico} indisponível. Tente novamente.")


def _aceito(pedido_id: str) -> JSONResponse:
    return JSONResponse(
        status_code=202, content={"pedido_id": pedido_id, "status": "em_processamento"}
    )


@asynccontextmanager
async def dependencias_em_funcionamento(app: FastAPI) -> AsyncIterator[None]:
    """Abre Redis, cliente HTTP e RabbitMQ das rotas (usado no lifespan)."""
    cliente_redis = redis.from_url(
        os.getenv("REDIS_URL", "redis://redis:6379/0"),
        decode_responses=True,
        socket_timeout=TIMEOUT_REDIS_S,
        socket_connect_timeout=TIMEOUT_REDIS_S,
    )
    base_academica = httpx.AsyncClient(
        base_url=os.getenv("BASE_ACADEMICA_URL", "http://base-academica:8000"),
        timeout=TIMEOUT_BASE_ACADEMICA,
        transport=getattr(app.state, "transport", None),
    )
    try:
        # Os testes de integração trocam a fila real por uma própria, para não tocar em
        # `matriculas.pedidos`, que o Vagas worker consome.
        async with publicador_em_funcionamento(getattr(app.state, "fila", FILA)) as publicador:
            app.state.dependencias = Dependencias(cliente_redis, base_academica, publicador)
            yield
    finally:
        await base_academica.aclose()
        await cliente_redis.aclose()


async def _elegivel(base_academica: httpx.AsyncClient, aluno_id: str, turma_id: str) -> bool:
    """Levanta httpx.HTTPError ou ValueError se a Base Acadêmica não deu uma resposta válida."""
    resposta = await base_academica.get(
        f"/alunos/{quote(aluno_id, safe='')}/elegibilidade", params={"turma_id": turma_id}
    )
    resposta.raise_for_status()
    elegivel = resposta.json()["elegivel"]
    if not isinstance(elegivel, bool):
        raise ValueError("campo elegivel não é booleano")
    return elegivel


@router.post("/matriculas", response_model=None)
async def pedir_matricula(
    request: Request,
    pedido: PedidoMatricula,
    x_usuario_id: Annotated[str | None, Header()] = None,
    idempotency_key: Annotated[str | None, Header()] = None,
) -> JSONResponse:
    if not x_usuario_id:
        return erro(422, "usuario_ausente", "O header X-Usuario-Id é obrigatório.")
    try:
        chave = str(uuid.UUID(idempotency_key or ""))
    except ValueError:
        return erro(422, "idempotency_key_invalida", "Idempotency-Key deve ser um UUID.")

    dep: Dependencias = request.app.state.dependencias
    chave_redis = chave_idempotencia(x_usuario_id, chave)

    try:
        existente = await dep.redis.get(chave_redis)
    except redis.RedisError:
        log.exception("Redis fora ao ler %s", chave_redis)
        return _indisponivel("Redis")
    if existente is not None:
        return _aceito(existente)

    try:
        elegivel = await _elegivel(dep.base_academica, x_usuario_id, pedido.turma_id)
    except (httpx.HTTPError, ValueError, KeyError):
        log.warning("Base Acadêmica indisponível ou inválida", exc_info=True)
        return _indisponivel("Base Acadêmica")
    if not elegivel:
        return erro(
            422,
            "prerequisito_pendente",
            f"O aluno não cumpre o pré-requisito da turma {pedido.turma_id}.",
        )

    pedido_id = str(uuid.uuid4())
    try:
        reservado = await dep.redis.set(chave_redis, pedido_id, nx=True, ex=TTL_IDEMPOTENCIA_S)
        if not reservado:
            # Outra requisição com a mesma chave reservou primeiro: devolve o pedido dela.
            vencedor = await dep.redis.get(chave_redis)
            if vencedor is not None:
                return _aceito(vencedor)
            # A chave expirou ou foi apagada entre o SET e o GET: não há pedido a devolver.
            return _indisponivel("Redis")
    except redis.RedisError:
        log.exception("Redis fora ao reservar %s", chave_redis)
        return _indisponivel("Redis")

    mensagem: dict[str, Any] = {
        "pedido_id": pedido_id,
        "aluno_id": x_usuario_id,
        "turma_id": pedido.turma_id,
        "criado_em": datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
    }
    try:
        await dep.publicador.publicar(mensagem)
    except Exception:
        log.exception("Falha ao publicar o pedido %s", pedido_id)
        # Sem apagar a chave, o cliente receberia o pedido_id de um pedido que nunca
        # entrou na fila ao repetir a requisição.
        try:
            await dep.redis.delete(chave_redis)
        except redis.RedisError:
            log.exception("Não apagou %s depois da falha de publicação", chave_redis)
        return _indisponivel("Fila de pedidos")

    return _aceito(pedido_id)
