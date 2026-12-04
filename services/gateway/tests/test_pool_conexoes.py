"""O pool de conexões de um destino se recupera depois de um pico com timeouts.

Usa o transporte HTTP real do httpx (não o MockTransport), porque o defeito
coberto aqui está no pool de conexões do httpcore: depois de um pico em que a
Identidade parou de responder, o pool ficava com 100 conexões no estado
CONNECTING, sem requisição nenhuma, e todo login pelo Gateway virava 502 em
2 s até reiniciar o processo.

A "Identidade" é um servidor HTTP mínimo num socket local, que pode ser
congelado: aceita a conexão e lê o pedido, mas só responde quando descongela,
como um container em `docker compose pause`.
"""

import asyncio
import collections
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

import httpx
import pytest

import app.main as main
from app.main import app, lifespan

CORPO = b'{"access_token": "x", "token_type": "bearer", "expires_in": 3600}'
RESPOSTA = b"HTTP/1.1 200 OK\r\ncontent-type: application/json\r\ncontent-length: %d\r\n\r\n%s" % (
    len(CORPO),
    CORPO,
)


class IdentidadeFalsa:
    def __init__(self) -> None:
        self.descongelada = asyncio.Event()
        self.descongelada.set()
        self._conexoes: set[asyncio.StreamWriter] = set()

    async def __aenter__(self) -> str:
        self._servidor = await asyncio.start_server(self._atender, "127.0.0.1", 0)
        porta = self._servidor.sockets[0].getsockname()[1]
        return f"http://127.0.0.1:{porta}"

    async def __aexit__(self, *_) -> None:
        self.descongelada.set()
        self._servidor.close()
        for writer in list(self._conexoes):
            writer.close()
        await self._servidor.wait_closed()

    async def _atender(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._conexoes.add(writer)
        try:
            while True:
                cabecalho = await reader.readuntil(b"\r\n\r\n")
                tamanho = re.search(rb"content-length: *(\d+)", cabecalho, re.IGNORECASE)
                await reader.readexactly(int(tamanho.group(1)) if tamanho else 0)
                await self.descongelada.wait()
                writer.write(RESPOSTA)
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            self._conexoes.discard(writer)
            writer.close()


@pytest.fixture
async def gateway(
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[tuple[httpx.AsyncClient, IdentidadeFalsa]]:
    # Timeouts curtos para o teste caber em poucos segundos; o mecanismo é o mesmo dos 2 s.
    monkeypatch.setattr(main, "TIMEOUT", httpx.Timeout(0.3, connect=0.2))
    monkeypatch.setenv("JWT_SECRET", "segredo-de-teste-do-gateway-com-32-bytes")
    # Sem o load shedding e com o bulkhead acima do pool: as proteções de app/protecao.py
    # recusariam o pico antes de ele chegar ao pool do httpx, que é o que este teste cobre.
    monkeypatch.setenv("LOAD_SHEDDING", "0")
    monkeypatch.setenv("BULKHEAD_POR_DESTINO", "1000")
    identidade = IdentidadeFalsa()
    async with identidade as url:
        monkeypatch.setenv("IDENTIDADE_URL", url)
        async with lifespan(app):
            transporte = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transporte, base_url="http://gateway", timeout=30
            ) as cliente:
                yield cliente, identidade


async def _login(cliente: httpx.AsyncClient) -> int:
    resposta = await cliente.post("/auth/login", json={"usuario": "aluno0001", "senha": "123456"})
    return resposta.status_code


def _conexoes_presas() -> int:
    """Conexões do pool da Identidade que nunca conectaram e que ninguém está usando."""
    pool = app.state.clientes["identidade"]._transport._pool
    if pool._requests:
        return 0
    return collections.Counter(c.info() for c in pool.connections)["CONNECTING"]


async def test_pool_se_recupera_depois_de_pico_com_a_identidade_congelada(gateway):
    cliente, identidade = gateway
    assert await _login(cliente) == 200

    # Pico: 300 logins simultâneos (o pool tem 100 conexões) com a Identidade
    # congelada, em ondas, para os timeouts caírem enquanto há fila.
    identidade.descongelada.clear()
    for _ in range(3):
        status = await asyncio.gather(*(_login(cliente) for _ in range(300)))
        assert set(status) == {502}
    identidade.descongelada.set()

    await asyncio.sleep(0.1)
    assert _conexoes_presas() == 0
    assert [await _login(cliente) for _ in range(3)] == [200, 200, 200]


# Os testes abaixo usam o httpx.MockTransport: verificam o semáforo por destino,
# sem rede, com um pool de poucas vagas.

Handler = Callable[[httpx.Request], Awaitable[httpx.Response]]


@pytest.fixture
def gateway_simulado(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("JWT_SECRET", "segredo-de-teste-do-gateway-com-32-bytes")

    @asynccontextmanager
    async def subir(handler: Handler, vagas: int, timeout: httpx.Timeout = main.TIMEOUT):
        monkeypatch.setattr(main, "LIMITES", httpx.Limits(max_connections=vagas))
        monkeypatch.setattr(main, "TIMEOUT", timeout)
        app.state.transport = httpx.MockTransport(handler)
        try:
            async with lifespan(app):
                transporte = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(
                    transport=transporte, base_url="http://gateway", timeout=30
                ) as cliente:
                    yield cliente
        finally:
            del app.state.transport

    return subir


async def test_no_maximo_o_tamanho_do_pool_chega_ao_destino_ao_mesmo_tempo(gateway_simulado):
    em_voo = pico = 0

    async def identidade(_: httpx.Request) -> httpx.Response:
        nonlocal em_voo, pico
        em_voo += 1
        pico = max(pico, em_voo)
        await asyncio.sleep(0.05)
        em_voo -= 1
        return httpx.Response(200, json={})

    async with gateway_simulado(identidade, vagas=3) as cliente:
        status = await asyncio.gather(*(_login(cliente) for _ in range(12)))

    assert status == [200] * 12
    assert pico == 3


async def test_espera_por_vaga_alem_do_timeout_de_pool_vira_502(gateway_simulado):
    async def identidade_lenta(_: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0.5)
        return httpx.Response(200, json={})

    timeout = httpx.Timeout(2.0, pool=0.1)
    async with gateway_simulado(identidade_lenta, vagas=1, timeout=timeout) as cliente:
        primeira, segunda = await asyncio.gather(
            cliente.post("/auth/login", json={}), cliente.post("/auth/login", json={})
        )

    assert sorted([primeira.status_code, segunda.status_code]) == [200, 502]
    recusada = segunda if segunda.status_code == 502 else primeira
    assert recusada.json()["erro"] == "servico_indisponivel"


@pytest.mark.parametrize("falha", [httpx.ConnectError, httpx.ReadTimeout])
async def test_vaga_volta_ao_semaforo_quando_o_destino_falha(gateway_simulado, falha):
    chamadas = 0

    async def identidade(request: httpx.Request) -> httpx.Response:
        nonlocal chamadas
        chamadas += 1
        if chamadas == 1:
            raise falha("falha simulada", request=request)
        return httpx.Response(200, json={})

    # Com uma vaga só, se a falha não devolvesse a vaga o segundo login esperaria
    # o timeout de pool e viraria 502.
    timeout = httpx.Timeout(2.0, pool=0.1)
    async with gateway_simulado(identidade, vagas=1, timeout=timeout) as cliente:
        assert await _login(cliente) == 502
        assert await _login(cliente) == 200
