"""Carga e falhas reais no Compose local; execução explícita com --executar."""

import argparse
import asyncio
import json
import os
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from uuid import UUID, uuid4, uuid5

import asyncpg
import httpx
import jsonschema
import redis.asyncio as redis

RAIZ = Path(__file__).resolve().parents[2]


async def compose(*args):
    processo = await asyncio.create_subprocess_exec(
        "docker",
        "compose",
        *args,
        cwd=RAIZ,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    saida, _ = await processo.communicate()
    if processo.returncode:
        raise RuntimeError(f"compose {' '.join(args)}: {saida.decode()}")
    return saida.decode().strip()


async def esperar(consulta, aceitar, timeout=60):
    async with asyncio.timeout(timeout):
        while True:
            valor = await consulta()
            if aceitar(valor):
                return valor
            await asyncio.sleep(0.2)


class Ensaio:
    def __init__(self, quantidade):
        self.quantidade = quantidade
        self.execucao = uuid4().hex[:12]
        self.turmas = []
        self.chaves = []
        self.resultados = []
        self.http = httpx.AsyncClient(timeout=4)
        self.gateway = os.getenv("GATEWAY_URL", "http://localhost:8000")
        self.provedor = os.getenv("PROVEDOR_EMAIL_URL", "http://localhost:8008")
        self.cache = redis.from_url(os.getenv("REDIS_URL", "redis://localhost:6379/0"))

    async def iniciar(self):
        # Nenhum volume/fila é apagado. O ensaio afeta disponibilidade: só ambiente dedicado.
        for servico in ["inscricao", "vagas-worker", "rabbitmq", "notificacao"]:
            ids = (await compose("ps", "-q", servico)).splitlines()
            if len(ids) != 1:
                raise RuntimeError(f"Esperada exatamente uma instância ativa de {servico}")
        self.vagas = await asyncpg.connect(
            os.getenv("VAGAS_DATABASE_URL", "postgresql://vagas_user:vagas@localhost:5432/vagas")
        )
        self.consulta = await asyncpg.connect(
            os.getenv(
                "CONSULTA_DATABASE_URL",
                "postgresql://consulta_user:consulta@localhost:5432/consulta",
            )
        )
        self.coord = await self.login("coord")
        r = await self.http.get(self.provedor + "/health")
        r.raise_for_status()

    async def login(self, aluno):
        r = await self.http.post(
            self.gateway + "/auth/login", json={"usuario": aluno, "senha": "123456"}
        )
        r.raise_for_status()
        return {"Authorization": "Bearer " + r.json()["access_token"]}

    async def abrir(self, nome, capacidade=None):
        turma = f"RES-{self.execucao}-{nome}"
        r = await self.http.post(
            self.gateway + "/turmas",
            headers=self.coord,
            json={
                "turma_id": turma,
                "nome": "Ensaio de resiliência",
                "capacidade": capacidade or self.quantidade,
            },
        )
        assert r.status_code == 201, r.text
        self.turmas.append(turma)
        return turma

    async def preparar(self, nome):
        turma = await self.abrir(nome)
        alunos = []
        for i in range(self.quantidade):
            aluno = f"aluno{int(self.execucao, 16)}{len(self.turmas)}{i}1"
            chave = str(uuid4())
            alunos.append({"aluno": aluno, "chave": chave, "auth": await self.login(aluno)})
            self.chaves.append(f"idem:{aluno}:{chave}")
        return turma, alunos

    async def matricular(self, turma, aluno):
        # Mesma chave em toda retentativa: timeout pode ter ocorrido depois do aceite.
        respostas = []
        inicio = time.monotonic()
        while time.monotonic() - inicio < 60:
            try:
                r = await self.http.post(
                    self.gateway + "/matriculas",
                    headers={
                        **aluno["auth"],
                        "Idempotency-Key": aluno["chave"],
                    },
                    json={"turma_id": turma},
                )
                respostas.append(r.status_code)
                if r.status_code == 202:
                    return {**aluno, "pedido_id": r.json()["pedido_id"], "respostas": respostas}
                assert r.status_code in [429, 502, 503, 504], (r.status_code, r.text)
            except httpx.TransportError:
                respostas.append("transporte")
            await asyncio.sleep(0.5)
        raise AssertionError(f"Pedido sem aceite após 60 s: {aluno['aluno']} / {respostas}")

    async def carga(self, turma, alunos, marco=None, liberar=None):
        semaforo = asyncio.Semaphore(10)
        iniciados = 0

        async def enviar(aluno):
            nonlocal iniciados
            async with semaforo:
                iniciados += 1
                if marco and iniciados == max(2, self.quantidade // 3):
                    marco.set()
                if liberar and marco.is_set():
                    await liberar.wait()
                resultado = await self.matricular(turma, aluno)
                await asyncio.sleep(0.1)
                return resultado

        async with asyncio.TaskGroup() as grupo:
            tarefas = [grupo.create_task(enviar(a)) for a in alunos]
        return [tarefa.result() for tarefa in tarefas]

    async def verificar(self, turma, pedidos):
        ids = {UUID(p["pedido_id"]) for p in pedidos}
        assert len(ids) == self.quantidade, "Pedido duplicado entre alunos distintos"
        linhas = await esperar(
            lambda: self.vagas.fetch(
                "SELECT pedido_id, aluno_id FROM matriculas WHERE turma_id=$1", turma
            ),
            lambda rows: len(rows) == self.quantidade,
        )
        assert {r["pedido_id"] for r in linhas} == ids, "Matrícula aceita perdida ou inesperada"
        assert len({r["aluno_id"] for r in linhas}) == self.quantidade
        assert await self.vagas.fetchval("SELECT vagas FROM turmas WHERE id=$1", turma) == 0
        await esperar(
            lambda: self.consulta.fetchval(
                "SELECT count(*) FROM pedidos_leitura WHERE turma_id=$1 AND status='confirmada'",
                turma,
            ),
            lambda n: n == self.quantidade,
        )
        eventos = await self.vagas.fetch(
            "SELECT tipo, payload FROM outbox WHERE payload->'dados'->>'turma_id'=$1", turma
        )
        for evento in eventos:
            schema = json.loads(
                (RAIZ / "contracts/mensagens" / (evento["tipo"] + ".schema.json")).read_text()
            )
            jsonschema.validate(json.loads(evento["payload"]), schema)
        await esperar(
            lambda: self.vagas.fetchval(
                "SELECT count(*) FROM outbox WHERE payload->'dados'->>'turma_id'=$1 "
                "AND publicado_em IS NULL",
                turma,
            ),
            lambda n: n == 0,
        )
        return {
            "matriculas": len(linhas),
            "perdidas": 0,
            "duplicadas": 0,
            "schemas_validados": len(eventos),
            "respostas_http": dict(Counter(str(r) for p in pedidos for r in p["respostas"])),
        }

    async def emails(self, pedidos):
        async def ler(pedido):
            r = await self.http.get(
                self.provedor + "/emails", params={"para": pedido["aluno"] + "@aluno.ufpb.br"}
            )
            r.raise_for_status()
            return r.json()

        async def todos():
            return await asyncio.gather(*(ler(p) for p in pedidos))

        listas = await esperar(todos, lambda valores: all(len(v) == 1 for v in valores), 90)
        for pedido, emails in zip(pedidos, listas, strict=True):
            assert emails[0]["chave_idempotencia"] == str(
                uuid5(UUID(pedido["pedido_id"]), "matricula_confirmada")
            )
        return len(listas)

    async def modo(self, modo):
        r = await self.http.post(
            self.provedor + "/admin/modo", json={"modo": modo, "taxa_falha": 0, "latencia_ms": 0}
        )
        r.raise_for_status()

    async def criterio4(self):
        turma, alunos = await self.preparar("c4")
        marco = asyncio.Event()
        liberar = asyncio.Event()
        tarefa = asyncio.create_task(self.carga(turma, alunos, marco, liberar))
        inicio = None
        try:
            await asyncio.wait_for(marco.wait(), 20)
            inicio = time.monotonic()
            await compose("kill", "-s", "SIGKILL", "inscricao", "vagas-worker")
            liberar.set()
            antes = await self.vagas.fetchval(
                "SELECT count(*) FROM matriculas WHERE turma_id=$1", turma
            )
            await asyncio.sleep(2)
            await compose("start", "inscricao", "vagas-worker")
            await esperar(
                lambda: self.vagas.fetchval(
                    "SELECT count(*) FROM matriculas WHERE turma_id=$1", turma
                ),
                lambda n: n > antes,
                30,
            )
            recuperacao = time.monotonic() - inicio
            pedidos = await tarefa
            dados = await self.verificar(turma, pedidos)
            dados.update(recuperacao_s=round(recuperacao, 3), emails=await self.emails(pedidos))
            assert recuperacao < 30, dados
            return dados
        finally:
            await compose("start", "inscricao", "vagas-worker")
            if not tarefa.done():
                tarefa.cancel()
            await asyncio.gather(tarefa, return_exceptions=True)

    async def broker(self):
        turma, alunos = await self.preparar("broker")
        marco = asyncio.Event()
        liberar = asyncio.Event()
        tarefa = asyncio.create_task(self.carga(turma, alunos, marco, liberar))
        try:
            await asyncio.wait_for(marco.wait(), 20)
            await compose("stop", "-t", "2", "rabbitmq")
            liberar.set()
            # A API de Vagas grava no Outbox mesmo com o broker parado.
            sentinela = await self.abrir("sentinela", 1)
            pendentes = await self.vagas.fetchval(
                "SELECT count(*) FROM outbox WHERE payload->'dados'->>'turma_id'=$1 "
                "AND publicado_em IS NULL",
                sentinela,
            )
            assert pendentes == 1, "Não foi demonstrado backlog durante a falha"
            await asyncio.sleep(3)
            inicio = time.monotonic()
            await compose("start", "rabbitmq")
            await esperar(
                lambda: self.consulta.fetchval(
                    "SELECT count(*) FROM turmas_leitura WHERE turma_id=$1", sentinela
                ),
                lambda n: n == 1,
                60,
            )
            recuperacao = time.monotonic() - inicio
            pedidos = await tarefa
            dados = await self.verificar(turma, pedidos)
            dados.update(
                recuperacao_broker_s=round(recuperacao, 3),
                outbox_durante_queda=pendentes,
                emails=await self.emails(pedidos),
            )
            return dados
        finally:
            await compose("start", "rabbitmq")
            if not tarefa.done():
                tarefa.cancel()
            await asyncio.gather(tarefa, return_exceptions=True)

    async def criterio5(self):
        turma, alunos = await self.preparar("c5")
        try:
            await self.modo("fora")
            pedidos = await self.carga(turma, alunos)
            sucesso_inicial = sum(p["respostas"][0] == 202 for p in pedidos) / self.quantidade
            dados = await self.verificar(turma, pedidos)
            # Todos os pedidos já estão confirmados enquanto o provedor segue fora.
            for p in pedidos:
                r = await self.http.get(
                    self.provedor + "/emails", params={"para": p["aluno"] + "@aluno.ufpb.br"}
                )
                r.raise_for_status()
                assert r.json() == [], "Provedor deveria estar fora"
            await asyncio.sleep(8)
            # Reiniciar a Notificação demonstra que pendências não existem só em memória.
            await compose("stop", "-t", "2", "notificacao")
            await compose("start", "notificacao")
            inicio = time.monotonic()
            await self.modo("normal")
            enviados = await self.emails(pedidos)
            dados.update(
                sucesso_primeira_tentativa=sucesso_inicial,
                emails=enviados,
                recuperacao_emails_s=round(time.monotonic() - inicio, 3),
            )
            assert sucesso_inicial >= 0.95, dados
            return dados
        finally:
            await compose("start", "notificacao")
            await self.modo("normal")

    async def fechar(self, limpar):
        if limpar and hasattr(self, "consulta"):
            async with self.vagas.transaction():
                await self.vagas.execute(
                    "DELETE FROM outbox WHERE payload->'dados'->>'turma_id'=ANY($1::text[])",
                    self.turmas,
                )
                await self.vagas.execute(
                    "DELETE FROM matriculas WHERE turma_id=ANY($1::text[])", self.turmas
                )
                await self.vagas.execute("DELETE FROM turmas WHERE id=ANY($1::text[])", self.turmas)
            async with self.consulta.transaction():
                await self.consulta.execute(
                    "DELETE FROM pedidos_leitura WHERE turma_id=ANY($1::text[])", self.turmas
                )
                await self.consulta.execute(
                    "DELETE FROM turmas_leitura WHERE turma_id=ANY($1::text[])", self.turmas
                )
            if self.chaves:
                await self.cache.delete(*self.chaves, *("turma:" + t for t in self.turmas))
        for nome in ["vagas", "consulta"]:
            if hasattr(self, nome):
                await getattr(self, nome).close()
        await self.cache.aclose()
        await self.http.aclose()


async def executar(args):
    ensaio = Ensaio(args.pedidos)
    saida = {
        "execucao": ensaio.execucao,
        "data": datetime.now().astimezone().isoformat(),
        "pedidos_por_cenario": args.pedidos,
        "cenarios": [],
        "status": "em andamento",
    }
    try:
        await ensaio.iniciar()
        nomes = ["criterio4", "broker", "criterio5"] if args.cenario == "todos" else [args.cenario]
        for nome in nomes:
            print(f"Iniciando {nome}", flush=True)
            dados = await getattr(ensaio, nome)()
            saida["cenarios"].append({"cenario": nome, "status": "aprovado", **dados})
            print(json.dumps(saida["cenarios"][-1], ensure_ascii=False), flush=True)
        saida["status"] = "aprovado"
    except BaseException as erro:
        saida.update(status="falhou", erro=repr(erro))
        raise
    finally:
        saida["turmas"] = ensaio.turmas
        args.saida.parent.mkdir(parents=True, exist_ok=True)
        args.saida.write_text(json.dumps(saida, ensure_ascii=False, indent=2) + "\n")
        await ensaio.fechar(limpar=saida["status"] == "aprovado")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--executar",
        action="store_true",
        help="Confirma execução de falhas no Compose local dedicado",
    )
    parser.add_argument(
        "--cenario", choices=["todos", "criterio4", "broker", "criterio5"], default="todos"
    )
    parser.add_argument("--pedidos", type=int, default=100)
    parser.add_argument("--saida", type=Path, default=Path("/tmp/sigaa-resiliencia.json"))
    args = parser.parse_args()
    if not args.executar or args.pedidos < 10:
        parser.error("Informe --executar em ambiente dedicado e --pedidos >= 10")
    asyncio.run(executar(args))
