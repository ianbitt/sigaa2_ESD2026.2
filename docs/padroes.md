# Padrões arquiteturais

O projeto implementa e testa seis padrões (o mínimo exigido é 3). Cada um está ligado a um container do [diagrama C4 nível 2](../README.md#c4-nível-2--containers), a um critério de sucesso da proposta e ao ADR que registra a decisão.

## Onde cada padrão aparece

| # | Padrão | Área | Container(s) | Problema que resolve | Critério validado | ADR |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | Queue / Competing Consumers | Escalabilidade | Fila `matriculas.pedidos` + Vagas (workers ×N) | Absorver o pico de pedidos e escalar o processamento de forma independente | 1, 4 | [001](adr/0001-vagas-dono-da-escrita-de-matricula.md) |
| 2 | Rate Limit + Load Shedding | Desempenho | Gateway (load shedding por processo; contadores do rate limit no Redis) | Proteger o núcleo contra excesso de requisições, rejeitando o excedente com 429/503 | 3 | [003](adr/0003-protecoes-do-gateway.md) |
| 3 | CQRS + Cache-Aside | Desempenho | Consulta + read model (PostgreSQL) + Redis | Separar a leitura de vagas da escrita de matrículas e responder rápido sob carga | 2 | [002](adr/0002-read-model-proprio-da-consulta.md) |
| 4 | Idempotência | Confiabilidade | Inscrição (chave no Redis) + `UNIQUE (aluno_id, turma_id)` e `evento_id` determinístico no PostgreSQL de Vagas + `versao` na Consulta + `chave_idempotencia` no e-mail | Fazer cliques repetidos, retentativas e reentregas contarem uma única vez | 1, 4, 5 | [001](adr/0001-vagas-dono-da-escrita-de-matricula.md), [004](adr/0004-mensageria-e-entrega-at-least-once.md) |
| 5 | Transactional Outbox + Retry/DLQ | Confiabilidade | Vagas + Outbox Relay + DLQs | Gravar matrícula e evento na mesma transação e garantir a entrega do evento | 4, 5 | [004](adr/0004-mensageria-e-entrega-at-least-once.md) |
| 6a | Circuit Breaker | Confiabilidade | Notificação → Provedor de E-mail | Parar de chamar o provedor quando ele falha repetidamente (abre com 3 falhas seguidas, tenta de novo após 5 s), deixando os e-mails na fila `notificacao.eventos.retry` até a recuperação | 5 | [004](adr/0004-mensageria-e-entrega-at-least-once.md) |
| 6b | Bulkhead | Confiabilidade | Gateway (até `BULKHEAD_POR_DESTINO=50` requisições por serviço de destino, com recusa imediata) + limites de CPU/memória por container | Impedir que um serviço lento ou sobrecarregado consuma os recursos dos demais (ex.: Inscrição lenta não trava a Consulta). Com o Gateway em 1 CPU, foi ele quem fez todas as recusas do critério 3 | 3 | [003](adr/0003-protecoes-do-gateway.md) |

Os critérios de sucesso estão na proposta e no [README](../README.md).

## Padrões considerados e descartados

| Padrão | Motivo |
| --- | --- |
| SAGA / Orchestration | Vaga, matrícula e outbox ficam numa única transação no serviço Vagas ([ADR-001](adr/0001-vagas-dono-da-escrita-de-matricula.md)), sem transação distribuída |
| Inbox | A idempotência dos consumidores sai do próprio dado: `versao` no read model ([ADR-002](adr/0002-read-model-proprio-da-consulta.md)), restrição `UNIQUE` e `evento_id` determinístico no Vagas, e `chave_idempotencia` no e-mail ([ADR-004](adr/0004-mensageria-e-entrega-at-least-once.md)) |
| Request Hedging | Duplicaria requisições justamente no pico, aumentando a carga |
| Service Mesh | Complexidade de infraestrutura desproporcional para sete serviços e três simuladores num único Compose; timeouts, bulkhead e retry ficaram no próprio código |
| Event Sourcing | O estado atual (vagas e matrículas) atende ao domínio; o histórico completo de eventos não é requisito |