# Divisão de responsabilidades

> **Status:** confirmada e seguida no Projeto 03 (andamento abaixo).

A divisão é por **dono de serviço**: cada integrante é responsável por implementar, testar e documentar os serviços e padrões da sua área durante todo o projeto. Decisões que afetam mais de um serviço são discutidas em conjunto e registradas em ADR.

## Responsabilidades por integrante

| Integrante | Serviços | Padrões | Responsabilidades transversais |
| --- | --- | --- | --- |
| Daniel Victor Carneiro Brandão da Costa | Inscrição, Vagas (workers) | Queue / Competing Consumers, Idempotência | Base Acadêmica simulada; transação de matrícula ([ADR-001](adr/0001-vagas-dono-da-escrita-de-matricula.md)) |
| Davi Nasiasene Amorim | Outbox Relay, Notificação | Transactional Outbox + Retry/DLQ, Circuit Breaker | Provedor de E-mail simulado; configuração do RabbitMQ (filas, exchanges, DLQs) |
| Ian Rocha Bittencourt | Gateway, Consulta | Rate Limit + Load Shedding, Bulkhead, CQRS + Cache-Aside | Provedor de Identidade simulado; CI, observabilidade (Prometheus, Grafana, Jaeger) e testes de carga (k6) |

## Entregas do Projeto 02 (06/11/2026)

| Entrega | Responsável |
| --- | --- |
| Diagrama C4 (níveis 1 e 2) | Davi e Daniel |
| ADR-001: Vagas como único dono da escrita de matrícula | Ian (revisão: todos) |
| ADR-002: Read model próprio da Consulta | Ian (revisão: todos) |
| Stack tecnológica e padrões arquiteturais | Ian |
| Setup do ambiente (Docker Compose e CI) | Ian |
| Apresentação | Todos |

## Projeto 03 (até 11/12/2026)

O trabalho está nas issues do GitHub, uma por PR, com labels de dono (`dono:daniel`, `dono:ian`, `dono:davi`), de serviço (`servico:<nome>`) e de rodada (milestones **Rodada 1** e **Rodada 2**). As issues de uma rodada são independentes entre si: cada integrante pode rodar todas as suas ao mesmo tempo, com agentes de código, seguindo o [`AGENTS.md`](../AGENTS.md) e os [contratos](contratos.md).

| Etapa | O que entra | Depende de |
| --- | --- | --- |
| Ground truth (Daniel) | Contratos, schema SQL, topologia do RabbitMQ, Compose com todos os serviços, CI de integração, `AGENTS.md` | ADRs 001 e 002 |
| Rodada 1 | Lógica de todos os serviços e dos três simuladores | Ground truth no `main` |
| Rodada 2 | Proteções do Gateway, observabilidade, testes de carga, resiliência e ponta a ponta, resultados no README | Rodada 1 no `main` |

### Andamento

Atualizado em 06/12/2026.

| Rodada | Issue | Serviço | Dono | Status |
| --- | --- | --- | --- | --- |
| 1 | #2 | Base Acadêmica (simulador) | Daniel | Concluída (PR #24) |
| 1 | #3 | Vagas: API de abertura de turma | Daniel | Concluída (PR #25) |
| 1 | #4 | Vagas: worker da transação de matrícula | Daniel | Concluída (PR #27) |
| 1 | #5 | Inscrição | Daniel | Concluída (PR #26) |
| 1 | #6 | Provedor de E-mail (simulador) | Davi | Concluída (PR #29) |
| 1 | #7 | Outbox Relay | Davi | Concluída (PR #30) |
| 1 | #8 | Notificação | Davi | Concluída (PR #31) |
| 1 | #9 | Identidade (simulador) | Ian | Concluída (PR #20) |
| 1 | #10 | Gateway: JWT e roteamento | Ian | Concluída (PR #21) |
| 1 | #11 | Consulta: consumidor de eventos | Ian | Concluída (PR #22) |
| 1 | #12 | Consulta: API com Cache-Aside | Ian | Concluída (PR #23) |
| 2 | #13 | Gateway: rate limit, load shedding e bulkhead | Ian | Concluída (PR #41; correção do pool de conexões no PR #40) |
| 2 | #14 | Testes k6 dos critérios 2 e 3 | Ian | Pendente |
| 2 | #15 | OpenTelemetry e Jaeger | Davi | Concluída (PR #34) |
| 2 | #16 | Dashboard Grafana | Davi | Concluída (PR #35) |
| 2 | #17 | Testes de resiliência (critérios 4 e 5) | Davi | Concluída (PR #37) |
| 2 | #18 | Ponta a ponta pelo Gateway no CI | Daniel | Concluída (PR #33) |
| 2 | #19 | Critério 1 sob carga e resultados no README | Daniel | Em andamento: critérios 1, 4 e 5 consolidados no README (PRs #36 e #38); faltam os resultados da #14 (critérios 2 e 3) e o status do ADR-002 |

Com a Rodada 1 inteira no `main`, o fluxo ponta a ponta fecha: o pedido sai do Gateway, é decidido pelo Vagas worker e chega à Consulta e à Notificação pelo Outbox Relay.

## Regras de trabalho

- Toda mudança entra por **Pull Request**, revisado por pelo menos outro integrante.
- O merge só acontece com o **CI verde**.
- Decisões arquiteturais novas ou alteradas são registradas como **ADR** em `docs/adr/`.