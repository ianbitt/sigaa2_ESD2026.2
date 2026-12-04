"""Rate limit, load shedding e bulkhead do Gateway (app/protecao.py), sem infraestrutura.

O Redis é o contador em memória do conftest e os serviços internos são um
httpx.MockTransport. O relógio do rate limit fica parado num segundo fixo, para a
cota não zerar no meio de um teste.
"""

import asyncio
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from unittest.mock import ANY

import httpx
import jwt
import pytest
from fastapi.routing import APIRoute
from prometheus_client import REGISTRY
from redis.exceptions import ConnectionError as RedisConnectionError

from app.main import DESTINOS, app, lifespan
from app.protecao import destino_da_rota
from app.rotas import router

SEGREDO = "segredo-de-teste-do-gateway-com-32-bytes"
SEGUNDO = 1_800_000_000.0
VARIAVEIS_DAS_PROTECOES = (
    "RATE_LIMIT_POR_SEGUNDO",
    "MAX_EM_VOO",
    "BULKHEAD_POR_DESTINO",
    "LOAD_SHEDDING",
)


class Destinos:
    """Serviços internos simulados. Os hosts em `travados` seguram a resposta até liberar()."""

    def __init__(self, travados: frozenset[str] = frozenset()) -> None:
        self.travados = travados
        self.hosts: list[str] = []
        self.presas = 0
        self._liberado = asyncio.Event()

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.hosts.append(request.url.host)
        if request.url.host in self.travados:
            self.presas += 1
            await self._liberado.wait()
        return httpx.Response(200, json={})

    async def esperar_presas(self, quantidade: int) -> None:
        async with asyncio.timeout(2):
            while self.presas < quantidade:
                await asyncio.sleep(0.01)

    def liberar(self) -> None:
        self._liberado.set()


@pytest.fixture
def subir(monkeypatch: pytest.MonkeyPatch) -> Callable:
    monkeypatch.setenv("JWT_SECRET", SEGREDO)
    for variavel, _ in DESTINOS.values():
        monkeypatch.delenv(variavel, raising=False)

    @asynccontextmanager
    async def subir(
        destinos: Destinos | None = None, **ambiente: int
    ) -> AsyncIterator[httpx.AsyncClient]:
        # Cada chamada começa dos padrões, mesmo que outra chamada no teste tenha mudado.
        for variavel in VARIAVEIS_DAS_PROTECOES:
            monkeypatch.delenv(variavel, raising=False)
        for variavel, valor in ambiente.items():
            monkeypatch.setenv(variavel, str(valor))
        app.state.transport = httpx.MockTransport(destinos or Destinos())
        try:
            async with lifespan(app):
                app.state.protecoes.relogio = lambda: SEGUNDO
                transporte = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(
                    transport=transporte, base_url="http://gateway"
                ) as cliente:
                    yield cliente
        finally:
            del app.state.transport

    return subir


def _auth(sub: str, role: str = "aluno") -> dict[str, str]:
    claims = {"sub": sub, "role": role, "iss": "identidade", "exp": int(time.time()) + 3600}
    return {"Authorization": f"Bearer {jwt.encode(claims, SEGREDO, algorithm='HS256')}"}


async def _turmas(cliente: httpx.AsyncClient, aluno: str) -> httpx.Response:
    return await cliente.get("/turmas", headers=_auth(aluno))


async def _matricular(cliente: httpx.AsyncClient, aluno: str) -> httpx.Response:
    return await cliente.post(
        "/matriculas",
        json={"turma_id": "T1"},
        headers={**_auth(aluno), "Idempotency-Key": "c1a5e0b4-0000-4000-8000-000000000001"},
    )


def _amostra(nome: str, **rotulos: str) -> float:
    return REGISTRY.get_sample_value(nome, rotulos) or 0.0


def _assert_recusa(resposta: httpx.Response, status: int, erro: str) -> None:
    assert resposta.status_code == status
    assert resposta.json() == {"erro": erro, "mensagem": ANY}
    assert resposta.headers["Retry-After"] == "1"


# Rate limit


async def test_aluno_acima_do_limite_no_mesmo_segundo_recebe_429(subir, contador_rate_limit):
    async with subir(RATE_LIMIT_POR_SEGUNDO=3) as cliente:
        respostas = [await _turmas(cliente, "aluno0042") for _ in range(4)]

    assert [r.status_code for r in respostas[:3]] == [200, 200, 200]
    _assert_recusa(respostas[3], 429, "limite_excedido")
    assert contador_rate_limit.contagens == {f"rl:aluno0042:{int(SEGUNDO)}": 4}


async def test_a_cota_e_de_cada_aluno_e_zera_no_segundo_seguinte(subir):
    async with subir(RATE_LIMIT_POR_SEGUNDO=1) as cliente:
        primeira = await _turmas(cliente, "aluno0042")
        excedente = await _turmas(cliente, "aluno0042")
        outro_aluno = await _turmas(cliente, "aluno0043")
        app.state.protecoes.relogio = lambda: SEGUNDO + 1
        segundo_seguinte = await _turmas(cliente, "aluno0042")

    assert primeira.status_code == 200
    assert excedente.status_code == 429
    assert outro_aluno.status_code == 200
    assert segundo_seguinte.status_code == 200


async def test_coordenacao_login_e_token_invalido_nao_gastam_cota(subir, contador_rate_limit):
    async with subir(RATE_LIMIT_POR_SEGUNDO=1) as cliente:
        coordenacao = [
            await cliente.get("/turmas", headers=_auth("coord", "coordenacao")) for _ in range(3)
        ]
        logins = [await cliente.post("/auth/login", json={}) for _ in range(3)]
        invalido = await cliente.get("/turmas", headers={"Authorization": "Bearer x.y.z"})

    assert [r.status_code for r in coordenacao + logins] == [200] * 6
    assert invalido.status_code == 401
    assert not contador_rate_limit.contagens


async def test_redis_fora_deixa_a_requisicao_passar(subir, contador_rate_limit):
    contador_rate_limit.falha = RedisConnectionError("Redis fora do ar")
    antes = _amostra("gateway_rate_limit_falhas_total")

    async with subir(RATE_LIMIT_POR_SEGUNDO=1) as cliente:
        respostas = [await _turmas(cliente, "aluno0042") for _ in range(3)]

    assert [r.status_code for r in respostas] == [200, 200, 200]
    assert _amostra("gateway_rate_limit_falhas_total") == antes + 3


# Load shedding


async def test_acima_de_max_em_voo_responde_503_sobrecarga(subir):
    destinos = Destinos(travados=frozenset({"consulta"}))
    async with subir(destinos, MAX_EM_VOO=2) as cliente:
        em_voo = [asyncio.create_task(_turmas(cliente, f"aluno{i}")) for i in range(2)]
        await destinos.esperar_presas(2)
        recusada = await _turmas(cliente, "aluno2")
        destinos.liberar()
        atendidas = await asyncio.gather(*em_voo)
        depois = await _turmas(cliente, "aluno3")

    _assert_recusa(recusada, 503, "sobrecarga")
    assert [r.status_code for r in atendidas] == [200, 200]
    assert depois.status_code == 200
    assert app.state.protecoes.em_voo == 0


async def test_load_shedding_desligado_nao_recusa(subir):
    destinos = Destinos(travados=frozenset({"consulta"}))
    async with subir(destinos, MAX_EM_VOO=1, LOAD_SHEDDING=0) as cliente:
        tarefas = [asyncio.create_task(_turmas(cliente, f"aluno{i}")) for i in range(3)]
        await destinos.esperar_presas(3)
        destinos.liberar()
        respostas = await asyncio.gather(*tarefas)

    assert [r.status_code for r in respostas] == [200, 200, 200]


# Bulkhead


async def test_inscricao_lenta_nao_bloqueia_as_rotas_da_consulta(subir):
    destinos = Destinos(travados=frozenset({"inscricao"}))
    async with subir(destinos, BULKHEAD_POR_DESTINO=2) as cliente:
        presas = [asyncio.create_task(_matricular(cliente, f"aluno{i}")) for i in range(2)]
        await destinos.esperar_presas(2)
        recusada = await _matricular(cliente, "aluno2")
        consultas = [await _turmas(cliente, f"aluno{i}") for i in range(3, 6)]
        destinos.liberar()
        atendidas = await asyncio.gather(*presas)

    _assert_recusa(recusada, 503, "sobrecarga")
    assert "inscricao" in recusada.json()["mensagem"]
    assert [r.status_code for r in consultas] == [200, 200, 200]
    assert [r.status_code for r in atendidas] == [200, 200]


def _rotas_publicas() -> list[tuple[str, str]]:
    return [
        (metodo, rota.path)
        for rota in router.routes
        if isinstance(rota, APIRoute)
        for metodo in rota.methods
    ]


@pytest.mark.parametrize("metodo, caminho", _rotas_publicas())
async def test_bulkhead_usa_o_destino_para_onde_a_rota_encaminha(subir, metodo, caminho):
    # destino_da_rota repete o mapeamento de app/rotas.py; este teste pega a divergência.
    concreto = caminho.replace("{turma_id}", "T1").replace("{pedido_id}", "p1")
    role = "coordenacao" if (metodo, caminho) == ("POST", "/turmas") else "aluno"
    headers = {**_auth("coord" if role == "coordenacao" else "aluno0042", role)}
    headers["Idempotency-Key"] = "c1a5e0b4-0000-4000-8000-000000000001"
    destinos = Destinos()

    async with subir(destinos) as cliente:
        resposta = await cliente.request(metodo, concreto, json={}, headers=headers)

    assert resposta.status_code == 200
    assert destinos.hosts == [destino_da_rota(metodo, concreto)]


@pytest.mark.parametrize(
    "metodo, caminho",
    [("GET", "/docs"), ("DELETE", "/turmas/T1"), ("GET", "/turmas/T1/extra"), ("GET", "/")],
)
def test_caminho_que_nao_e_rota_publica_nao_tem_destino(metodo, caminho):
    assert destino_da_rota(metodo, caminho) is None


# Rotas livres e métricas


async def test_health_e_metrics_nunca_sao_limitados(subir):
    async with subir(MAX_EM_VOO=0, RATE_LIMIT_POR_SEGUNDO=0) as cliente:
        turmas = await _turmas(cliente, "aluno0042")
        livres = [
            await cliente.get(caminho, headers=_auth("aluno0042"))
            for caminho in ("/health", "/metrics")
            for _ in range(3)
        ]

    _assert_recusa(turmas, 503, "sobrecarga")
    assert [r.status_code for r in livres] == [200] * 6


async def test_rejeicoes_aparecem_no_metrics_por_motivo(subir):
    motivos = {
        "rate_limit": ({"RATE_LIMIT_POR_SEGUNDO": 0}, ""),
        "load_shedding": ({"MAX_EM_VOO": 0}, ""),
        "bulkhead": ({"BULKHEAD_POR_DESTINO": 0}, "consulta"),
    }
    for motivo, (ambiente, destino) in motivos.items():
        antes = _amostra("gateway_rejeicoes_total", motivo=motivo, destino=destino)
        async with subir(**ambiente) as cliente:
            recusada = await _turmas(cliente, "aluno0042")
            metricas = (await cliente.get("/metrics")).text

        assert recusada.status_code in (429, 503)
        assert _amostra("gateway_rejeicoes_total", motivo=motivo, destino=destino) == antes + 1
        # O middleware fica por dentro do Instrumentator: a recusa entra em
        # http_requests_total com o código exato, que é o que o painel do Grafana filtra.
        assert (
            f'http_requests_total{{handler="/turmas",method="GET",status="{recusada.status_code}"}}'
            in metricas
        )
