"""Consumidor de `consulta.eventos`: mantém o read model da Consulta (ADR-002).

Aplica `turma_aberta`, `matricula_confirmada` e `matricula_recusada` em
`turmas_leitura` e `pedidos_leitura` e atualiza a chave `turma:{id}` no Redis.
A entrega é at-least-once e sem ordem garantida, então todo efeito é
idempotente: a `versao` da turma decide qual valor vale (ver docs/contratos.md).
"""

import asyncio
import json
import logging
import os
import random
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any, Literal, Protocol
from uuid import UUID

import aio_pika
import asyncpg
import redis.asyncio as redis
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

log = logging.getLogger(__name__)

FILA = "consulta.eventos"
TENTATIVAS = 5


# ---------- Formato dos eventos ----------
# Espelha contracts/mensagens/*.schema.json. O jsonschema só existe nas dependências de
# desenvolvimento e a pasta contracts/ fica fora da imagem Docker, então a validação em
# produção usa Pydantic. Os testes conferem que os exemplos do contrato passam nos dois.


class _Estrito(BaseModel):
    # strict: "5" não vira 5, como no JSON Schema; extra=forbid: additionalProperties false.
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class DadosTurmaAberta(_Estrito):
    turma_id: str = Field(min_length=1)
    nome: str = Field(min_length=1)
    capacidade: int = Field(ge=1)
    vagas_restantes: int = Field(ge=0)
    versao: int = Field(ge=1)


class DadosMatriculaConfirmada(_Estrito):
    pedido_id: UUID
    aluno_id: str = Field(min_length=1)
    turma_id: str = Field(min_length=1)
    vagas_restantes: int = Field(ge=0)
    versao: int = Field(ge=1)


class DadosMatriculaRecusada(_Estrito):
    pedido_id: UUID
    aluno_id: str = Field(min_length=1)
    turma_id: str = Field(min_length=1)
    motivo: Literal["sem_vaga", "ja_matriculado", "turma_inexistente"]


class TurmaAberta(_Estrito):
    evento_id: UUID
    tipo: Literal["turma_aberta"]
    ocorrido_em: datetime
    dados: DadosTurmaAberta


class MatriculaConfirmada(_Estrito):
    evento_id: UUID
    tipo: Literal["matricula_confirmada"]
    ocorrido_em: datetime
    dados: DadosMatriculaConfirmada


class MatriculaRecusada(_Estrito):
    evento_id: UUID
    tipo: Literal["matricula_recusada"]
    ocorrido_em: datetime
    dados: DadosMatriculaRecusada


Evento = Annotated[
    TurmaAberta | MatriculaConfirmada | MatriculaRecusada, Field(discriminator="tipo")
]
_EVENTO = TypeAdapter(Evento)


class EventoInvalido(Exception):
    """JSON malformado ou fora do contrato: falha permanente, vai para a DLQ."""


def interpretar(corpo: bytes) -> Evento:
    try:
        return _EVENTO.validate_json(corpo)
    except ValidationError as erro:
        raise EventoInvalido(str(erro)) from erro


# ---------- Read model ----------

# Exatamente o upsert de docs/contratos.md: só uma versão maior troca vagas_restantes,
# e nome/capacidade (que só vêm no turma_aberta) completam a linha quando chegam.
UPSERT_TURMA = """
INSERT INTO turmas_leitura (turma_id, nome, capacidade, vagas_restantes, versao)
VALUES ($1, $2, $3, $4, $5)
ON CONFLICT (turma_id) DO UPDATE
   SET vagas_restantes = CASE WHEN turmas_leitura.versao < EXCLUDED.versao
                              THEN EXCLUDED.vagas_restantes ELSE turmas_leitura.vagas_restantes END,
       versao          = GREATEST(turmas_leitura.versao, EXCLUDED.versao),
       nome            = COALESCE(turmas_leitura.nome, EXCLUDED.nome),
       capacidade      = COALESCE(turmas_leitura.capacidade, EXCLUDED.capacidade),
       atualizado_em   = now()
RETURNING turma_id, nome, capacidade, vagas_restantes, versao
"""

UPSERT_PEDIDO = """
INSERT INTO pedidos_leitura (pedido_id, aluno_id, turma_id, status, motivo)
VALUES ($1, $2, $3, $4, $5)
ON CONFLICT (pedido_id) DO UPDATE
   SET status        = EXCLUDED.status,
       motivo        = EXCLUDED.motivo,
       atualizado_em = now()
"""

# Grava turma:{id} só se o valor em cache não for mais novo. Sem isso, dois consumidores
# aplicando versões diferentes ao mesmo tempo podem terminar com a versão antiga no cache.
# Na mesma versão, só não troca uma linha que já tem nome por uma sem nome.
ATUALIZAR_CACHE_LUA = """
local atual = redis.call('GET', KEYS[1])
if atual then
  local ok, turma = pcall(cjson.decode, atual)
  if ok and type(turma) == 'table' and tonumber(turma['versao']) then
    local versao_atual = tonumber(turma['versao'])
    local versao_nova = tonumber(ARGV[2])
    if versao_atual > versao_nova then
      return 0
    end
    local tem_nome = turma['nome'] ~= nil and turma['nome'] ~= cjson.null
    if versao_atual == versao_nova and tem_nome and ARGV[4] == '0' then
      return 0
    end
  end
end
redis.call('SET', KEYS[1], ARGV[1], 'PX', ARGV[3])
return 1
"""


def chave_turma(turma_id: str) -> str:
    return f"turma:{turma_id}"


def ttl_com_jitter_ms(cache_ttl_s: float) -> int:
    # ±20%: chaves de turmas abertas juntas não expiram juntas (ver ADR-002, cache stampede).
    return max(1, int(cache_ttl_s * 1000 * random.uniform(0.8, 1.2)))


class ReadModel:
    def __init__(self, pool: asyncpg.Pool, cache: redis.Redis, cache_ttl_s: float) -> None:
        self._pool = pool
        self._cache = cache
        self._cache_ttl_s = cache_ttl_s
        self._atualizar_cache = cache.register_script(ATUALIZAR_CACHE_LUA)

    async def aplicar(self, evento: Evento) -> None:
        turma: dict[str, Any] | None = None
        async with self._pool.acquire() as conexao, conexao.transaction():
            match evento:
                case TurmaAberta(dados=d):
                    turma = await self._upsert_turma(
                        conexao, d.turma_id, d.nome, d.capacidade, d.vagas_restantes, d.versao
                    )
                case MatriculaConfirmada(dados=d):
                    turma = await self._upsert_turma(
                        conexao, d.turma_id, None, None, d.vagas_restantes, d.versao
                    )
                    await conexao.execute(
                        UPSERT_PEDIDO, d.pedido_id, d.aluno_id, d.turma_id, "confirmada", None
                    )
                case MatriculaRecusada(dados=d):
                    await conexao.execute(
                        UPSERT_PEDIDO, d.pedido_id, d.aluno_id, d.turma_id, "recusada", d.motivo
                    )

        if turma is not None:
            await self._gravar_cache(turma)

    @staticmethod
    async def _upsert_turma(
        conexao: asyncpg.Connection,
        turma_id: str,
        nome: str | None,
        capacidade: int | None,
        vagas_restantes: int,
        versao: int,
    ) -> dict[str, Any]:
        linha = await conexao.fetchrow(
            UPSERT_TURMA, turma_id, nome, capacidade, vagas_restantes, versao
        )
        return dict(linha)

    async def _gravar_cache(self, turma: dict[str, Any]) -> None:
        # O PostgreSQL é a fonte da verdade e a chave expira em segundos: se o Redis
        # falhar aqui, o evento não volta para a fila (nem vai para a DLQ) por isso.
        try:
            await self._atualizar_cache(
                keys=[chave_turma(turma["turma_id"])],
                args=[
                    json.dumps(turma, ensure_ascii=False),
                    turma["versao"],
                    ttl_com_jitter_ms(self._cache_ttl_s),
                    "1" if turma["nome"] is not None else "0",
                ],
            )
        except redis.RedisError:
            log.warning("não atualizou o cache de %s", turma["turma_id"], exc_info=True)


# ---------- Mensageria ----------


class Mensagem(Protocol):
    body: bytes
    message_id: str | None

    async def ack(self) -> None: ...

    async def nack(self, requeue: bool = True) -> None: ...


async def processar(
    mensagem: Mensagem,
    aplicar: Callable[[Evento], Awaitable[None]],
    espera_base_s: float = 0.2,
) -> None:
    """Aplica um evento e decide o ack, seguindo as regras de retry e DLQ do contrato."""
    try:
        evento = interpretar(mensagem.body)
    except EventoInvalido:
        log.warning("evento inválido %s enviado para a DLQ", mensagem.message_id, exc_info=True)
        await mensagem.nack(requeue=False)
        return

    for tentativa in range(1, TENTATIVAS + 1):
        try:
            await aplicar(evento)
        except Exception:
            if tentativa == TENTATIVAS:
                log.exception("evento %s falhou %d vezes; DLQ", evento.evento_id, TENTATIVAS)
                # Não usar requeue=True: no RabbitMQ 4 isso não conta para o x-delivery-limit
                # e a mensagem voltaria para a fila sem fim (ver docs/contratos.md).
                await mensagem.nack(requeue=False)
                return
            await asyncio.sleep(espera_base_s * 2 ** (tentativa - 1))
        else:
            await mensagem.ack()
            return


@dataclass(frozen=True)
class Config:
    database_url: str
    redis_url: str
    rabbitmq_url: str
    prefetch: int = 10
    cache_ttl_s: float = 5.0

    @classmethod
    def do_ambiente(cls) -> "Config":
        return cls(
            database_url=os.getenv(
                "DATABASE_URL", "postgresql://consulta_user:consulta@postgres:5432/consulta"
            ),
            redis_url=os.getenv("REDIS_URL", "redis://redis:6379/0"),
            rabbitmq_url=os.getenv("RABBITMQ_URL", "amqp://matricula:matricula@rabbitmq:5672/"),
            prefetch=int(os.getenv("PREFETCH", "10")),
            cache_ttl_s=float(os.getenv("CACHE_TTL_S", "5")),
        )


async def consumir(config: Config) -> None:
    """Conecta e consome até a conexão cair. Quem reconecta é `executar`."""
    pool = await asyncpg.create_pool(config.database_url, min_size=1, max_size=5)
    cache = redis.from_url(config.redis_url)
    conexao = await aio_pika.connect(config.rabbitmq_url)
    try:
        canal = await conexao.channel()
        await canal.set_qos(prefetch_count=config.prefetch)
        # ensure=False: a fila já existe (infra/rabbitmq/definitions.json); nenhum
        # serviço declara fila, nem passivamente.
        fila = await canal.get_queue(FILA, ensure=False)
        read_model = ReadModel(pool, cache, config.cache_ttl_s)
        log.info("consumindo %s", FILA)
        async with fila.iterator() as mensagens:
            async for mensagem in mensagens:
                await processar(mensagem, read_model.aplicar)
    finally:
        await conexao.close()
        await cache.aclose()
        await pool.close()


async def executar(config: Config, espera_reconexao_s: float = 2.0) -> None:
    # A Consulta sobe e responde /health mesmo com o broker ou o banco fora; o
    # consumidor fica tentando em segundo plano até conseguir.
    while True:
        try:
            await consumir(config)
        except Exception:
            log.exception("consumidor de %s caiu", FILA)
        await asyncio.sleep(espera_reconexao_s)


@asynccontextmanager
async def consumidor_em_segundo_plano() -> AsyncIterator[None]:
    """Roda o consumidor numa task durante a vida do app (usado no lifespan)."""
    tarefa = asyncio.create_task(executar(Config.do_ambiente()))
    try:
        yield
    finally:
        tarefa.cancel()
        with suppress(asyncio.CancelledError):
            await tarefa
