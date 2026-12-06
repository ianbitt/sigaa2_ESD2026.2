# Critério 2 sob carga: p95 da consulta de vagas

> Critério de sucesso 2 (README): p95 da consulta de vagas abaixo de 200 ms sob a carga do critério 1 (5.000 usuários em 1 minuto disputando 200 vagas).
> Issue #14. Medido em 04/12/2026 sobre o `main` com as proteções do Gateway (#13, commit `22540f2`).

## Conclusão

**Com os recursos do contrato, o critério 2 não foi atendido.** Nas três execuções oficiais, o p95 de `GET /turmas/{turma_id}` ficou entre 203 e 305 ms, e o de `GET /turmas`, entre 231 e 327 ms. A mediana ficou entre 2 e 4 ms: a maioria das consultas é rápida, e o que estoura a meta é a cauda.

**O tempo a mais vem do Gateway, não da Consulta.** Pelo Prometheus, a própria Consulta respondeu com p95 abaixo de 100 ms em todas as execuções, enquanto o Gateway, na frente dela, ficou entre 309 e 375 ms. O Gateway gasta de 1,6 a 2,8 ms de CPU por requisição; com cerca de 250 requisições por segundo, ele precisa de 0,4 a 0,7 CPU e tem 0,5. O kernel o congelou em 33 a 42% dos períodos de 100 ms (throttling do limite de CPU), e as requisições que chegam nesses intervalos esperam.

**Com 1 CPU no Gateway, o critério passa na maioria das execuções:** p95 entre 10 e 13 ms em 4 de 6. As outras 2 falharam (307 e 513 ms) com o Gateway gastando muito mais CPU por requisição na mesma configuração, o que atribuímos à máquina (ver [Limitações](#limitações)).

Para a Consulta, o resultado confirma o desenho do [ADR-002](../adr/0002-read-model-proprio-da-consulta.md): read model próprio e Cache-Aside respondem abaixo de 100 ms sob a carga do critério 1. O que falta para o critério 2 é CPU no Gateway, a entrada de todas as requisições, que hoje tem o mesmo limite de 0,5 CPU dos outros serviços. A recomendação é dar 1 CPU ao Gateway ou rodar duas réplicas dele, uma mudança no `docker-compose.yml` para a equipe decidir.

## Ambiente

| Item | Valor |
| --- | --- |
| Máquina | Apple M4 (4 núcleos de desempenho e 6 de eficiência), 16 GiB de RAM, macOS 27.0.1 |
| Docker | Docker Desktop, Engine 29.0.1, Compose 2.40.3; VM com 10 CPUs e 7,65 GiB |
| Limites dos serviços | Os do `docker-compose.yml`: cada serviço Python com 0,5 CPU e 256 MiB |
| Gateway | Proteções da #13 com os valores do contrato: `RATE_LIMIT_POR_SEGUNDO=5`, `MAX_EM_VOO=200`, `BULKHEAD_POR_DESTINO=50` |
| Workers | `--scale vagas-worker=4`, como no critério 1 |
| Jaeger | Limitado a 50.000 traces pelo `tests/carga/compose.carga.yml` (ver [Execuções descartadas](#execuções-descartadas)) |
| k6 | v2.4.0, imagem `grafana/k6:2.4.0`, na rede do Compose, falando com `http://gateway:8000` |

## Como reproduzir

Na raiz do repositório (detalhes em [`tests/carga/README.md`](../../tests/carga/README.md)):

```bash
compose() { docker compose -f docker-compose.yml -f tests/carga/compose.carga.yml "$@"; }
compose up -d --build --wait --scale vagas-worker=4
REDE=$(docker inspect -f '{{range $k, $v := .NetworkSettings.Networks}}{{$k}}{{end}}' "$(compose ps -q gateway)")
docker run --rm -i --network "$REDE" -v "$PWD/tests/carga:/scripts:ro" grafana/k6:2.4.0 \
  run /scripts/criterio2_consulta.js
```

O k6 termina com código 99 se o critério não for atendido. O workflow [`carga.yml`](../../.github/workflows/carga.yml) roda o mesmo teste toda noite.

## O que o teste faz

O script `tests/carga/criterio2_consulta.js` abre uma turma de 200 vagas, espera ela chegar à Consulta pelo evento `turma_aberta` e roda dois cenários ao mesmo tempo, cada um com 5.000 alunos distintos em 1 minuto (taxa constante, cerca de 83 por segundo):

| Cenário | Requisições | Papel |
| --- | --- | --- |
| `pedidos` | `POST /matriculas` | a carga do critério 1: muda as vagas e gera os eventos que atualizam o read model e o cache |
| `consultas` | `GET /turmas` e `GET /turmas/{turma_id}` | um aluno olhando as vagas; é o que o critério mede |

No total são cerca de 15.000 requisições, 248 por segundo, todas pelo Gateway. Os tokens são assinados no próprio k6 com `JWT_SECRET`, para a carga não passar pela Identidade.

Os limiares do k6 são o critério:

- p95 de cada rota de consulta abaixo de 200 ms;
- 99% das consultas com 200, para que uma recusa rápida (503 do load shedding ou do bulkhead) não passe por consulta rápida.

## Execuções oficiais

Gateway com 0,5 CPU, a configuração do contrato. Tempos em ms.

| Execução | `GET /turmas/{turma_id}` p50 / p95 / p99 | `GET /turmas` p50 / p95 / p99 | Consultas com 200 | Pedidos com 202 | Gateway congelado | Veredito |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | 2,6 / **203** / 351 | 4,0 / **231** / 410 | 99,69% | 5.000 | 42% dos períodos | ✗ |
| 2 | 2,3 / **216** / 491 | 3,6 / **239** / 483 | 99,80% | 5.000 | 33% | ✗ |
| 3 | 2,3 / **305** / 397 | 3,5 / **327** / 432 | 100% | 5.000 | 34% | ✗ |

p95 de `GET /turmas/{turma_id}` medido em cada serviço pelo Prometheus, na janela de cada execução:

| Execução | Gateway | Consulta |
| --- | --- | --- |
| 1 | 369 ms | < 100 ms |
| 2 | 375 ms | < 100 ms |
| 3 | 309 ms | < 100 ms |

O histograma padrão do Instrumentator tem um bucket só abaixo de 100 ms, então o p95 da Consulta aparece apenas como "menor que 100 ms".

## Comparação: Gateway com 1 CPU

Mesma carga, mudando só o limite de CPU do Gateway por um override fora do repositório. Não é a configuração do contrato; mostra onde está o gargalo.

| Execução | p95 `GET /turmas/{turma_id}` | p95 `GET /turmas` | Consultas com 200 | CPU do Gateway por requisição | Veredito |
| --- | --- | --- | --- | --- | --- |
| Exploratória | 13 ms | 28 ms | 100% | não medida | ✓ |
| Oficial 1 | 11 ms | 19 ms | 100% | não medida (2% dos períodos congelados) | ✓ |
| Oficial 2 | 513 ms | 553 ms | 93,66% | não medida (19% dos períodos congelados) | ✗ |
| Medição de CPU A | 11 ms | 19 ms | 100% | 1.753 µs | ✓ |
| Medição de CPU B, sem OpenTelemetry | 10 ms | 21 ms | 100% | 1.572 µs | ✓ |
| Medição de CPU C | 307 ms | 340 ms | 100% | 2.842 µs | ✗ |

- **As falhas com 1 CPU vêm de o Gateway gastar mais CPU por requisição, não de outro serviço.** Entre A e C, com a mesma configuração, o custo subiu 1,6 vez. Na execução oficial 2 o Gateway chegou a usar mais de 1 CPU inteira em 19% dos períodos, para a mesma taxa que na oficial 1 usou menos de meia.
- **O OpenTelemetry custa cerca de 10% da CPU do Gateway** (A contra B). É um custo real, mas não explica a variação.

## Execuções descartadas

As primeiras execuções do dia rodaram sem o limite de traces do Jaeger e ficaram fora das tabelas acima:

- **Com o Jaeger guardando tudo em memória:** p95 de `GET /turmas/{turma_id}` de 389 a 707 ms em 4 execuções. A memória dele chegou a 1,9 GiB.
- **Com o Jaeger morto por falta de memória (OOMKilled) no meio da carga do critério 3:** os serviços ficaram tentando exportar traces para um host que não existia mais. O Gateway ficou congelado em 92 a 99% dos períodos, com p95 de 1,3 a 1,7 s em 3 execuções. Uma quarta passou (133 ms), dentro da variação descrita abaixo.

Por isso o `tests/carga/compose.carga.yml` limita o Jaeger a 50.000 traces nos testes de carga. O `docker-compose.yml` principal continua sem limite; vale corrigir lá também.

## Limitações

- **Variação entre execuções.** Com a mesma configuração, o custo de CPU por requisição do Gateway variou 1,6 vez. A hipótese mais provável é a máquina: o M4 tem núcleos de desempenho e de eficiência, e o macOS escolhe em quais deles roda a VM do Docker; num núcleo de eficiência a mesma requisição gasta mais tempo de CPU. Não conseguimos confirmar isso de dentro da VM. O workflow noturno roda num runner com vCPUs iguais e deve variar menos.
- **Uma máquina só.** O k6 roda na mesma máquina que o sistema e disputa CPU com ele. Os números servem para comparar configurações, não como capacidade absoluta.
- **A lista cresce com o banco.** `GET /turmas` devolve todas as turmas do read model, e cada execução de teste abre uma turma nova. As medições acima foram feitas com menos de 30 turmas.
