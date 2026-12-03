"""Cache-Aside das turmas no Redis (ADR-002; docs/contratos.md: Redis).

Leitura: Redis primeiro. No miss, só quem pega o lock `lock:turma:{id}` vai ao
PostgreSQL e grava o resultado; as outras requisições esperam o valor aparecer
no Redis. Sem o lock, uma chave de turma disputada que expira no pico mandaria
centenas de leituras iguais ao banco ao mesmo tempo (cache stampede).

Se o Redis estiver fora, a leitura vai direto ao PostgreSQL: o cache acelera,
mas não é necessário para responder.
"""

import asyncio
import json
import logging
import uuid
from collections.abc import Awaitable, Callable
from contextlib import suppress
from typing import Any, Protocol

import redis.asyncio as redis

from app.consumidor import ATUALIZAR_CACHE_LUA, chave_turma, ttl_com_jitter_ms

log = logging.getLogger(__name__)

Turma = dict[str, Any]

LOCK_PX_MS = 200
# Um pouco mais que o lock: depois disso, quem recomputava travou ou caiu, e a
# requisição lê direto do banco em vez de esperar para sempre.
ESPERA_PELO_LOCK_S = 0.25
INTERVALO_DE_ESPERA_S = 0.01

# Só apaga o lock se ele ainda for de quem o pegou: se a leitura demorou mais que
# os 200 ms, o lock já expirou e pode ser de outra requisição.
SOLTAR_LOCK_LUA = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
  return redis.call('DEL', KEYS[1])
end
return 0
"""


def chave_lock(turma_id: str) -> str:
    return f"lock:turma:{turma_id}"


class RedisTurmas:
    """As operações do Redis que o Cache-Aside usa, com as chaves do contrato."""

    def __init__(self, cliente: redis.Redis, cache_ttl_s: float) -> None:
        self._cliente = cliente
        self._cache_ttl_s = cache_ttl_s
        # Mesmo script do consumidor: não deixa o cache voltar para uma versão antiga
        # se o consumidor gravar um valor novo enquanto esta leitura ia ao banco.
        self._gravar = cliente.register_script(ATUALIZAR_CACHE_LUA)
        self._soltar = cliente.register_script(SOLTAR_LOCK_LUA)

    async def ler(self, turma_ids: list[str]) -> list[Turma | None]:
        valores = await self._cliente.mget([chave_turma(t) for t in turma_ids])
        return [_decodificar(v) for v in valores]

    async def travar(self, turma_id: str, token: str) -> bool:
        return bool(await self._cliente.set(chave_lock(turma_id), token, nx=True, px=LOCK_PX_MS))

    async def soltar(self, turma_id: str, token: str) -> None:
        await self._soltar(keys=[chave_lock(turma_id)], args=[token])

    async def gravar(self, turma: Turma) -> None:
        await self._gravar(
            keys=[chave_turma(turma["turma_id"])],
            args=[
                json.dumps(turma, ensure_ascii=False),
                turma["versao"],
                ttl_com_jitter_ms(self._cache_ttl_s),
                "1" if turma["nome"] is not None else "0",
            ],
        )


def _decodificar(valor: bytes | None) -> Turma | None:
    if valor is None:
        return None
    try:
        return json.loads(valor)
    except ValueError:
        return None  # valor corrompido conta como miss e é recomputado


class OperacoesRedis(Protocol):
    async def ler(self, turma_ids: list[str]) -> list[Turma | None]: ...
    async def travar(self, turma_id: str, token: str) -> bool: ...
    async def soltar(self, turma_id: str, token: str) -> None: ...
    async def gravar(self, turma: Turma) -> None: ...


class CacheTurmas:
    def __init__(
        self,
        redis_turmas: OperacoesRedis,
        ler_do_banco: Callable[[str], Awaitable[Turma | None]],
        espera_pelo_lock_s: float = ESPERA_PELO_LOCK_S,
        intervalo_s: float = INTERVALO_DE_ESPERA_S,
    ) -> None:
        self._redis = redis_turmas
        self._ler_do_banco = ler_do_banco
        self._espera_pelo_lock_s = espera_pelo_lock_s
        self._intervalo_s = intervalo_s

    async def obter(self, turma_id: str) -> Turma | None:
        """Uma turma, ou None se ela não existe no read model."""
        [turma] = await self.obter_varias([turma_id])
        return turma

    async def obter_varias(self, turma_ids: list[str]) -> list[Turma | None]:
        """As turmas na ordem pedida, com uma ida ao Redis para todas (MGET)."""
        if not turma_ids:
            return []
        try:
            turmas = await self._redis.ler(turma_ids)
        except redis.RedisError:
            log.warning("Redis fora; lendo turmas do PostgreSQL", exc_info=True)
            return list(await asyncio.gather(*(self._ler_do_banco(t) for t in turma_ids)))

        faltando = [i for i, turma in enumerate(turmas) if turma is None]
        recomputadas = await asyncio.gather(*(self._recomputar(turma_ids[i]) for i in faltando))
        for i, turma in zip(faltando, recomputadas, strict=True):
            turmas[i] = turma
        return turmas

    async def _recomputar(self, turma_id: str) -> Turma | None:
        token = uuid.uuid4().hex
        try:
            dono_do_lock = await self._redis.travar(turma_id, token)
        except redis.RedisError:
            return await self._ler_do_banco(turma_id)

        if dono_do_lock:
            try:
                # Quem tinha o lock antes pode ter gravado e soltado entre o miss desta
                # requisição e o SET NX: confere o Redis de novo antes de ir ao banco.
                with suppress(redis.RedisError):
                    [turma] = await self._redis.ler([turma_id])
                    if turma is not None:
                        return turma
                turma = await self._ler_do_banco(turma_id)
                if turma is not None:
                    await self._gravar_sem_falhar(turma)
                return turma
            finally:
                with suppress(redis.RedisError):
                    await self._redis.soltar(turma_id, token)

        return await self._esperar_quem_recomputa(turma_id)

    async def _esperar_quem_recomputa(self, turma_id: str) -> Turma | None:
        prazo = asyncio.get_running_loop().time() + self._espera_pelo_lock_s
        while asyncio.get_running_loop().time() < prazo:
            await asyncio.sleep(self._intervalo_s)
            try:
                [turma] = await self._redis.ler([turma_id])
            except redis.RedisError:
                break
            if turma is not None:
                return turma
        # Quem tinha o lock não gravou a tempo (ou a turma não existe): lê do banco.
        return await self._ler_do_banco(turma_id)

    async def _gravar_sem_falhar(self, turma: Turma) -> None:
        try:
            await self._redis.gravar(turma)
        except redis.RedisError:
            log.warning("não gravou %s no cache", turma["turma_id"], exc_info=True)
