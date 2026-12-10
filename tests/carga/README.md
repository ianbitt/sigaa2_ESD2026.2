# Testes de carga

Scripts [k6](https://grafana.com/docs/k6/) dos critérios de sucesso 1, 2 e 3. A carga sempre entra pelo Gateway, contra o ambiente inteiro do Compose, como um aluno de verdade.

| Script | Critério | O que verifica | Resultados |
| --- | --- | --- | --- |
| `criterio1_overbooking.js` e `verificar_criterio1.sql` | 1 | 5.000 alunos em 1 minuto por 200 vagas: zero matrículas além da capacidade e zero duplicatas (o veredito é do SQL) | [`docs/resultados/criterio-1.md`](../../docs/resultados/criterio-1.md) |
| `criterio2_consulta.js` | 2 | p99 da consulta de vagas abaixo de 200 ms sob a carga do critério 1 | [`docs/resultados/criterio-2.md`](../../docs/resultados/criterio-2.md) |
| `criterio3_load_shedding.js` | 3 | sob sobrecarga, taxa de sucesso das matrículas aceitas ≥ 95%, com e sem load shedding | [`docs/resultados/criterio-3.md`](../../docs/resultados/criterio-3.md) |

Os scripts dos critérios 2 e 3 assinam os tokens JWT com `JWT_SECRET` (HS256, os mesmos claims da Identidade) em vez de chamar o login, para a carga não passar pela Identidade. O critério 1 faz o login de cada aluno, como no fluxo real.

## Preparação

Na raiz do repositório. O arquivo `compose.carga.yml` entra por cima do `docker-compose.yml` e faz duas coisas:

- **Gateway:** repassa `LOAD_SHEDDING`, `MAX_EM_VOO` e `BULKHEAD_POR_DESTINO` a partir do shell, com os padrões do contrato. É o que permite mudar as proteções entre as rodadas do critério 3.
- **Jaeger:** repassa `MEMORY_MAX_TRACES` a partir do shell, com o mesmo padrão do `docker-compose.yml` (50.000 traces em memória). Sem limite, numa VM de 8 GiB, o Jaeger foi morto por falta de memória no meio da carga.

```bash
compose() { docker compose -f docker-compose.yml -f tests/carga/compose.carga.yml "$@"; }

# Ambiente inteiro com 4 workers de Vagas, como no critério 1
compose up -d --build --wait --scale vagas-worker=4

# k6 na rede do Compose, falando com http://gateway:8000
REDE=$(docker inspect -f '{{range $k, $v := .NetworkSettings.Networks}}{{$k}}{{end}}' "$(compose ps -q gateway)")
k6() { docker run --rm -i --network "$REDE" -v "$PWD/tests/carga:/scripts:ro" grafana/k6:2.4.0 run "$@"; }

# Espera a fila de pedidos esvaziar (entre uma execução e outra)
esperar_fila() {
  until docker compose exec -T rabbitmq rabbitmqctl -q list_queues name messages \
    | awk '$1 == "matriculas.pedidos" { exit $2 != 0 }'; do sleep 2; done
}
```

Com o k6 instalado no host, troque a função `k6` por `k6 run -e GATEWAY_URL=http://localhost:8000 tests/carga/<script>`.

## Critério 2: p99 da consulta

```bash
k6 /scripts/criterio2_consulta.js
```

Abre uma turma de 200 vagas, espera ela aparecer na Consulta e roda dois cenários ao mesmo tempo, cada um com 5.000 alunos distintos em 1 minuto:

- `pedidos`: `POST /matriculas`, a carga do critério 1. Ela muda as vagas e gera os eventos que atualizam o read model e o cache.
- `consultas`: `GET /turmas` e `GET /turmas/{turma_id}`.

O k6 termina com código 99 se um limiar falhar:

- p99 de cada rota de consulta abaixo de `LIMIAR_P99_MS` (200);
- 99% das consultas com 200, para que uma recusa rápida (503) não passe por consulta rápida.

Variáveis (`-e NOME=valor`): `ALUNOS` (5000 por cenário), `DURACAO` (1m), `VAGAS` (200), `LIMIAR_P99_MS` (200), `TURMA_ID` (novo a cada execução), `JWT_SECRET`, `GATEWAY_URL`.

## Critério 3: sobrecarga com e sem load shedding

Duas rodadas com a mesma carga, mudando só o Gateway entre elas:

```bash
# Rodada com: proteções do contrato
k6 -e RODADA=com /scripts/criterio3_load_shedding.js

# Rodada sem: sem load shedding e sem bulkhead (nenhuma recusa por sobrecarga)
LOAD_SHEDDING=0 BULKHEAD_POR_DESTINO=100000 compose up -d --wait --no-deps gateway
esperar_fila
k6 -e RODADA=sem /scripts/criterio3_load_shedding.js

# Volta o Gateway ao contrato
compose up -d --wait --no-deps gateway
```

A rodada "sem" desliga também o bulkhead, para não haver nenhuma recusa por sobrecarga. Qual das duas proteções recusa depende de onde está o gargalo: com o Gateway em 1 CPU, a fila se forma na espera pela Inscrição e quem recusa é o bulkhead; com 0,5 CPU, a fila era pela CPU do Gateway e quem recusava era o load shedding (medido em [`docs/resultados/criterio-3.md`](../../docs/resultados/criterio-3.md#quem-recusou-load-shedding-ou-bulkhead)). Por isso as duas ficam desligadas na rodada "sem".

A carga sobe de 50 a `TAXA` pedidos por segundo (600) em `SUBIDA` (20s) e fica no pico por `DURACAO` (1m). Cada pedido é de um aluno diferente, então o rate limit por aluno não entra na conta. Cada resposta conta assim:

| Resposta | Conta como |
| --- | --- |
| 503 `sobrecarga` ou 429 `limite_excedido` | recusada pela proteção: o aluno sabe na hora e pode tentar de novo |
| qualquer outra, ou nenhuma em `TIMEOUT` (10s) | aceita |
| aceita com 202 | sucesso |

O limiar é `sucesso_das_aceitas` ≥ 95%. Na rodada "sem" ele deve falhar; é o comparativo. O resumo traz as aceitas por status (`aceitas{status:0}` é sem resposta em `TIMEOUT`).

Variáveis: `RODADA` (com), `TAXA` (600), `SUBIDA` (20s), `DURACAO` (1m), `TIMEOUT` (10s), `MAX_VUS` (2000), `VAGAS` (200), `TURMA_ID`, `JWT_SECRET`, `GATEWAY_URL`.

Para conferir que a sobrecarga não causou overbooking, rode o SQL do critério 1 na turma da rodada (o id aparece no início da saída do k6), depois de `esperar_fila`:

```bash
docker compose exec -T postgres psql -U vagas_user -d vagas -v turma_id=<TURMA_ID> \
  < tests/carga/verificar_criterio1.sql
```

## Workflow

O [`carga.yml`](../../.github/workflows/carga.yml) roda o critério 2 e as duas rodadas do critério 3 toda noite (03:00 em Brasília) e sob demanda (Actions > Carga > Run workflow). Os números ficam no resumo da execução e os JSONs do k6, no artefato `resultados-carga`. O job fica vermelho se o critério 2 ou a rodada "com" do critério 3 falharem.

## Cuidados

- Os números dependem da máquina: registre o hardware junto com o resultado, como em `docs/resultados/`.
- Cada execução cria uma turma e milhares de pedidos no banco. Para começar do zero: `docker compose down -v`.
- O critério 2 é sensível a qualquer outra carga na máquina: com o Gateway em 1 CPU, as execuções que falharam começaram com a carga média do macOS acima de 9 (ver [`docs/resultados/criterio-2.md`](../../docs/resultados/criterio-2.md)). Rode uma execução por vez, sem `docker stats` ou outro teste em paralelo, e registre a carga da máquina.
