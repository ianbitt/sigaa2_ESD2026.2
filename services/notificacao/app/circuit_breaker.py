"""Circuit breaker serial: o consumidor mantém uma única tentativa em voo."""

import asyncio
import time

from prometheus_client import Gauge

ESTADO = Gauge("notificacao_circuit_breaker_estado", "0 fechado, 1 aberto, 2 meio-aberto")


class CircuitBreaker:
    def __init__(self, limite=3, recuperacao_s=5.0, relogio=time.monotonic, metrica=ESTADO):
        self.limite = limite
        self.recuperacao_s = recuperacao_s
        self.relogio = relogio
        self.metrica = metrica
        self.falhas = 0
        self.aberto_em = 0.0
        self.mudar("fechado")

    def mudar(self, estado):
        self.estado = estado
        self.metrica.set({"fechado": 0, "aberto": 1, "meio-aberto": 2}[estado])

    async def aguardar(self):
        if self.estado == "aberto":
            await asyncio.sleep(max(0, self.recuperacao_s - (self.relogio() - self.aberto_em)))
            self.mudar("meio-aberto")

    def sucesso(self):
        self.falhas = 0
        self.mudar("fechado")

    def falha(self):
        self.falhas += 1
        if self.estado == "meio-aberto" or self.falhas >= self.limite:
            self.aberto_em = self.relogio()
            self.mudar("aberto")
