# ADR-003: Proteções do Gateway (load shedding, rate limit por aluno e bulkhead por destino) e Gateway com 1 CPU

- **Status:** Aceito em 10/12/2026. As proteções entraram em 04/12 (PR #41) e o critério 3 foi atendido com o Gateway em 0,5 CPU (04/12) e em 1 CPU (10/12), com 100% de sucesso das aceitas contra 28,9 a 31,5% (0,5 CPU) e 39,5 a 40,4% (1 CPU) sem as proteções ([resultados do critério 3](../resultados/criterio-3.md)). O Gateway passou a 1 CPU em 10/12 (PR #47), depois do diagnóstico do critério 2 ([resultados do critério 2](../resultados/criterio-2.md)).
- **Data:** 30/11/2026 (valores no contrato, PR #1); implementado em 04/12/2026 (PR #41); recurso do Gateway revisto em 10/12/2026 (PR #47)
- **Decisores:** Daniel Victor Carneiro Brandão da Costa, Davi Nasiasene Amorim, Ian Rocha Bittencourt

## Contexto

Toda requisição pública passa pelo Gateway. No pico, chegam mais pedidos do que a Inscrição consegue atender, e um sistema sem proteção aceita tudo, deixa as requisições na fila até o timeout e entrega menos do que entregaria recusando o excedente. O critério de sucesso 3 pede, sob sobrecarga, taxa de sucesso das matrículas aceitas de pelo menos 95%, com comparativo com e sem load shedding.

Três problemas diferentes precisam de proteção:

1. **Excesso total de carga no próprio Gateway**, que é um processo Python único com limite de CPU.
2. **Um aluno (ou script) repetindo requisições** e ocupando a capacidade dos outros.
3. **Um destino lento** (por exemplo, uma Inscrição saturada) prendendo as requisições que iam para outros destinos, como as consultas de vagas.

Além disso, o critério 2 (p99 da consulta abaixo de 200 ms) mede a latência pelo Gateway, então o recurso dado a ele entra na mesma decisão.

## Decisão

Um middleware ASGI (`services/gateway/app/protecao.py`) aplica as três proteções a toda rota pública, **nesta ordem**:

| Ordem | Proteção | Regra | Resposta | Valor (contrato) |
| --- | --- | --- | --- | --- |
| 1 | Load shedding | Com `MAX_EM_VOO` requisições em voo neste processo, a próxima é recusada | 503 `sobrecarga`, `Retry-After: 1` | `MAX_EM_VOO=200` (`LOAD_SHEDDING=0` desliga, só para o comparativo) |
| 2 | Rate limit por aluno | `INCR` + `EXPIRE 2` na chave `rl:{aluno_id}:{epoch_segundo}` no Redis, numa transação | 429 `limite_excedido`, `Retry-After: 1` | `RATE_LIMIT_POR_SEGUNDO=5` |
| 3 | Bulkhead por destino | Um `asyncio.Semaphore` por serviço de destino; cheio, recusa na hora, sem esperar vaga | 503 `sobrecarga`, `Retry-After: 1` | `BULKHEAD_POR_DESTINO=50` |

Por que essa ordem:

- **Load shedding primeiro** porque é a mais barata: um contador em memória, sem Redis e sem validar o JWT. É justamente no excesso de carga que a recusa precisa custar pouco.
- **Rate limit depois da validação do token:** só conta a cota de um token válido de aluno, para que ninguém esgote a cota de outro com um token falso. Coordenação e login não gastam cota. Com o Redis fora ou lento (timeout de 0,2 s), a requisição passa e o evento é contado em `gateway_rate_limit_falhas_total`: o rate limit protege o núcleo, mas não pode ser ele a derrubar o sistema.
- **Bulkhead por último**, perto da chamada ao destino, porque ele conta só as requisições que esperam aquele destino. Assim, uma Inscrição lenta ocupa só as 50 vagas dela, e as rotas da Consulta continuam respondendo (coberto por `test_inscricao_lenta_nao_bloqueia_as_rotas_da_consulta` no PR #41).

`/health` e `/metrics` ficam fora das três, porque o Compose e o Prometheus precisam deles justamente quando o Gateway está sobrecarregado. Cada recusa é contada em `gateway_rejeicoes_total{motivo, destino}`, o que permitiu medir quem recusou em cada execução.

Complementos no mesmo serviço:

- **Timeout do cliente HTTP de 2 s** (conexão em 1 s): um destino que demora mais vira 502 `servico_indisponivel` em vez de prender a requisição (`services/gateway/app/main.py`).
- **Semáforo do tamanho do pool do httpx por destino** (PR #40): no pico com 500 alunos simultâneos do critério 1, o pool do httpx ficou com conexões presas e todo login virou 502 até reiniciar o Gateway ([critério 1](../resultados/criterio-1.md#execuções-adicionais-estresse)). Com no máximo 100 requisições dentro do httpx, ele nunca enfileira.

### Recurso: Gateway com 1 CPU

Os outros serviços Python têm 0,5 CPU e 256 MiB no `docker-compose.yml` (bulkhead na infra). **O Gateway passou a ter 1 CPU** (mesma memória) em 10/12, pelo diagnóstico do critério 2:

- Na carga do critério 1 com consultas (cerca de 248 requisições por segundo), o Gateway gastava de 1,7 a 1,9 ms de CPU por requisição e precisava de 0,43 a 0,47 CPU, quase todo o limite de 0,5. O cgroup aplica o limite a cada período de 100 ms, então ele ficava congelado em 23 a 38% dos períodos e o p99 da consulta ia a 213 a 497 ms, mesmo com a mediana em 2 a 3 ms. Com 0,5 CPU, o critério 2 passou em 0 de 6 execuções ([diagnóstico](../resultados/criterio-2.md#diagnóstico)).
- Com 1 CPU e três ajustes de código baratos achados no perfil do py-spy (`sniffio` instalado, `--no-access-log` e o JWT validado uma vez por requisição), o critério 2 passou em 14 de 16 execuções, com o Gateway congelado em 1 a 3% dos períodos ([execuções oficiais](../resultados/criterio-2.md#execuções-oficiais)).

### Quem recusa depende da capacidade

O critério 3 foi medido com o Gateway em 0,5 e em 1 CPU, e a proteção que age muda com o gargalo ([critério 3](../resultados/criterio-3.md#quem-recusou-load-shedding-ou-bulkhead)):

| Gateway | Gargalo | Quem recusou (rodada "com") | p95 das aceitas | Sucesso das aceitas com / sem proteções |
| --- | --- | --- | --- | --- |
| 0,5 CPU (04/12) | CPU do próprio Gateway, congelado em 91 a 92% dos períodos | Load shedding: 31.665 a 34.986 recusas contra 300 a 841 do bulkhead | 2,3 a 2,8 s | 100% / 28,9 a 31,5% |
| 1 CPU (10/12) | Inscrição, com 0,5 CPU | Bulkhead da Inscrição: todas as recusas (24.914 a 25.249); o load shedding não recusou nenhuma | 375 a 381 ms | 100% / 39,5 a 40,4% |

Com 1 CPU, cada proteção sozinha também atende o critério: só o bulkhead dá p95 das aceitas de 378 ms; só o load shedding, 1.386 ms, porque ele segura até 200 pedidos em voo e as aceitas esperam a fila andar.

## Alternativas consideradas

| Alternativa | Motivo do descarte |
| --- | --- |
| Rate limit antes do load shedding | Toda requisição iria ao Redis e validaria o JWT antes de ser recusada; no excesso de carga, a recusa ficaria cara justamente quando precisa ser barata |
| Bulkhead com espera (fila no semáforo) em vez de recusa imediata | A espera prende a requisição e a conexão do cliente; a recusa com `Retry-After` devolve a decisão ao aluno na hora |
| Load shedding global (contador no Redis) em vez de por processo | Mais uma ida ao Redis por requisição. Por processo, com N réplicas o limite total vira N × `MAX_EM_VOO`, o que é aceitável e está documentado no código |
| Duas réplicas do Gateway com 0,5 CPU cada | Medido no diagnóstico do critério 2: p99 de 69 a 96 ms, 3 de 3. Mantém o limite de 0,5 por container, mas exige um balanceador na porta 8000 e dobra o limite total do load shedding. Fica como evolução para escalar horizontalmente |
| Só os ajustes de código, mantendo 0,5 CPU | Passou em 3 de 3 execuções novas, mas com p99 de 99 a 167 ms, a 30 a 100 ms da meta, e dependente da carga da máquina |
| Tirar o OpenTelemetry do Gateway | Corta 23 a 30% da CPU por requisição, mas perde a entrada de todos os traces (ver [ADR-005](0005-observabilidade-opentelemetry-jaeger-prometheus.md)) |

## Consequências

**Positivas**
- Sob sobrecarga, o aluno recebe a recusa rápido (p95 de 8 a 10 ms com 1 CPU; 68 a 74 ms com 0,5 CPU) e pode tentar de novo, em vez de esperar segundos por um 502. Com 1 CPU, as proteções entregaram 17.124 a 17.458 respostas 202 por execução, contra 16.165 a 16.529 sem elas; com 0,5 CPU, 7.890 a 10.432 contra 4.578 a 5.241.
- As proteções só decidem quanta carga chega ao núcleo. Em todas as execuções do critério 3, com e sem proteções, o banco terminou com exatamente 200 matrículas e nenhuma duplicata: a correção continua sendo da transação do Vagas ([ADR-001](0001-vagas-dono-da-escrita-de-matricula.md)).
- Um destino lento não derruba os outros: com a Consulta pausada, os logins continuaram respondendo 200 (PR #41).

**Negativas**
- **Pedidos recusados.** Na rodada "com" do critério 3, 59 a 60% dos pedidos receberam 503. O critério mede o sucesso das aceitas, mas o aluno recusado precisa tentar de novo.
- **Os valores são fixos e dependem da capacidade.** Com 1 CPU, o `MAX_EM_VOO=200` não age nesta carga, porque o bulkhead recusa antes; ele volta a ser a proteção principal quando o gargalo é a CPU do Gateway. Não há ajuste automático.
- **O Gateway deixa de ter o mesmo limite dos outros serviços**, e o critério 2 ainda falhou em 2 de 16 execuções, ambas começadas com a máquina ocupada por outros projetos e com o Gateway congelado em só 2 a 3% dos períodos: a cauda que sobrou não vem do Gateway.
- **O rate limit depende do Redis** e falha aberto: com o Redis fora, não há limite por aluno, só o load shedding e o bulkhead.

## ADRs relacionados

- **ADR-001:** a transação do Vagas é a garantia contra overbooking; as proteções do Gateway só controlam quanta carga chega até ela.
- **ADR-002:** a consulta de vagas passa pelo Gateway; o p99 do critério 2 depende tanto do read model quanto da CPU do Gateway.
- **ADR-005:** o OpenTelemetry custa de 23 a 30% da CPU do Gateway, parte do motivo para ele precisar de 1 CPU.
