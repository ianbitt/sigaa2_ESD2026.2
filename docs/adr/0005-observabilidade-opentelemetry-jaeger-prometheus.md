# ADR-005: Observabilidade com OpenTelemetry, Jaeger, Prometheus e Grafana, mantendo o tracing em 100%

- **Status:** Aceito em 10/12/2026. O tracing entrou em 03/12 (PR #34) e o dashboard em 03/12 (PR #35). Em 10/12, com o custo do OpenTelemetry no Gateway já medido, a equipe manteve a amostragem em 100% e deu 1 CPU ao Gateway (PR #47; ver [ADR-003](0003-protecoes-do-gateway.md)). O Jaeger ganhou limite de memória no `docker-compose.yml` no mesmo PR.
- **Data:** 06/11/2026 (ferramentas na [stack](../stack.md) do Projeto 02); 03/12/2026 (implementação, PRs #34 e #35); 10/12/2026 (custo medido e decisão de manter, PR #47)
- **Decisores:** Daniel Victor Carneiro Brandão da Costa, Davi Nasiasene Amorim, Ian Rocha Bittencourt

## Contexto

Os critérios de sucesso são medidos com o sistema inteiro sob carga, e um pedido de matrícula atravessa Gateway, Inscrição, RabbitMQ, Vagas worker, Outbox Relay, Consulta e Notificação. Para entender por que uma meta falha, a equipe precisa de três coisas: taxa, erros e duração por serviço (RED), o estado das filas e das proteções, e o caminho de um pedido individual entre os serviços. Tudo precisa rodar localmente, no mesmo Compose.

## Decisão

- **Tracing: OpenTelemetry por auto-instrumentação, exportando para o Jaeger.** Os dez processos Python (os nove serviços e o `vagas-worker`) sobem com `opentelemetry-instrument`, com os instrumentadores de FastAPI, httpx, asyncpg, redis e aio-pika onde a biblioteca existe. Exportação OTLP gRPC para o Jaeger (`jaegertracing/all-in-one`), propagação W3C (`tracecontext,baggage`) e `/health` e `/metrics` fora dos traces. O código dos serviços não foi alterado para isso (PR #34).
- **Amostragem em 100%, inclusive no Gateway.** Para a demonstração e o diagnóstico, todo pedido tem trace.
- **Métricas: Prometheus e Grafana**, não o exportador de métricas do OpenTelemetry (`OTEL_METRICS_EXPORTER=none`). Cada serviço expõe `/metrics` com o `prometheus-fastapi-instrumentator`; o Prometheus coleta os dez alvos e as métricas por fila do RabbitMQ (plugin `rabbitmq_prometheus`) a cada 5 s. O Grafana sobe com o dashboard "Matrícula Escalável — RED e Resiliência" provisionado (taxa, erros e p50/p95/p99 por serviço, Circuit Breaker da Notificação, filas e DLQs, recusas 429 e 503 do Gateway).
- **Métricas próprias onde o padrão precisa ser visto:** `gateway_rejeicoes_total{motivo, destino}`, `gateway_requisicoes_em_voo` e `gateway_rate_limit_falhas_total` no Gateway, e `notificacao_circuit_breaker_estado` na Notificação. O Gateway expõe os códigos HTTP exatos (`should_group_status_codes=False`) para separar 429 de 503.
- **Jaeger com limite de memória:** `MEMORY_MAX_TRACES=50000`, que descarta os traces mais antigos.

## Alternativas consideradas

| Alternativa | Motivo do descarte |
| --- | --- |
| Tirar o OpenTelemetry do Gateway | Medido no diagnóstico do critério 2: corta 23 a 30% da CPU por requisição do Gateway, mas o Gateway é a entrada de todos os traces. Com o Gateway em 1 CPU, o critério 2 passa sem abrir mão disso ([criterio-2.md, recomendação 4](../resultados/criterio-2.md#recomendações)) |
| Amostragem de 10% no Gateway | Medida: CPU por requisição de 1.587 a 1.910 µs contra 1.719 a 1.772 µs com 100%, sem ganho mensurável, e 0 de 3 execuções do critério 2 com 0,5 CPU ([experimento 6](../resultados/criterio-2.md#experimentos)) |
| Remover os spans `send`/`receive` do ASGI | Medido junto com os ajustes de código: com 1 CPU, −14% de CPU por requisição contra −8% só com os ajustes (uma execução cada, com variação de 5 a 10% entre execuções iguais); com 0,5 CPU, passou em 1 de 3 execuções, contra 5 de 6 só com os ajustes ([experimento 8](../resultados/criterio-2.md#experimentos)). O diagnóstico não viu ganho mensurável |
| Instrumentação manual para ter um trace único do Gateway até a Notificação | Exigiria propagar o contexto no processamento dos consumidores e gravá-lo na linha do outbox, com mudança de contrato e de schema. Ficou fora do escopo do PR #34 |
| Zipkin | Viável, com ecossistema menor ([stack](../stack.md)) |
| Datadog ou New Relic | Pagos e fora do ambiente local |

## Consequências

**Positivas**
- O diagnóstico do critério 2 foi feito com estas ferramentas: o Prometheus mostrou que a Consulta respondia com p95 abaixo de 100 ms enquanto o Gateway ficava entre 309 e 375 ms (04/12), o que apontou o Gateway, e não o read model, como gargalo ([criterio-2.md](../resultados/criterio-2.md#medição-de-0412-p95)).
- O contador `gateway_rejeicoes_total` mostrou quem recusou no critério 3 e corrigiu uma conclusão errada (PR #44): com 0,5 CPU era o load shedding, não o bulkhead; com 1 CPU, o bulkhead ([critério 3](../resultados/criterio-3.md#quem-recusou-load-shedding-ou-bulkhead)).
- Sem mudar o código dos serviços, os dez processos aparecem no Jaeger, e o contexto atravessa o RabbitMQ pelos headers AMQP do produtor ao consumidor.

**Negativas**
- **Custo de CPU.** O OpenTelemetry é de 23 a 30% da CPU do Gateway ([experimento 5](../resultados/criterio-2.md#experimentos)), espalhado em cada requisição (span do servidor, spans `send` do ASGI, span do Redis e do httpx, e a thread de exportação). É parte do motivo de o Gateway precisar de 1 CPU.
- **O trace de um pedido se divide em dois.** No teste do PR #34, o mesmo pedido gerou um trace com Gateway, Inscrição, Base Acadêmica e Vagas worker (17 spans) e outro com Outbox Relay, Consulta e Notificação (3 spans). A linha do outbox guarda só dados de negócio, sem o contexto do trace, e o relay começa um trace novo. Além disso, Vagas e Consulta processam as mensagens fora do callback instrumentado, então o span de recebimento não inclui o SQL do processamento.
- **O Jaeger guarda tudo em memória.** Sem limite, ele chegou a 1,9 GiB na carga e foi morto por falta de memória (OOMKilled); com ele morto, os serviços continuaram tentando exportar, e o Gateway ficou congelado em 92 a 99% dos períodos. Essas execuções foram descartadas ([criterio-2.md](../resultados/criterio-2.md#execuções-descartadas)). Com o limite, os traces mais antigos se perdem numa carga longa.
- O dashboard tem limitações registradas no próprio painel "Leitura e limitações das métricas".

## ADRs relacionados

- **ADR-003:** o custo do OpenTelemetry é parte da CPU que levou o Gateway a 1 CPU.
- **ADR-004:** o contexto do trace atravessa o RabbitMQ, mas não o Outbox; por isso o trace de um pedido termina no Vagas worker e outro começa no Outbox Relay.
