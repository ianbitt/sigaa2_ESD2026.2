"""Fixtures comuns aos testes do Gateway."""

import collections
from collections.abc import Iterator

import pytest

from app.main import app


class ContadorEmMemoria:
    """Faz o papel do Redis no rate limit, para os testes de unidade não usarem infraestrutura."""

    def __init__(self) -> None:
        self.contagens: collections.Counter[str] = collections.Counter()
        self.falha: Exception | None = None

    async def incrementar(self, chave: str) -> int:
        if self.falha is not None:
            raise self.falha
        self.contagens[chave] += 1
        return self.contagens[chave]


@pytest.fixture(autouse=True)
def contador_rate_limit(request: pytest.FixtureRequest) -> Iterator[ContadorEmMemoria | None]:
    """Todo teste de unidade que sobe o lifespan usa o contador em memória.

    Os de integração (marcados com `integracao`) ficam com o Redis de verdade.
    """
    if request.node.get_closest_marker("integracao"):
        yield None
        return
    contador = ContadorEmMemoria()
    app.state.contador_rate_limit = contador
    yield contador
    del app.state.contador_rate_limit
