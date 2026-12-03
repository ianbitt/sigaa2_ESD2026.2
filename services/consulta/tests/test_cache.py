import asyncio

import redis.asyncio as redis

from app.cache import CacheTurmas, _decodificar


def _turma(turma_id: str = "T1", vagas: int = 40, versao: int = 1) -> dict:
    return {
        "turma_id": turma_id,
        "nome": "SD",
        "capacidade": 40,
        "vagas_restantes": vagas,
        "versao": versao,
    }


class RedisFalso:
    """Imita RedisTurmas em memória; `fora = True` faz toda operação falhar."""

    def __init__(self) -> None:
        self.dados: dict[str, dict] = {}
        self.locks: dict[str, str] = {}
        self.fora = False
        self.falhar_ao_gravar = False

    def _checar(self) -> None:
        if self.fora:
            raise redis.ConnectionError("Redis fora")

    async def ler(self, turma_ids):
        self._checar()
        return [self.dados.get(t) for t in turma_ids]

    async def travar(self, turma_id, token):
        self._checar()
        if turma_id in self.locks:
            return False
        self.locks[turma_id] = token
        return True

    async def soltar(self, turma_id, token):
        self._checar()
        if self.locks.get(turma_id) == token:
            del self.locks[turma_id]

    async def gravar(self, turma):
        self._checar()
        if self.falhar_ao_gravar:
            raise redis.ConnectionError("Redis caiu no meio")
        self.dados[turma["turma_id"]] = dict(turma)


class BancoFalso:
    """Imita a leitura de turmas_leitura e conta quantas vezes foi chamado."""

    def __init__(self, *turmas: dict, demora_s: float = 0.0) -> None:
        self.turmas = {t["turma_id"]: t for t in turmas}
        self.demora_s = demora_s
        self.leituras = 0

    async def __call__(self, turma_id):
        self.leituras += 1
        await asyncio.sleep(self.demora_s)
        turma = self.turmas.get(turma_id)
        return dict(turma) if turma else None


def _cache(redis_falso, banco, **kwargs) -> CacheTurmas:
    return CacheTurmas(redis_falso, banco, intervalo_s=0.001, **kwargs)


async def test_hit_nao_vai_ao_banco():
    redis_falso, banco = RedisFalso(), BancoFalso(_turma())
    redis_falso.dados["T1"] = _turma(vagas=10, versao=5)

    turma = await _cache(redis_falso, banco).obter("T1")

    assert turma["vagas_restantes"] == 10
    assert banco.leituras == 0


async def test_miss_le_do_banco_grava_no_redis_e_solta_o_lock():
    redis_falso, banco = RedisFalso(), BancoFalso(_turma())
    cache = _cache(redis_falso, banco)

    primeira = await cache.obter("T1")
    segunda = await cache.obter("T1")

    assert primeira == segunda == _turma()
    assert banco.leituras == 1
    assert redis_falso.dados["T1"] == _turma()
    assert redis_falso.locks == {}


async def test_100_leituras_simultaneas_com_cache_vazio_vao_uma_vez_ao_banco():
    redis_falso, banco = RedisFalso(), BancoFalso(_turma(), demora_s=0.02)
    cache = _cache(redis_falso, banco)

    turmas = await asyncio.gather(*(cache.obter("T1") for _ in range(100)))

    assert banco.leituras == 1
    assert all(turma == _turma() for turma in turmas)


async def test_turma_inexistente_responde_none_e_nao_grava_no_cache():
    redis_falso, banco = RedisFalso(), BancoFalso()

    assert await _cache(redis_falso, banco).obter("T9") is None
    assert redis_falso.dados == {}
    assert redis_falso.locks == {}


async def test_redis_fora_le_direto_do_banco():
    redis_falso, banco = RedisFalso(), BancoFalso(_turma())
    redis_falso.fora = True

    assert await _cache(redis_falso, banco).obter("T1") == _turma()
    assert banco.leituras == 1


async def test_redis_fora_na_lista_le_cada_turma_do_banco():
    redis_falso, banco = RedisFalso(), BancoFalso(_turma("T1"), _turma("T2"))
    redis_falso.fora = True

    turmas = await _cache(redis_falso, banco).obter_varias(["T1", "T2", "T9"])

    assert turmas == [_turma("T1"), _turma("T2"), None]


async def test_falha_ao_gravar_no_redis_ainda_responde():
    redis_falso, banco = RedisFalso(), BancoFalso(_turma())
    redis_falso.falhar_ao_gravar = True

    assert await _cache(redis_falso, banco).obter("T1") == _turma()


async def test_quem_espera_le_do_banco_se_o_dono_do_lock_demora_demais():
    redis_falso, banco = RedisFalso(), BancoFalso(_turma(), demora_s=0.05)
    cache = _cache(redis_falso, banco, espera_pelo_lock_s=0.01)

    turmas = await asyncio.gather(*(cache.obter("T1") for _ in range(3)))

    assert all(turma == _turma() for turma in turmas)
    assert banco.leituras == 3  # o dono e as duas que desistiram de esperar


async def test_lista_mistura_hits_e_misses_na_ordem_pedida():
    redis_falso = RedisFalso()
    banco = BancoFalso(_turma("T1"), _turma("T2"), _turma("T3"))
    redis_falso.dados["T2"] = _turma("T2", vagas=7, versao=9)

    turmas = await _cache(redis_falso, banco).obter_varias(["T3", "T2", "T1"])

    assert [t["turma_id"] for t in turmas] == ["T3", "T2", "T1"]
    assert turmas[1]["vagas_restantes"] == 7
    assert banco.leituras == 2


def test_valor_corrompido_no_redis_conta_como_miss():
    assert _decodificar(b"{nao e json") is None
    assert _decodificar(None) is None
    assert _decodificar(b'{"turma_id": "T1"}') == {"turma_id": "T1"}


async def test_quem_pega_o_lock_depois_de_outro_gravar_nao_vai_ao_banco():
    """O miss aconteceu, mas outra requisição gravou e soltou o lock antes do SET NX."""

    class RedisQueRecebeOValorAntesDoLock(RedisFalso):
        async def travar(self, turma_id, token):
            self.dados[turma_id] = _turma(vagas=5, versao=3)  # o outro dono acabou de gravar
            return await super().travar(turma_id, token)

    redis_falso, banco = RedisQueRecebeOValorAntesDoLock(), BancoFalso(_turma())

    turma = await _cache(redis_falso, banco).obter("T1")

    assert turma["vagas_restantes"] == 5
    assert banco.leituras == 0
    assert redis_falso.locks == {}
