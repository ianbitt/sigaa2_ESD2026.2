# Critério 3 sob sobrecarga: taxa de sucesso com e sem load shedding

> Critério de sucesso 3 (README): sob sobrecarga, taxa de sucesso das matrículas aceitas ≥ 95%, com comparativo com e sem load shedding.
> Issue #14. Medição oficial em 10/12/2026, com o Gateway em 1 CPU e os ajustes de código do [critério 2](criterio-2.md). A medição de 04/12, com o Gateway em 0,5 CPU, está em [Medição de 04/12 (Gateway com 0,5 CPU)](#medição-de-0412-gateway-com-05-cpu).

## Conclusão

**O critério 3 foi atendido: com as proteções, 100% das matrículas aceitas tiveram sucesso nas três execuções.** Sem elas, a taxa caiu para 39,5 a 40,4%.

O mesmo pico de pedidos (subindo até 600 por segundo) teve dois desfechos:

- **Com load shedding e bulkhead:** o Gateway recusou 59 a 60% dos pedidos com 503 `sobrecarga`, em até 10 ms (p95). Os pedidos que deixou passar foram todos atendidos com 202, com p50 / p95 / p99 de 200 a 207 / 375 a 381 / 465 a 481 ms. Com 1 CPU, todas as recusas foram do bulkhead da Inscrição; o load shedding não chegou a agir (ver [Quem recusou](#quem-recusou-load-shedding-ou-bulkhead)).
- **Sem eles:** o Gateway aceitou tudo e a Inscrição, com 0,5 CPU, virou o gargalo. 60% dos pedidos receberam 502 quando o Gateway desistiu de esperar a Inscrição (timeout de 2 s), e as aceitas levaram de 2,2 a 3,0 s.
- **Atendidas com e sem recusa:** as proteções entregaram 17.124 a 17.458 respostas 202 por execução, contra 16.165 a 16.529 sem elas. Com 0,5 CPU no Gateway (04/12), a diferença era maior: 7.890 a 10.432 contra 4.578 a 5.241.

Em todas as execuções, com e sem proteções, o banco terminou com exatamente 200 matrículas na turma de 200 vagas, sem duplicatas. A garantia contra overbooking é da transação do Vagas ([ADR-001](../adr/0001-vagas-dono-da-escrita-de-matricula.md)); as proteções do Gateway só decidem quanta carga chega até ela.

**O que mudou com 1 CPU no Gateway.** Em 04/12, com 0,5 CPU, o Gateway era o gargalo (congelado em 91 a 92% dos períodos), o load shedding fazia 98 a 99% das recusas e as aceitas levavam de 2,3 a 2,8 s (p95). Agora o Gateway fica congelado em 2% dos períodos na rodada "com", o bulkhead recusa na porta da Inscrição e as aceitas levam 0,4 s (p95).

## Ambiente

O mesmo da [medição oficial do critério 2](criterio-2.md#ambiente): Apple M4 Pro (10 núcleos de desempenho e 4 de eficiência) com 48 GiB; Docker Desktop com VM de 14 CPUs e 19,5 GiB; Gateway com 1 CPU e 256 MiB, os outros serviços Python com 0,5 CPU e 256 MiB; Jaeger limitado a 50.000 traces; `--scale vagas-worker=4`; k6 v2.4.0 (`grafana/k6:2.4.0`) na rede do Compose. A máquina não estava dedicada: cada execução começou com a carga média de 1 minuto do macOS abaixo de 10, registrada em cada linha.

| Rodada | Gateway |
| --- | --- |
| com | Valores do contrato: `LOAD_SHEDDING=1`, `MAX_EM_VOO=200`, `BULKHEAD_POR_DESTINO=50` |
| sem | `LOAD_SHEDDING=0` e `BULKHEAD_POR_DESTINO=100000`: nenhuma recusa por sobrecarga |

A rodada "sem" desliga também o bulkhead, para medir o Gateway sem nenhuma recusa por sobrecarga. O rate limit por aluno fica ligado nas duas rodadas, mas não age: cada pedido é de um aluno diferente. As duas rodadas se alternaram (com, sem, com, sem...), recriando o Gateway entre elas.

## Como reproduzir

Na raiz do repositório (detalhes em [`tests/carga/README.md`](../../tests/carga/README.md)):

```bash
compose() { docker compose -f docker-compose.yml -f tests/carga/compose.carga.yml "$@"; }
compose up -d --build --wait --scale vagas-worker=4
REDE=$(docker inspect -f '{{range $k, $v := .NetworkSettings.Networks}}{{$k}}{{end}}' "$(compose ps -q gateway)")
k6() { docker run --rm -i --network "$REDE" -v "$PWD/tests/carga:/scripts:ro" grafana/k6:2.4.0 run "$@"; }
esperar_fila() {
  until docker compose exec -T rabbitmq rabbitmqctl -q list_queues name messages \
    | awk '$1 == "matriculas.pedidos" { exit $2 != 0 }'; do sleep 2; done
}

k6 -e RODADA=com /scripts/criterio3_load_shedding.js

LOAD_SHEDDING=0 BULKHEAD_POR_DESTINO=100000 compose up -d --wait --no-deps gateway
esperar_fila
k6 -e RODADA=sem /scripts/criterio3_load_shedding.js   # deve falhar o limiar: é o comparativo

compose up -d --wait --no-deps gateway                 # volta ao contrato
```

O workflow [`carga.yml`](../../.github/workflows/carga.yml) roda as duas rodadas toda noite.

## O que o teste faz

O script `tests/carga/criterio3_load_shedding.js` abre uma turma de 200 vagas e manda pedidos de matrícula numa taxa que sobe de 50 a 600 por segundo em 20 s e fica em 600 por 1 minuto. Cada pedido é de um aluno diferente, com token assinado no k6. O teste de vazão da #13 mostrou que o Gateway, com 0,5 CPU, atende cerca de 300 a 400 requisições por segundo, então 600 era sobrecarga para ele. Com o Gateway em 1 CPU, o gargalo passa a ser a Inscrição, que continua com 0,5 CPU: nas execuções abaixo, o sistema entregou cerca de 17 mil respostas 202 em 80 s, perto de 220 por segundo no pico, então 600 continua sendo sobrecarga.

Cada resposta conta assim:

| Resposta | Conta como |
| --- | --- |
| 503 `sobrecarga` ou 429 `limite_excedido` | recusada pela proteção: o aluno sabe na hora e pode tentar de novo |
| qualquer outra, ou nenhuma em 10 s | aceita: o sistema tentou atender |
| aceita com 202 | sucesso |

**Taxa de sucesso das aceitas = sucessos ÷ aceitas.** O limiar do k6 é ≥ 95%.

## Execuções

Cada linha é uma execução da rodada, com até 2.000 usuários virtuais no k6. "Não enviados" são pedidos que o k6 não conseguiu disparar porque todos os usuários virtuais estavam presos esperando resposta. "Gateway congelado" é a fração dos períodos de 100 ms com throttling, lida do `cpu.stat` do cgroup.

| Execução | Rodada | Carga do macOS | Pedidos enviados | Recusados (503) | Aceitos | 202 | **Sucesso das aceitas** | Aceitos sem 202 | p50 / p95 / p99 das aceitas | p95 das recusas | Não enviados | Gateway congelado |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | com | 6,1 | 42.499 | 25.259 | 17.240 | 17.240 | **100%** ✓ | 0 | 207 / 377 / 469 ms | 10 ms | 0 | 2% |
| 1 | sem | 6,9 | 40.874 | 0 | 40.874 | 16.229 | **39,7%** ✗ | 24.645 × 502 | 2,17 / 2,81 / 3,01 s | n/a | 1.625 | 25% |
| 2 | com | 7,5 | 42.500 | 25.042 | 17.458 | 17.458 | **100%** ✓ | 0 | 200 / 375 / 465 ms | 8 ms | 0 | 2% |
| 2 | sem | 5,7 | 40.966 | 0 | 40.966 | 16.165 | **39,5%** ✗ | 24.801 × 502 | 2,17 / 2,80 / 3,00 s | n/a | 1.534 | 23% |
| 3 | com | 4,5 | 42.499 | 25.375 | 17.124 | 17.124 | **100%** ✓ | 0 | 206 / 381 / 481 ms | 8 ms | 0 | 2% |
| 3 | sem | 7,4 | 40.926 | 0 | 40.926 | 16.529 | **40,4%** ✗ | 24.397 × 502 | 2,16 / 2,79 / 3,00 s | n/a | 1.573 | 21% |

Na rodada "sem", nenhum pedido ficou sem resposta em 10 s: o Gateway, com 1 CPU, devolveu 502 `servico_indisponivel` depois de 2 s esperando a Inscrição (o timeout do cliente HTTP dele). Com 0,5 CPU, em 04/12, o próprio Gateway não dava conta, e dois terços dos pedidos ficavam sem resposta.

### Verificação no banco

Com a fila vazia, o `tests/carga/verificar_criterio1.sql` nas turmas das seis execuções e das duas execuções extras (abaixo) deu o mesmo resultado em todas: 200 matrículas, nenhuma duplicata, `vagas = 0` e o desconto batendo com as matrículas (APROVADO). Por exemplo, na execução 3:

| Turma | Matrículas | Duplicatas | `vagas` | Desconto bate com matrículas | Veredito |
| --- | --- | --- | --- | --- | --- |
| `C3-com-1796930890595` | 200 | 0 | 0 | sim | APROVADO |
| `C3-sem-1796930978825` | 200 | 0 | 0 | sim | APROVADO |

### Quem recusou: load shedding ou bulkhead

Pelo contador `gateway_rejeicoes_total` do Prometheus, na janela de cada execução da rodada "com", todas as recusas foram do bulkhead da Inscrição: 25.249, 24.914 e 25.036 (o `increase` do Prometheus extrapola entre uma coleta e outra, então difere um pouco da contagem do k6). O load shedding não recusou nenhuma.

**Por que mudou.** Com 1 CPU, o Gateway processa os pedidos mais rápido do que a Inscrição os atende. A fila se forma na espera pela Inscrição, que é exatamente o que o bulkhead conta: com 50 pedidos esperando por ela, o próximo recebe 503 na hora, e o Gateway nunca chega a 200 requisições em voo, o limite do load shedding. Com 0,5 CPU, era o contrário: a fila era pela CPU do próprio Gateway, e quem recusava era o load shedding (ver a [medição de 04/12](#quem-recusou-em-0412)).

Para ver cada proteção sozinha com 1 CPU, duas execuções extras com a mesma carga:

| Configuração | Carga do macOS | Pedidos enviados | Recusados (503) | Aceitos | **Sucesso das aceitas** | p50 / p95 / p99 das aceitas | p95 das recusas | Não enviados | Gateway congelado |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| só bulkhead (`LOAD_SHEDDING=0`, `BULKHEAD_POR_DESTINO=50`) | 4,7 | 42.499 | 25.344 | 17.155 | **100%** ✓ | 204 / 378 / 517 ms | 9 ms | 0 | 2% |
| só load shedding (`LOAD_SHEDDING=1`, `BULKHEAD_POR_DESTINO=100000`) | 5,0 | 42.451 | 26.453 | 15.998 | **100%** ✓ | 907 / 1.386 / 1.638 ms | 7 ms | 48 | 7% |

Com 1 CPU, cada proteção sozinha atende o critério. O bulkhead recusa mais cedo, então as aceitas esperam menos; só com o load shedding, o Gateway segura até 200 pedidos em voo, e as aceitas esperam a fila andar (0,9 s de mediana, perto do que a lei de Little prevê: 200 em voo ÷ cerca de 200 respostas 202 por segundo = 1 s).

## Observações

- **O gargalo agora é a Inscrição.** Na rodada "com", o Gateway ficou congelado em 2% dos períodos; na "sem", em 21 a 25%, porque segurou milhares de pedidos esperando a Inscrição.
- **`MAX_EM_VOO=200` não age com 1 CPU nesta carga**, porque o bulkhead recusa antes. Ele continua sendo a proteção do Gateway quando o gargalo é a CPU dele, como com 0,5 CPU ou numa carga mais leve por pedido. Só com ele, a espera das aceitas sobe para cerca de 0,9 s; um valor menor a reduziria, mas os valores do contrato são decisão da equipe. O `compose.carga.yml` aceita `MAX_EM_VOO` do shell para testar.
- **Os 502 da rodada "sem" não são pedidos perdidos.** O Gateway desistiu em 2 s, mas o pedido pode ter chegado à fila depois. A verificação no banco mostra que nenhum pedido aceito virou matrícula a mais.

## Limitações

- **Uma máquina só, a mesma do critério 2.** O k6 disputa CPU com o sistema, e os números variam entre execuções. A diferença entre as rodadas (100% contra cerca de 40%) é grande o bastante para não depender disso.
- **Taxa fixa.** O pico de 600 pedidos por segundo foi escolhido como quase o dobro da capacidade medida do Gateway com 0,5 CPU; outras taxas mudam as proporções, não o sentido do resultado.

## Medição de 04/12 (Gateway com 0,5 CPU)

Medição anterior, do Ian, sobre o `main` com as proteções do Gateway (#13, commit `22540f2`), quando o Gateway tinha 0,5 CPU e não tinha os ajustes de código. Ambiente da [medição de 04/12 do critério 2](criterio-2.md#medição-de-0412-p95): Apple M4 (4 núcleos de desempenho e 6 de eficiência) com 16 GiB; Docker Desktop com VM de 10 CPUs e 7,65 GiB. O critério também foi atendido: 100% de sucesso das aceitas com as proteções, 29 a 31% sem elas.

Cada linha é uma execução da rodada, com até 2.000 usuários virtuais no k6. "Não enviados" são pedidos que o k6 não conseguiu disparar porque todos os usuários virtuais estavam presos esperando resposta.

| Execução | Rodada | Pedidos enviados | Recusados (503) | Aceitos | 202 | **Sucesso das aceitas** | Aceitos sem 202 | p50 / p95 das aceitas | p95 das recusas | Não enviados |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | com | 42.335 | 32.655 | 9.680 | 9.680 | **100%** ✓ | 0 | 1,48 s / 2,42 s | 74 ms | 165 |
| 1 | sem | 15.858 | 0 | 15.858 | 4.578 | **28,9%** ✗ | 9.918 sem resposta, 1.362 × 502 | 10 s / 10 s | n/a | 26.641 |
| 2 | com | 42.388 | 31.956 | 10.432 | 10.432 | **100%** ✓ | 0 | 1,41 s / 2,30 s | 68 ms | 111 |
| 2 | sem | 16.916 | 0 | 16.916 | 5.196 | **30,7%** ✗ | 9.428 sem resposta, 2.292 × 502 | 10 s / 10 s | n/a | 25.582 |
| 3 | com | 42.371 | 34.481 | 7.890 | 7.890 | **100%** ✓ | 0 | 2,00 s / 2,81 s | 71 ms | 128 |
| 3 | sem | 16.647 | 0 | 16.647 | 5.241 | **31,5%** ✗ | 10.680 sem resposta, 726 × 502 | 10 s / 10 s | n/a | 25.852 |

- **A execução 3 era a oficial:** ambiente limpo, com o Jaeger limitado pelo `compose.carga.yml`.
- **As execuções 1 e 2 rodaram antes desse limite.** Na 1, o Jaeger morreu por falta de memória durante a rodada "sem"; na 2, ele estava fora. O resultado do critério 3 foi o mesmo nas três.

### Verificação no banco (04/12)

Com a fila vazia, o `tests/carga/verificar_criterio1.sql` nas turmas da execução oficial:

| Turma | Matrículas | Duplicatas | `vagas` | Desconto bate com matrículas | Veredito |
| --- | --- | --- | --- | --- | --- |
| `C3-com-1796412543215` | 200 | 0 | 0 | sim | APROVADO |
| `C3-sem-1796412635077` | 200 | 0 | 0 | sim | APROVADO |

As turmas da execução 1 deram o mesmo resultado.

### Quem recusou em 04/12

Pelo contador `gateway_rejeicoes_total` do Prometheus, na janela de cada execução da rodada "com":

| Execução | Recusas do load shedding | Recusas do bulkhead (Inscrição) |
| --- | --- | --- |
| 1 | 34.101 | 535 |
| 2 | 31.665 | 841 |
| 3 | 34.986 | 300 |

O `increase` do Prometheus extrapola entre uma coleta e outra, então a soma difere um pouco da contagem do k6. Em todas as execuções o Gateway ficou com 200 requisições em voo, o `MAX_EM_VOO`.

Para ver o bulkhead sozinho com 0,5 CPU, uma execução extra em 06/12/2026 desligou só o load shedding (`LOAD_SHEDDING=0`, `BULKHEAD_POR_DESTINO=50`), com a mesma carga:

| Rodada | Pedidos enviados | Recusados (503) | Aceitos | 202 | **Sucesso das aceitas** | Aceitos sem 202 | p50 / p95 das recusas | Não enviados |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| só bulkhead | 16.383 | 873 | 15.510 | 5.131 | **33,1%** ✗ | 10.379 sem resposta | 5,3 s / 9,7 s | 26.116 |

O resultado é o da rodada "sem", e o banco terminou de novo com 200 matrículas, sem duplicatas (APROVADO).

**Por que o bulkhead quase não age aqui.** O load shedding conta as requisições dentro do Gateway; o bulkhead conta só as que estão esperando a Inscrição. Antes de chegar ao bulkhead, cada pedido valida o JWT e passa pelo Redis do rate limit, e com o Gateway no limite de CPU a maior parte do tempo é fila pela CPU do próprio Gateway, não espera pela Inscrição. O Gateway chega a centenas de requisições em voo com menos de 50 na Inscrição, e as poucas recusas do bulkhead chegam depois de segundos de fila. O bulkhead age primeiro quando o gargalo é o destino, como uma Inscrição lenta ou travada, e não o próprio Gateway.

### Observações de 04/12

- **O Gateway era o gargalo nas duas rodadas.** Ele ficou congelado pelo limite de CPU em 91 a 92% dos períodos de 100 ms. Com proteções, a recusa custava pouco e mantinha a fila curta; sem elas, cada pedido ocupava o Gateway até o timeout, e a vazão útil caía.
- **As aceitas eram atendidas devagar.** Com proteções, o p95 das aceitas ficou entre 2,3 e 2,8 s. O Gateway entregou de 99 a 130 respostas 202 por segundo; com 200 requisições em voo (`MAX_EM_VOO`), isso dá uma espera de 1,5 a 2 s (lei de Little), perto da mediana medida (1,4 a 2,0 s).
