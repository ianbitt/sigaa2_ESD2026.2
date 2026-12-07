# Critério 3 sob sobrecarga: taxa de sucesso com e sem load shedding

> Critério de sucesso 3 (README): sob sobrecarga, taxa de sucesso das matrículas aceitas ≥ 95%, com comparativo com e sem load shedding.
> Issue #14. Medido em 04/12/2026 sobre o `main` com as proteções do Gateway (#13, commit `22540f2`).

## Conclusão

**O critério 3 foi atendido: com as proteções, 100% das matrículas aceitas tiveram sucesso nas três execuções.** Sem elas, a taxa caiu para 29 a 31%.

O mesmo pico de pedidos (subindo até 600 por segundo, quase o dobro do que o Gateway atende) teve dois desfechos:

- **Com load shedding e bulkhead:** o Gateway recusou 75 a 81% dos pedidos com 503 `sobrecarga`, em menos de 75 ms (p95). Os pedidos que deixou passar foram todos atendidos com 202. Quase todas as recusas (98 a 99%) foram do load shedding; o bulkhead recusou pouco (ver [Quem recusou](#quem-recusou-load-shedding-ou-bulkhead)).
- **Sem eles:** o Gateway aceitou tudo e ficou sobrecarregado. Dois terços dos pedidos ficaram sem resposta em 10 s.
- **Mais matrículas atendidas com recusa do que sem:** as proteções entregaram 7.890 a 10.432 respostas 202 por execução, contra 4.578 a 5.241 sem elas.

Em todas as execuções, com e sem proteções, o banco terminou com exatamente 200 matrículas na turma de 200 vagas, sem duplicatas. A garantia contra overbooking é da transação do Vagas ([ADR-001](../adr/0001-vagas-dono-da-escrita-de-matricula.md)); as proteções do Gateway só decidem quanta carga chega até ela.

**Ressalva: as aceitas foram atendidas devagar.** Com proteções, o p95 das aceitas ficou entre 2,3 e 2,8 s, porque o Gateway trabalhou no limite de CPU (congelado em 92% dos períodos). O critério conta como sucesso o 202 em até 10 s. Para respostas rápidas também, o `MAX_EM_VOO` precisa ser calibrado para o Gateway com 0,5 CPU: ver [Observações](#observações).

## Ambiente

O mesmo da [medição de 04/12 do critério 2](criterio-2.md#medição-de-0412-p95): Apple M4 (4 núcleos de desempenho e 6 de eficiência) com 16 GiB; Docker Desktop com VM de 10 CPUs e 7,65 GiB; serviços com 0,5 CPU e 256 MiB; `--scale vagas-worker=4`; k6 v2.4.0 (`grafana/k6:2.4.0`) na rede do Compose.

| Rodada | Gateway |
| --- | --- |
| com | Valores do contrato: `LOAD_SHEDDING=1`, `MAX_EM_VOO=200`, `BULKHEAD_POR_DESTINO=50` |
| sem | `LOAD_SHEDDING=0` e `BULKHEAD_POR_DESTINO=100000`: nenhuma recusa por sobrecarga |

A rodada "sem" desliga também o bulkhead, para medir o Gateway sem nenhuma recusa por sobrecarga. Nesse cenário, desligar só o load shedding dá o mesmo resultado: numa execução extra com `LOAD_SHEDDING=0` e o bulkhead de 50 ligado, o sucesso das aceitas foi de 33,1% (ver [Quem recusou](#quem-recusou-load-shedding-ou-bulkhead)). O rate limit por aluno fica ligado nas duas rodadas, mas não age: cada pedido é de um aluno diferente.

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

O script `tests/carga/criterio3_load_shedding.js` abre uma turma de 200 vagas e manda pedidos de matrícula numa taxa que sobe de 50 a 600 por segundo em 20 s e fica em 600 por 1 minuto. Cada pedido é de um aluno diferente, com token assinado no k6. O teste de vazão da #13 mostrou que o Gateway, com 0,5 CPU, atende cerca de 300 a 400 requisições por segundo, então 600 é sobrecarga.

Cada resposta conta assim:

| Resposta | Conta como |
| --- | --- |
| 503 `sobrecarga` ou 429 `limite_excedido` | recusada pela proteção: o aluno sabe na hora e pode tentar de novo |
| qualquer outra, ou nenhuma em 10 s | aceita: o sistema tentou atender |
| aceita com 202 | sucesso |

**Taxa de sucesso das aceitas = sucessos ÷ aceitas.** O limiar do k6 é ≥ 95%.

## Execuções

Cada linha é uma execução da rodada, com até 2.000 usuários virtuais no k6. "Não enviados" são pedidos que o k6 não conseguiu disparar porque todos os usuários virtuais estavam presos esperando resposta.

| Execução | Rodada | Pedidos enviados | Recusados (503) | Aceitos | 202 | **Sucesso das aceitas** | Aceitos sem 202 | p50 / p95 das aceitas | p95 das recusas | Não enviados |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | com | 42.335 | 32.655 | 9.680 | 9.680 | **100%** ✓ | 0 | 1,48 s / 2,42 s | 74 ms | 165 |
| 1 | sem | 15.858 | 0 | 15.858 | 4.578 | **28,9%** ✗ | 9.918 sem resposta, 1.362 × 502 | 10 s / 10 s | n/a | 26.641 |
| 2 | com | 42.388 | 31.956 | 10.432 | 10.432 | **100%** ✓ | 0 | 1,41 s / 2,30 s | 68 ms | 111 |
| 2 | sem | 16.916 | 0 | 16.916 | 5.196 | **30,7%** ✗ | 9.428 sem resposta, 2.292 × 502 | 10 s / 10 s | n/a | 25.582 |
| 3 | com | 42.371 | 34.481 | 7.890 | 7.890 | **100%** ✓ | 0 | 2,00 s / 2,81 s | 71 ms | 128 |
| 3 | sem | 16.647 | 0 | 16.647 | 5.241 | **31,5%** ✗ | 10.680 sem resposta, 726 × 502 | 10 s / 10 s | n/a | 25.852 |

- **A execução 3 é a oficial:** ambiente limpo, com o Jaeger limitado pelo `compose.carga.yml`.
- **As execuções 1 e 2 rodaram antes desse limite.** Na 1, o Jaeger morreu por falta de memória durante a rodada "sem"; na 2, ele estava fora. O resultado do critério 3 foi o mesmo nas três.

### Verificação no banco

Com a fila vazia, o `tests/carga/verificar_criterio1.sql` nas turmas da execução oficial:

| Turma | Matrículas | Duplicatas | `vagas` | Desconto bate com matrículas | Veredito |
| --- | --- | --- | --- | --- | --- |
| `C3-com-1796412543215` | 200 | 0 | 0 | sim | APROVADO |
| `C3-sem-1796412635077` | 200 | 0 | 0 | sim | APROVADO |

As turmas da execução 1 deram o mesmo resultado.

### Quem recusou: load shedding ou bulkhead

Pelo contador `gateway_rejeicoes_total` do Prometheus, na janela de cada execução da rodada "com":

| Execução | Recusas do load shedding | Recusas do bulkhead (Inscrição) |
| --- | --- | --- |
| 1 | 34.101 | 535 |
| 2 | 31.665 | 841 |
| 3 | 34.986 | 300 |

O `increase` do Prometheus extrapola entre uma coleta e outra, então a soma difere um pouco da contagem do k6. Em todas as execuções o Gateway ficou com 200 requisições em voo, o `MAX_EM_VOO`.

Para ver o bulkhead sozinho, uma execução extra em 06/12/2026 desligou só o load shedding (`LOAD_SHEDDING=0`, `BULKHEAD_POR_DESTINO=50`), com a mesma carga:

| Rodada | Pedidos enviados | Recusados (503) | Aceitos | 202 | **Sucesso das aceitas** | Aceitos sem 202 | p50 / p95 das recusas | Não enviados |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| só bulkhead | 16.383 | 873 | 15.510 | 5.131 | **33,1%** ✗ | 10.379 sem resposta | 5,3 s / 9,7 s | 26.116 |

O resultado é o da rodada "sem", e o banco terminou de novo com 200 matrículas, sem duplicatas (APROVADO).

**Por que o bulkhead quase não age aqui.** O load shedding conta as requisições dentro do Gateway; o bulkhead conta só as que estão esperando a Inscrição. Antes de chegar ao bulkhead, cada pedido valida o JWT e passa pelo Redis do rate limit, e com o Gateway no limite de CPU a maior parte do tempo é fila pela CPU do próprio Gateway, não espera pela Inscrição. O Gateway chega a centenas de requisições em voo com menos de 50 na Inscrição, e as poucas recusas do bulkhead chegam depois de segundos de fila. O bulkhead age primeiro quando o gargalo é o destino, como uma Inscrição lenta ou travada, e não o próprio Gateway.

## Observações

- **O Gateway é o gargalo nas duas rodadas.** Ele ficou congelado pelo limite de CPU em 91 a 92% dos períodos de 100 ms. Com proteções, a recusa custa pouco e mantém a fila curta; sem elas, cada pedido ocupa o Gateway até o timeout, e a vazão útil cai.
- **`MAX_EM_VOO=200` é alto para 0,5 CPU.** É ele que limita a fila dentro do Gateway, e o tamanho dessa fila define a espera das aceitas. O Gateway entregou de 99 a 130 respostas 202 por segundo; com 200 requisições em voo, isso dá uma espera de 1,5 a 2 s (lei de Little), perto da mediana medida (1,4 a 2,0 s). Com a mesma vazão, um `MAX_EM_VOO` entre 20 e 50 deixaria a espera na faixa de 0,2 a 0,5 s, recusando o excedente mais cedo. É uma estimativa, não foi medida. Mais CPU no Gateway (ver o [critério 2](criterio-2.md)) também baixa esse tempo. Os valores do contrato são decisão da equipe; o `compose.carga.yml` aceita `MAX_EM_VOO` do shell para testar.
- **Os pedidos sem resposta na rodada "sem" não estão perdidos.** O k6 desistiu em 10 s, mas o pedido pode ter chegado à fila depois. A verificação no banco mostra que nenhum pedido aceito virou matrícula a mais.

## Limitações

- **Uma máquina só, a mesma do critério 2.** O k6 disputa CPU com o sistema, e os números variam entre execuções. A diferença entre as rodadas (100% contra cerca de 30%) é grande o bastante para não depender disso.
- **Taxa fixa.** O pico de 600 pedidos por segundo foi escolhido como quase o dobro da capacidade medida; outras taxas mudam as proporções, não o sentido do resultado.
