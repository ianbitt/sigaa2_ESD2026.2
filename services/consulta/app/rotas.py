"""Rotas de leitura da Consulta (docs/contratos.md: API interna, Consulta).

Turmas vêm do Cache-Aside (app/cache.py). Pedidos são lidos direto de
`pedidos_leitura`: o contrato não define chave de cache para eles, e cada aluno
consulta só os próprios pedidos.
"""

import os
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Annotated, Any

import asyncpg
import redis.asyncio as redis
from fastapi import APIRouter, FastAPI, Header, Request
from fastapi.responses import JSONResponse

from app.cache import CacheTurmas, RedisTurmas, Turma

router = APIRouter()

# Sem timeout curto, um Redis que parou de responder (em vez de recusar a conexão)
# prenderia cada leitura até o timeout padrão do sistema. O contrato não define
# variável para isso.
TIMEOUT_REDIS_S = 0.25

SELECT_TURMA = """
SELECT turma_id, nome, capacidade, vagas_restantes, versao
  FROM turmas_leitura WHERE turma_id = $1
"""
SELECT_IDS_DAS_TURMAS = "SELECT turma_id FROM turmas_leitura ORDER BY turma_id"
SELECT_PEDIDO = """
SELECT pedido_id::text, aluno_id, turma_id, status, motivo
  FROM pedidos_leitura WHERE pedido_id = $1
"""


class Repositorio:
    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def turma(self, turma_id: str) -> Turma | None:
        linha = await self._pool.fetchrow(SELECT_TURMA, turma_id)
        return dict(linha) if linha else None

    async def ids_das_turmas(self) -> list[str]:
        return [linha["turma_id"] for linha in await self._pool.fetch(SELECT_IDS_DAS_TURMAS)]

    async def pedido(self, pedido_id: uuid.UUID) -> dict[str, Any] | None:
        linha = await self._pool.fetchrow(SELECT_PEDIDO, pedido_id)
        return dict(linha) if linha else None


@dataclass(frozen=True)
class Leitura:
    repositorio: Repositorio
    cache: CacheTurmas


@asynccontextmanager
async def leitura_em_funcionamento(app: FastAPI) -> AsyncIterator[None]:
    """Abre o pool do PostgreSQL e o cliente do Redis das rotas (usado no lifespan)."""
    pool = await asyncpg.create_pool(
        os.getenv("DATABASE_URL", "postgresql://consulta_user:consulta@postgres:5432/consulta"),
        min_size=1,
        max_size=10,
    )
    cliente = redis.from_url(
        os.getenv("REDIS_URL", "redis://redis:6379/0"),
        socket_timeout=TIMEOUT_REDIS_S,
        socket_connect_timeout=TIMEOUT_REDIS_S,
    )
    repositorio = Repositorio(pool)
    redis_turmas = RedisTurmas(cliente, float(os.getenv("CACHE_TTL_S", "5")))
    app.state.leitura = Leitura(repositorio, CacheTurmas(redis_turmas, repositorio.turma))
    try:
        yield
    finally:
        await cliente.aclose()
        await pool.close()


def _erro(status: int, erro: str, mensagem: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"erro": erro, "mensagem": mensagem})


def _leitura(request: Request) -> Leitura:
    return request.app.state.leitura


@router.get("/turmas")
async def listar_turmas(request: Request) -> list[Turma]:
    leitura = _leitura(request)
    # O contrato só tem chave de cache por turma; a lista de ids vem do banco (uma
    # consulta só pela chave primária) e os dados de cada turma, do Redis.
    ids = await leitura.repositorio.ids_das_turmas()
    turmas = await leitura.cache.obter_varias(ids)
    return [turma for turma in turmas if turma is not None]


@router.get("/turmas/{turma_id}", response_model=None)
async def obter_turma(request: Request, turma_id: str) -> Turma | JSONResponse:
    turma = await _leitura(request).cache.obter(turma_id)
    if turma is None:
        return _erro(404, "turma_inexistente", f"A turma {turma_id} não existe.")
    return turma


@router.get("/matriculas/{pedido_id}", response_model=None)
async def obter_pedido(
    request: Request,
    pedido_id: str,
    x_usuario_id: Annotated[str | None, Header()] = None,
) -> dict[str, Any] | JSONResponse:
    try:
        id_valido = uuid.UUID(pedido_id)
    except ValueError:
        # A Inscrição só gera UUIDs: um id fora desse formato nunca vai existir.
        return _pedido_inexistente(pedido_id)

    pedido = await _leitura(request).repositorio.pedido(id_valido)
    if pedido is None:
        # O pedido foi aceito (202) mas o evento ainda não chegou à Consulta.
        return {
            "pedido_id": str(id_valido),
            "turma_id": None,
            "status": "em_processamento",
            "motivo": None,
        }
    if pedido.pop("aluno_id") != x_usuario_id:
        # 404, não 403: não revela que existe um pedido com esse id.
        return _pedido_inexistente(pedido_id)
    return pedido


def _pedido_inexistente(pedido_id: str) -> JSONResponse:
    return _erro(404, "pedido_inexistente", f"O pedido {pedido_id} não existe.")
