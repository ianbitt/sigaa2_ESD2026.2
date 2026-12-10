# Matrícula Escalável

**Sistema distribuído de inscrição em disciplinas resiliente a picos de acesso**

Relatório final do Projeto 03 · Engenharia de Sistemas Distribuídos · UFPB, período 2026.2

| | |
| --- | --- |
| Equipe | Daniel Victor Carneiro Brandão da Costa · Davi Nasiasene Amorim · Ian Rocha Bittencourt |
| Data | 11/12/2026 |
| Repositório | <https://github.com/ianbitt/sigaa2_ESD2026.2> |
| Versão do código | `main` no merge do PR #51 (`552bfba`) |

Este relatório reúne, num único documento, o que está espalhado pelo repositório: README, ADRs (`docs/adr/`), padrões (`docs/padroes.md`), stack (`docs/stack.md`), contratos (`docs/contratos.md`), divisão do trabalho (`docs/equipe.md`) e resultados medidos (`docs/resultados/criterio-1.md` a `criterio-5.md`). Todo número citado vem de um desses arquivos, indicado no texto.

## Sumário

1. Resumo
2. Problema, objetivos e critérios de sucesso
3. Arquitetura
4. Padrões arquiteturais
5. Decisões arquiteturais (ADRs)
6. Stack e justificativas
7. Trade-offs
8. Plano de testes e resultados
9. Observabilidade e diagnóstico
10. Organização do trabalho
11. Uso de IA
12. Lições aprendidas, limitações e trabalhos futuros
13. Como executar e arquivos de referência

## 1. Resumo

No início do período, milhares de alunos disputam poucas vagas no mesmo instante. Construímos um sistema de matrícula com sete serviços Python (FastAPI), três sistemas externos simulados, RabbitMQ, PostgreSQL e Redis, todos num Docker Compose, em que a entrada responde `202` e publica o pedido numa fila, workers concorrentes decidem a vaga numa única transação no PostgreSQL, um Outbox Relay publica os resultados e uma Consulta com read model próprio e Cache-Aside responde as leituras do pico. O Gateway protege o núcleo com load shedding, rate limit por aluno e bulkhead por destino. Os cinco critérios de sucesso foram atendidos e medidos com scripts versionados: com 5.000 alunos em 1 minuto disputando 200 vagas, exatamente 200 matrículas e nenhuma duplicata em todas as execuções (critério 1); p99 da consulta de vagas abaixo de 200 ms em 14 de 16 execuções, depois de um diagnóstico que localizou o gargalo no throttling de CPU do cgroup do Gateway (critério 2); 100% de sucesso das matrículas aceitas sob um pico de 600 pedidos por segundo com as proteções, contra 39,5 a 40,4% sem elas (critério 3); recuperação em 4,6 s após `SIGKILL` em Inscrição e Vagas worker, sem perdas nem duplicatas (critério 4); e 100% dos pedidos com `202` na primeira tentativa com o provedor de e-mail fora, com os 100 e-mails entregues uma única vez 1,8 s depois da recuperação (critério 5).

## 2. Problema, objetivos e critérios de sucesso

### 2.1 Problema

Sistemas monolíticos de matrícula degradam, caem ou aceitam matrículas além da capacidade (overbooking) quando todos os alunos chegam ao mesmo tempo. O objetivo do projeto é uma arquitetura distribuída que absorva o pico por meio de fila, proteja o núcleo com rate limit e load shedding e garanta que nenhuma vaga seja excedida nem duplicada, mesmo com retentativas e falhas parciais (README, seção "Problema").

### 2.2 Áreas técnicas

- **Aprofundadas:** Escalabilidade e Desempenho.
- **Complementar:** Confiabilidade (e Deployment, como bônus). Do lado de deployment, o projeto tem a esteira de CI que sobe o Compose inteiro em todo PR e o workflow noturno de carga; canary e blue-green não foram feitos (seção 12).

### 2.3 Critérios de sucesso

Os cinco critérios vêm da proposta do Projeto 01 e estão no README. A meta do critério 2 passou de p95 para p99 em 07/12/2026, por decisão da equipe (`docs/resultados/criterio-2.md`).

| # | Critério | Meta | Resultado |
| --- | --- | --- | --- |
| 1 | 5.000 usuários em 1 minuto disputando 200 vagas | zero matrículas além da capacidade e zero duplicadas | Atendido em 4 de 4 execuções oficiais e em todas as de estresse |
| 2 | Consulta de vagas sob a carga do critério 1 | p99 < 200 ms | Atendido em 14 de 16 execuções (Gateway com 1 CPU) |
| 3 | Sobrecarga, com e sem load shedding | sucesso das aceitas ≥ 95%, com comparativo | 100% com as proteções, 39,5 a 40,4% sem |
| 4 | Queda de uma instância de inscrição no pico | nada perdido ou duplicado; recuperação < 30 s | 0 perdidas, 0 duplicadas, recuperação em 4,6 s |
| 5 | Serviço de notificação fora do ar | inscrição com sucesso ≥ 95%; pendentes entregues depois | 100% de `202`; 100 e-mails entregues 1,8 s após a volta |

## 3. Arquitetura

### 3.1 C4 nível 1: contexto

O aluno consulta vagas e pede matrícula; a coordenação abre turmas. O sistema depende de três sistemas externos, simulados no projeto: o Provedor de Identidade (login e emissão do JWT), a Base Acadêmica (pré-requisitos, no papel do SIGAA) e o Provedor de E-mail.

![C4 nível 1: contexto do Sistema de Matrículas](../c4/contexto-sistema-de-matriculas.png)

*Figura 1. C4 nível 1 (`docs/c4/contexto-sistema-de-matriculas.png`, feito pela equipe no Projeto 02).*

### 3.2 C4 nível 2: containers

O diagrama abaixo é o do README, conferido contra o `docker-compose.yml`, o `docs/contratos.md` e o `infra/rabbitmq/definitions.json`. Cinza: sistemas externos simulados; tracejado: observabilidade. Toda fila de trabalho tem uma DLQ (`<fila>.dlq`, pelo exchange `matriculas.dlx`), omitida do diagrama.

```mermaid
flowchart LR
  aluno["Aluno<br/>[Pessoa]"]
  coord["Coordenação<br/>[Pessoa]"]

  subgraph sistema["Sistema de Matrículas"]
    gw["Gateway<br/>[FastAPI, 1 CPU]<br/>valida o JWT; load shedding,<br/>rate limit por aluno e bulkhead<br/>por destino (ADR-003)"]
    insc["Inscrição<br/>[FastAPI]<br/>pré-requisito e idempotência;<br/>publica o pedido e responde 202"]
    vapi["Vagas API<br/>[FastAPI]<br/>abre turmas"]
    vw["Vagas worker ×N<br/>[FastAPI + aio-pika]<br/>vaga, matrícula e outbox<br/>numa transação (ADR-001)"]
    relay["Outbox Relay<br/>[FastAPI + aio-pika]<br/>publica o outbox com confirms"]
    cons["Consulta<br/>[FastAPI]<br/>read model e Cache-Aside (ADR-002)"]
    notif["Notificação<br/>[FastAPI + aio-pika]<br/>e-mails com Circuit Breaker"]
    qped[["matriculas.pedidos<br/>[fila quorum, RabbitMQ 4]"]]
    ex{{"matriculas.eventos<br/>[exchange topic, RabbitMQ 4]"}}
    qretry[["notificacao.eventos.retry<br/>[fila quorum, RabbitMQ 4]"]]
    pg[("PostgreSQL 16<br/>db vagas: turmas, matrículas, outbox<br/>db consulta: read model")]
    redis[("Redis 7<br/>rate limit, idempotência, cache")]
  end

  subgraph externos["Sistemas externos simulados"]
    idp["Identidade<br/>emite o JWT"]
    base["Base Acadêmica<br/>elegibilidade"]
    email["Provedor de E-mail"]
  end

  subgraph obs["Observabilidade"]
    prom["Prometheus"]
    graf["Grafana"]
    jaeger["Jaeger"]
  end

  aluno -->|"login, consulta, matrícula<br/>HTTPS/JSON + JWT"| gw
  coord -->|"login, abre turmas<br/>HTTPS/JSON + JWT"| gw
  gw -->|"POST /login"| idp
  gw -->|"POST /matriculas"| insc
  gw -->|"POST /turmas"| vapi
  gw -->|"GET /turmas, GET /matriculas/{id}"| cons
  gw -->|"contador do rate limit"| redis
  insc -->|"elegibilidade (HTTP)"| base
  insc -->|"chave de idempotência"| redis
  insc -->|"pedido (AMQP, confirms)"| qped
  qped -->|"Competing Consumers"| vw
  vw -->|"transação (SQL)"| pg
  vapi -->|"turma + turma_aberta no outbox"| pg
  relay -->|"lê o outbox (SKIP LOCKED)"| pg
  relay -->|"eventos (AMQP, confirms)"| ex
  ex -->|"fila consulta.eventos"| cons
  ex -->|"fila notificacao.eventos"| notif
  cons -->|"read model (SQL)"| pg
  cons -->|"Cache-Aside"| redis
  notif -->|"POST /emails"| email
  notif <-->|"falhas temporárias"| qretry
  prom -.->|"coleta /metrics de todos os serviços,<br/>inclusive os simulados, e do RabbitMQ"| sistema
  sistema -.->|"traces OTLP de todos os serviços"| jaeger
  graf -.->|"consulta"| prom

  classDef pessoa fill:#08427b,color:#fff,stroke:#052e56
  classDef container fill:#438dd5,color:#fff,stroke:#2e6295
  classDef externo fill:#999,color:#fff,stroke:#6b6b6b
  classDef observ fill:#fff,color:#333,stroke:#999,stroke-dasharray:4 3
  class aluno,coord pessoa
  class gw,insc,vapi,vw,relay,cons,notif,qped,ex,qretry,pg,redis container
  class idp,base,email externo
  class prom,graf,jaeger observ
```

*Figura 2. C4 nível 2 do sistema construído no Projeto 03 (README, seção "C4 Nível 2 — Containers"; também em `docs/relatorio/c4-nivel2.svg`).*

Em relação à versão do Projeto 02 (`docs/c4/containers-sistema-de-matriculas.png`), o login passou a atravessar o Gateway, Vagas API e Vagas worker viraram containers separados, o Gateway ganhou o bulkhead por destino e 1 CPU, a Notificação ganhou a fila de retry, e entraram Prometheus, Grafana e Jaeger.

### 3.3 Serviços e responsabilidades

| Serviço | Responsabilidade | Dono |
| --- | --- | --- |
| Gateway | Entrada única: valida o JWT, load shedding, rate limit por aluno e bulkhead por destino (ADR-003) | Ian |
| Inscrição | Valida pré-requisito e idempotência, publica o pedido na fila e responde `202` | Daniel |
| Vagas (API e worker) | Abre turmas; os workers consomem a fila e fazem a transação de matrícula (ADR-001) | Daniel |
| Outbox Relay | Publica os eventos gravados no outbox, com publisher confirms (ADR-004) | Davi |
| Consulta | Read model de turmas e pedidos, com Cache-Aside (ADR-002) | Ian |
| Notificação | Envia confirmações e recusas por e-mail, com Circuit Breaker e fila de retry (ADR-004) | Davi |
| Identidade, Base Acadêmica, Provedor de E-mail | Sistemas externos simulados | Ian, Daniel, Davi |

Os formatos trocados entre serviços (rotas, mensagens, filas, tabelas, variáveis) estão em `docs/contratos.md`, com um JSON Schema por mensagem em `contracts/mensagens/`, o schema SQL em `infra/postgres/` e a topologia do RabbitMQ em `infra/rabbitmq/definitions.json`. Todo serviço expõe `/health` e `/metrics`.

### 3.4 Fluxo de um pedido de matrícula

A Figura 3 segue um pedido do clique ao e-mail. A ordem dos passos da Inscrição foi conferida em `services/inscricao/app/matriculas.py`; a do Gateway, no ADR-003; a do worker e do relay, nos ADRs 001 e 004.

```mermaid
sequenceDiagram
    participant A as Aluno
    participant G as Gateway
    participant I as Inscrição
    participant Q as RabbitMQ
    participant W as Vagas worker
    participant P as PostgreSQL (vagas)
    participant O as Outbox Relay
    participant C as Consulta
    participant N as Notificação
    A->>G: POST /matriculas (JWT, Idempotency-Key)
    Note over G: load shedding, JWT, rate limit (Redis), bulkhead
    G->>I: repassa o pedido
    Note over I: GET da chave no Redis, elegibilidade na Base Acadêmica, SET NX da chave (24 h)
    I->>Q: publica em matriculas.pedidos (confirms)
    I-->>A: 202 em_processamento + pedido_id
    Q->>W: entrega a um dos N workers
    W->>P: UPDATE vagas > 0, INSERT matrícula e outbox, COMMIT
    W-->>Q: ack depois do COMMIT
    O->>P: SELECT ... FOR UPDATE SKIP LOCKED
    O->>Q: publica em matriculas.eventos (confirms)
    Q->>C: consulta.eventos: aplica se a versao for maior
    Q->>N: notificacao.eventos: e-mail com chave_idempotencia
    A->>G: GET /matriculas/{pedido_id}
    G->>C: lê pedidos_leitura (em_processamento até o evento chegar)
```

*Figura 3. Jornada de um pedido. O aluno recebe `202` antes da decisão; o resultado chega pela Consulta ou por e-mail.*

Se a publicação na fila falhar ou passar de 2 s, a Inscrição apaga a chave e responde `503`, para que o aluno repita com a mesma chave sem receber o `pedido_id` de um pedido que nunca entrou na fila (ADR-004). Sem vaga, o worker não grava matrícula, mas registra `matricula_recusada` (motivo `sem_vaga`) no outbox, para que o pedido não fique "em processamento" para sempre (ADR-001).

## 4. Padrões arquiteturais

### 4.1 Padrões aplicados

O projeto implementa e testa seis padrões (o mínimo exigido é 3), cada um ligado a um container, a um critério de sucesso e a um ADR (`docs/padroes.md`).

| # | Padrão | Área | Onde | Por quê | Critério | ADR |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | Queue / Competing Consumers | Escalabilidade | Fila `matriculas.pedidos` e Vagas worker ×N | Absorver o pico e escalar o processamento independentemente da entrada | 1, 4 | 001 |
| 2 | Rate Limit + Load Shedding | Desempenho | Gateway (load shedding por processo; contadores do rate limit no Redis) | Recusar o excedente cedo, com 429/503 e `Retry-After` | 3 | 003 |
| 3 | CQRS + Cache-Aside | Desempenho | Consulta, read model no PostgreSQL e Redis | Tirar as leituras do pico do banco de escrita | 2 | 002 |
| 4 | Idempotência | Confiabilidade | Chave no Redis (Inscrição), `UNIQUE (aluno_id, turma_id)` e `evento_id` determinístico (Vagas), `versao` (Consulta), `chave_idempotencia` (e-mail) | Cliques repetidos, retentativas e reentregas contam uma vez | 1, 4, 5 | 001, 004 |
| 5 | Transactional Outbox + Retry/DLQ | Confiabilidade | Vagas, Outbox Relay e DLQs | Matrícula e evento na mesma transação, sem dupla escrita | 4, 5 | 004 |
| 6a | Circuit Breaker | Confiabilidade | Notificação → Provedor de E-mail | Parar de chamar um provedor que falha (abre com 3 falhas, reavalia em 5 s) | 5 | 004 |
| 6b | Bulkhead | Confiabilidade | Gateway (50 requisições por destino) e limites de CPU/memória por container | Um destino lento não consome a capacidade dos outros | 3 | 003 |

### 4.2 Padrões considerados e descartados

| Padrão | Motivo do descarte |
| --- | --- |
| SAGA / Orchestration | Vaga, matrícula e outbox ficam numa única transação no Vagas (ADR-001), sem transação distribuída nem compensação |
| Inbox | A idempotência dos consumidores sai do próprio dado: `versao`, `UNIQUE`, `evento_id` determinístico e `chave_idempotencia` |
| Request Hedging | Duplicaria requisições justamente no pico, aumentando a carga |
| Service Mesh | Complexidade desproporcional para sete serviços e três simuladores num único Compose; timeouts, bulkhead e retry ficaram no código |
| Event Sourcing | O estado atual (vagas e matrículas) atende ao domínio; o histórico completo de eventos não é requisito |

## 5. Decisões arquiteturais (ADRs)

Os cinco ADRs estão em `docs/adr/` e foram todos aceitos depois de validados por um teste. Os dois primeiros vieram do Projeto 02; os três últimos registram decisões tomadas e medidas no Projeto 03.

### ADR-001: Vagas como único dono da escrita de matrícula

`docs/adr/0001-vagas-dono-da-escrita-de-matricula.md` · Aceito em 03/12/2026 pelo teste do critério 1.

- **Contexto.** Uma matrícula envolve três escritas: descontar a vaga se houver, gravar a matrícula e gravar o evento para a Notificação. Em bancos de serviços diferentes, uma falha entre elas causa vaga perdida ou overbooking, e corrigir isso exigiria uma SAGA.
- **Decisão.** As três escritas ficam no serviço Vagas, numa única transação: `UPDATE turmas SET vagas = vagas - 1, versao = versao + 1 WHERE id = :turma_id AND vagas > 0`, `INSERT` em `matriculas` com `UNIQUE (aluno_id, turma_id)` e `INSERT` no `outbox`. A Inscrição só publica o pedido e responde `202`. A mensagem recebe `ack` depois do `COMMIT`; numa reentrega, a violação do `UNIQUE` é tratada como "já processado". O evento leva o valor absoluto `vagas_restantes` e a `versao`, não um "menos um".
- **Alternativas.** SAGA com bancos próprios; fundir Inscrição e Vagas; contador no Redis (`DECR`), que recria a dupla escrita; `SELECT ... FOR UPDATE`, que segura o lock por mais tempo; uma fila por turma com consumidor único, guardada como evolução.
- **Consequências.** Zero overbooking garantido pelo banco; resposta assíncrona; a turma disputada vira linha quente; o banco de Vagas é ponto único de falha (replicação fora do escopo); a ordem de chegada é aproximada, não estrita.

### ADR-002: Read model próprio da Consulta (CQRS + Cache-Aside)

`docs/adr/0002-read-model-proprio-da-consulta.md` · Aceito em 06/12/2026; confirmado em p99 em 07/12.

- **Contexto.** No pico, a consulta de vagas recebe muito mais requisições que a matrícula, e a meta é p99 abaixo de 200 ms sem disputar o banco crítico de escrita.
- **Decisão.** A Consulta tem um database `consulta` próprio (mesma instância do PostgreSQL, usuário separado) com `turmas_leitura` e `pedidos_leitura`, atualizado pelos eventos do outbox. Só aplica um evento se a `versao` for maior que a guardada, o que absorve repetidos e fora de ordem. Cache-Aside no Redis com TTL curto, invalidação ao aplicar evento e proteção contra *cache stampede* (lock com `SET NX`, TTL com jitter e aquecimento).
- **Alternativas.** Ler direto do banco de Vagas (acoplamento e carga no banco crítico); réplica de leitura (mantém o acoplamento ao schema); Redis como único read model (um reinício exige reconstruir tudo).
- **Consequências.** Consulta e Vagas evoluem separados; consistência eventual (a consulta pode mostrar por instantes uma vaga já ocupada, sem causar overbooking); mais código; separação lógica, não física, dos databases.

### ADR-003: Proteções do Gateway e Gateway com 1 CPU

`docs/adr/0003-protecoes-do-gateway.md` · Aceito em 10/12/2026.

- **Contexto.** Três problemas distintos: excesso total de carga no próprio Gateway; um aluno ou script repetindo requisições; um destino lento prendendo as requisições dos outros. O critério 2 mede a latência através do Gateway, então o recurso dele entra na mesma decisão.
- **Decisão.** Um middleware ASGI aplica, nesta ordem: load shedding (`MAX_EM_VOO=200` requisições em voo, `503`), que é o mais barato e vem antes de validar o JWT; rate limit por aluno no Redis (`RATE_LIMIT_POR_SEGUNDO=5`, `429`), depois da validação do token e falhando aberto com timeout de 0,2 s; bulkhead por destino (`BULKHEAD_POR_DESTINO=50`, `503` imediato, sem espera). Complementos: timeout de 2 s no cliente HTTP e semáforo do tamanho do pool do httpx (PR #40). O Gateway passou de 0,5 para 1 CPU (PR #47).
- **Alternativas.** Rate limit antes do load shedding (recusa cara no excesso); bulkhead com espera; load shedding global no Redis; duas réplicas de 0,5 CPU (passou, p99 de 69 a 96 ms, mas exige balanceador); só os ajustes de código com 0,5 CPU (passou com pouca folga); tirar o OpenTelemetry do Gateway.
- **Consequências.** Recusa rápida (p95 de 8 a 10 ms com 1 CPU) e 100% de sucesso das aceitas sob sobrecarga; 59 a 60% dos pedidos recusados no pico de 600 por segundo; valores fixos que dependem da capacidade; o Gateway deixa de ter o mesmo limite dos outros serviços.

### ADR-004: Mensageria com RabbitMQ e entrega at-least-once

`docs/adr/0004-mensageria-e-entrega-at-least-once.md` · Aceito em 03/12/2026 pelos ensaios dos critérios 4 e 5.

- **Contexto.** Entrega "exatamente uma vez" não existe entre sistemas que podem cair entre o efeito e a confirmação. A escolha é perder mensagens ou repeti-las e tornar quem consome tolerante à repetição.
- **Decisão.** At-least-once em todo o caminho, com todo consumidor idempotente. RabbitMQ 4 com filas quorum, `x-delivery-limit: 5` e DLQ por fila; topologia inteira em `infra/rabbitmq/definitions.json` (nenhum serviço declara filas); publisher confirms e ack manual. Transactional Outbox no Vagas; o relay lê com `FOR UPDATE SKIP LOCKED` e grava `publicado_em` na mesma transação. Falha permanente vai direto à DLQ; falha temporária tem até 5 tentativas no próprio processo. A Notificação tem Circuit Breaker e uma fila de retry persistente, sem TTL.
- **Por que não `nack(requeue=True)`.** No teste do contrato (PR #1), no RabbitMQ 4.4, `requeue=True` não contou para o `x-delivery-limit`: uma mensagem com defeito giraria para sempre.
- **Alternativas.** Kafka (log com partições, otimizado para replay, que não é requisito); Redis Streams; publicar direto da transação (dupla escrita); Inbox; retry por fila de atraso com TTL; enviar o e-mail dentro da transação de matrícula.
- **Consequências.** Nada se perdeu nem duplicou nos ensaios de queda; duplicatas passam a ser normais e cada consumidor novo precisa tratá-las; mais peças (outbox, relay, sete filas); DLQ sem consumo automático; o trace de um pedido se divide no outbox.

### ADR-005: Observabilidade com OpenTelemetry, Jaeger, Prometheus e Grafana

`docs/adr/0005-observabilidade-opentelemetry-jaeger-prometheus.md` · Aceito em 10/12/2026.

- **Contexto.** Um pedido atravessa sete serviços e o broker; para entender por que uma meta falha, a equipe precisa de RED por serviço, do estado das filas e das proteções e do caminho de um pedido individual, tudo localmente.
- **Decisão.** Auto-instrumentação OpenTelemetry nos dez processos Python, exportando para o Jaeger por OTLP gRPC, com amostragem em 100%, inclusive no Gateway; métricas com Prometheus (a cada 5 s, incluindo o RabbitMQ) e dashboard Grafana provisionado; métricas próprias (`gateway_rejeicoes_total{motivo, destino}`, `gateway_requisicoes_em_voo`, `gateway_rate_limit_falhas_total`, `notificacao_circuit_breaker_estado`); Jaeger limitado a 50.000 traces.
- **Alternativas.** Tirar o OpenTelemetry do Gateway (−23 a −30% de CPU, mas perde a entrada de todos os traces); amostragem de 10% (sem ganho mensurável); remover os spans `send`/`receive` do ASGI (sem ganho claro); instrumentação manual para um trace único (mudança de contrato); Zipkin; Datadog ou New Relic (pagos).
- **Consequências.** As ferramentas fizeram o diagnóstico do critério 2 e corrigiram uma conclusão errada do critério 3; o custo é de 23 a 30% da CPU do Gateway; o trace de um pedido se divide em dois no outbox; o Jaeger sem limite chegou a 1,9 GiB e foi morto por falta de memória.

## 6. Stack e justificativas

Uma única linguagem em todos os serviços, escolhida pela familiaridade da equipe, e só ferramentas de código aberto que rodam localmente (`docs/stack.md`).

| Camada | Tecnologia | Por quê | Descartadas |
| --- | --- | --- | --- |
| Linguagem e framework | Python 3.12 + FastAPI | A equipe domina Python; FastAPI é assíncrono e gera OpenAPI | TypeScript/Fastify, Java/Spring, Go |
| Mensageria | RabbitMQ 4 | Fila de trabalho com ack por mensagem, reentrega quando um worker cai e dead-letter nativo | Kafka, Redis Streams |
| Banco de dados | PostgreSQL 16 | ACID, `UPDATE` condicional atômico e `UNIQUE`: a base da garantia contra overbooking | MongoDB, MySQL |
| Cache e estado efêmero | Redis 7 | `INCR`, `SET NX` e TTL por chave: rate limit, idempotência e cache | Memcached, cache em processo |
| Autenticação | JWT HS256 (PyJWT) | Validação local, sem rede, mais barata que RS256 | Keycloak, RS256 |
| Ambiente | Docker Compose | O mesmo ambiente na máquina de todos e no CI, com healthchecks | Kubernetes/Minikube |
| CI | GitHub Actions | Integrado ao repositório e aos PRs | GitLab CI, Jenkins |
| Carga | k6 | Muita carga de uma máquina; limiares (p99, taxa) no próprio script | Locust, JMeter |
| Métricas | Prometheus + Grafana | Padrão aberto; `/metrics` com uma biblioteca | Datadog, New Relic |
| Tracing | OpenTelemetry + Jaeger | Padrão aberto de instrumentação; visualização local | Zipkin |
| Qualidade | Ruff + pytest | Ruff substitui flake8, isort e black | flake8 + isort + black |

Como o GIL limita cada processo Python a um núcleo, a escala vem de mais processos ou containers (`--scale vagas-worker=4`); o Gateway roda um único processo uvicorn, o que pesou na decisão de dar 1 CPU a ele.

## 7. Trade-offs

Cada decisão trocou alguma coisa por outra. A tabela resume o que ganhamos, o que pagamos e onde está a medição ou a mitigação (README, seção "Trade-offs").

| Decisão | O que ganhamos | O que pagamos | Medição ou mitigação |
| --- | --- | --- | --- |
| Matrícula assíncrona: `202` e fila (ADR-001) | A entrada absorve o pico: p99 do `POST /matriculas` de 30 a 35 ms com 5.000 alunos em 1 minuto | O resultado chega depois (consistência eventual) | `GET /matriculas/{pedido_id}` devolve `em_processamento`; uma decisão no outbox para cada um dos 5.000 pedidos aceitos (critério 1) |
| Vagas como único dono da escrita, `UPDATE ... WHERE vagas > 0` e `UNIQUE` (ADR-001) | Zero overbooking e duplicata garantidos pelo banco, sem SAGA | Linha quente; ordem aproximada; banco de Vagas como ponto único de falha | Com 5.000 pedidos represados e 4 workers ligados de uma vez, a fila esvaziou em 6 s com 200 matrículas |
| Read model próprio com Cache-Aside (ADR-002) | Consulta chamada direto com p99 de 7 a 14 ms | Staleness por instantes; mais código | `versao` descarta repetidos; quem decide a vaga é a transação. O atraso do read model não foi medido diretamente |
| Load shedding e bulkhead recusam cedo (ADR-003) | 100% de sucesso das aceitas, contra 39,5 a 40,4%; p99 das aceitas de 465 a 481 ms em vez de 3,0 s | 59 a 60% dos pedidos recusados no pico; o aluno tenta de novo | Recusa em 8 a 10 ms (p95); repetir com a mesma `Idempotency-Key` é seguro |
| Rate limit por aluno no Redis, falhando aberto (ADR-003) | Um aluno não ocupa a capacidade dos outros, entre réplicas | Uma ida ao Redis por requisição; sem limite por aluno com o Redis fora | Timeout de 0,2 s; falhas contadas em `gateway_rate_limit_falhas_total` |
| Gateway com 1 CPU, os outros com 0,5 (ADR-003) | Critério 2 de 0 de 6 para 14 de 16; congelado em 1 a 3% dos períodos, contra 23 a 38% | O dobro do recurso, numa réplica só | `cpu.stat` do cgroup em cada execução; duas réplicas de 0,5 também passaram, mas pedem balanceador |
| At-least-once com consumidores idempotentes (ADR-004) | Nada perdido nas quedas: recuperação em 4,6 s; evento pendente na Consulta 3,3 s após a volta do broker | Duplicatas normais; mais peças (outbox, relay, sete filas) | Testes de integração de reentrega em cada consumidor e ensaios de queda |
| Retry no processo e DLQ por `nack(requeue=False)` (ADR-004) | Mensagem com defeito não gira para sempre no RabbitMQ 4 | Falha temporária longa vai para a DLQ, que exige investigação manual | Comportamento do `requeue=True` verificado no RabbitMQ 4.4 (PR #1) |
| Circuit Breaker e fila de retry na Notificação (ADR-004) | A matrícula não depende do e-mail: 100% de `202` com o provedor fora | E-mail atrasa até a recuperação; mais uma fila | 100 e-mails entregues uma vez, 1,8 s após a recuperação |
| OpenTelemetry em 100% (ADR-005) | Todo pedido tem trace, sem mudar o código dos serviços | 23 a 30% da CPU do Gateway; trace dividido no outbox; Jaeger em memória | Gateway com 1 CPU; Jaeger limitado a 50.000 traces |

## 8. Plano de testes e resultados

### 8.1 Plano de testes

| Tipo | O que valida | Onde e como roda |
| --- | --- | --- |
| Lint e formatação | Ruff em todo o repositório | CI, job `lint` |
| Unidade | Regras de cada serviço, sem infraestrutura | CI, job `test`, matriz com os nove serviços (`pytest -m "not integracao"`) |
| Integração | Transação do Vagas, Outbox, retry e DLQ, cache, com PostgreSQL, Redis e RabbitMQ reais | CI, job `integracao`, matriz com os nove serviços (`pytest -m integracao`) |
| Concorrência | 500 pedidos para 200 vagas com 4 consumidores, sem overbooking | Teste de integração do Vagas |
| Ponta a ponta | Fluxo completo pelo Gateway com todos os serviços reais (5 testes em `tests/e2e/test_fluxo_completo.py`) | CI, job `compose`: sobe o Compose inteiro e roda `pytest tests/e2e` |
| Carga (critérios 1 a 3) | Overbooking, p99 da consulta, sobrecarga com e sem proteções | k6 em `tests/carga/`; `carga.yml` roda os critérios 2 e 3 toda noite |
| Resiliência (critérios 4 e 5) | Queda de Inscrição, Vagas worker, RabbitMQ e provedor de e-mail | `tests/resiliencia/executar.py`, fora do CI porque derruba containers |

Os nove serviços somam 186 funções de teste (contagem de `def test_` em `services/*/tests`). O teste de concorrência do Vagas (500 pedidos, 200 vagas, 4 consumidores) deu exatamente 200 matrículas e `vagas = 0` em 10 de 10 repetições; para conferir que ele pega corrida, o `UPDATE` condicional foi trocado por leitura seguida de escrita, e o teste falhou, com 66 vagas sobrando para 200 confirmações (PR #27). Os cinco testes de ponta a ponta cobrem a turma aberta aparecendo em `GET /turmas`, a matrícula confirmada com e-mail, a turma lotada recusando com `sem_vaga`, o aluno inelegível recebendo `422` e a separação de papéis entre aluno e coordenação.

**Ambiente das medições de carga.** Apple M4 Pro (14 núcleos, 48 GiB), Docker Desktop (Engine 28.3.0) com VM de 14 CPUs e 19,5 GiB; Gateway com 1 CPU e 256 MiB desde 10/12 (antes, 0,5 CPU), os outros serviços Python com 0,5 CPU e 256 MiB; `--scale vagas-worker=4`; k6 v2.4.0 na rede do Compose. As medições de 04/12 usaram uma Apple M4 com 16 GiB e VM de 10 CPUs. A máquina não era dedicada: a carga média do macOS foi registrada em cada execução dos critérios 2 e 3 de 10/12, e cada uma só começou com ela abaixo de 10.

### 8.2 Critério 1: zero overbooking e zero duplicata

Fonte: `docs/resultados/criterio-1.md`. O k6 manda 5.000 alunos distintos em 1 minuto (cerca de 83 por segundo, cada um com login e pedido) contra uma turma de 200 vagas, pelo Gateway. O veredito não vem do k6, mas do SQL `tests/carga/verificar_criterio1.sql`, rodado depois que a fila esvazia.

| Execução | `202` | p99 `POST /matriculas` | Matrículas | Duplicatas | `vagas` | Recusas `sem_vaga` | Decisões no outbox | Veredito |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 (03/12) | 5.000 | 35,47 ms | 200 | 0 | 0 | 4.800 | 5.000 | APROVADO |
| 2 (03/12) | 5.000 | 30,15 ms | 200 | 0 | 0 | 4.800 | 5.000 | APROVADO |
| 3 (03/12) | 5.000 | 30,09 ms | 200 | 0 | 0 | 4.800 | 5.000 | APROVADO |
| 4 (03/12) | 5.000 | 30,40 ms | 200 | 0 | 0 | 4.800 | 5.000 | APROVADO |
| Com as proteções (06/12) | 5.000 | n/d (p95 59,6 ms) | 200 | 0 | 0 | 4.800 | 5.000 | APROVADO |
| Gateway com 1 CPU (10/12) | 5.000 | 59,8 ms | 200 | 0 | 0 | 4.800 | 5.000 | APROVADO |

Cada execução oficial fez 10.002 requisições com 0% de falhas, e a fila estava vazia até 1 s depois do fim do k6. Três variações de estresse deram o mesmo resultado no banco: pico com 100 alunos simultâneos (3 execuções, p95 de 732 a 794 ms), fila represada (5.000 pedidos acumulados com os workers parados; ligados de uma vez, esvaziaram a fila em 6 s) e pico com 500 alunos simultâneos, que saturou o Gateway de então (0,5 CPU, sem proteções): só 1.617 pedidos aceitos, mas ainda 200 matrículas, nenhuma duplicata e 1.617 decisões no outbox. Esse último cenário revelou um defeito no pool de conexões do Gateway, corrigido no PR #40.

### 8.3 Critério 2: p99 da consulta de vagas abaixo de 200 ms

Fonte: `docs/resultados/criterio-2.md`. Dois cenários simultâneos de 5.000 alunos em 1 minuto: `pedidos` (`POST /matriculas`, a carga do critério 1) e `consultas` (`GET /turmas` e `GET /turmas/{turma_id}`), cerca de 248 requisições por segundo pelo Gateway. O k6 falha se o p99 de uma rota de consulta passar de 200 ms ou se menos de 99% das consultas tiverem `200`.

| Configuração | Execuções que passaram | p99 `GET /turmas/{turma_id}` | p99 `GET /turmas` | Gateway congelado |
| --- | --- | --- | --- | --- |
| Gateway 0,5 CPU, sem ajustes (07/12, máquina livre) | 0 de 3 | 213 a 497 ms | 256 a 492 ms | 23 a 38% |
| Gateway 0,5 CPU, sem ajustes (07/12, máquina ocupada) | 0 de 3 | 2.247 a 2.607 ms | 2.109 a 2.535 ms | 97 a 98% |
| **Gateway 1 CPU + ajustes (oficial, 10/12)** | **14 de 16** | 10 a 140 ms nas aprovadas | 25 a 199,8 ms nas aprovadas | 1 a 3% |
| Só os ajustes, Gateway 0,5 CPU (10/12) | 3 de 3 | 99 a 164 ms | 119 a 167 ms | 8 a 10% |
| Consulta chamada direto, sem o Gateway (07/12) | 4 de 5 | 7 a 14 ms (uma: 495) | 43 a 67 ms (uma: 1.195) | Consulta: 4 a 11% |

Nas execuções oficiais aprovadas, a mediana de `GET /turmas/{turma_id}` ficou entre 1,6 e 2,5 ms. As duas falhas (execuções 1 e 13, p99 de 239 a 468 ms) começaram com a carga média do macOS em 9,6 e 9,7; as 8 execuções que começaram abaixo de 9 passaram todas, e das 8 que começaram entre 9 e 10, passaram 6. Nas duas falhas, o Gateway continuou quase sem throttling (2 a 3% dos períodos), então a cauda não veio dele; na execução 13, a Consulta, com 0,5 CPU, ficou congelada em 11% dos períodos, contra 5 a 6% nas que passaram. É uma inferência por correlação, registrada como tal no arquivo de resultados. O diagnóstico completo está na seção 9.

### 8.4 Critério 3: sobrecarga com e sem load shedding

Fonte: `docs/resultados/criterio-3.md`. A taxa sobe de 50 a 600 pedidos por segundo em 20 s e fica em 600 por 1 minuto, cada pedido de um aluno diferente. Recusa com `503` ou `429` conta como recusada; qualquer outra resposta, ou nenhuma em 10 s, conta como aceita; aceita com `202` é sucesso. Na rodada "sem", load shedding e bulkhead ficam desligados.

| Execução (10/12) | Rodada | Enviados | Recusados (503) | Aceitos | Sucesso das aceitas | p50 / p95 / p99 das aceitas | Gateway congelado |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | com | 42.499 | 25.259 | 17.240 | **100%** | 207 / 377 / 469 ms | 2% |
| 1 | sem | 40.874 | 0 | 40.874 | **39,7%** | 2,17 / 2,81 / 3,01 s | 25% |
| 2 | com | 42.500 | 25.042 | 17.458 | **100%** | 200 / 375 / 465 ms | 2% |
| 2 | sem | 40.966 | 0 | 40.966 | **39,5%** | 2,17 / 2,80 / 3,00 s | 23% |
| 3 | com | 42.499 | 25.375 | 17.124 | **100%** | 206 / 381 / 481 ms | 2% |
| 3 | sem | 40.926 | 0 | 40.926 | **40,4%** | 2,16 / 2,79 / 3,00 s | 21% |

Na rodada "sem", 24.397 a 24.801 pedidos por execução receberam `502` depois de 2 s esperando a Inscrição (o timeout do cliente HTTP do Gateway). Mesmo contando só as respostas `202`, as proteções entregaram mais: 17.124 a 17.458 por execução, contra 16.165 a 16.529. Em todas as execuções, com e sem proteções, o banco terminou com exatamente 200 matrículas e nenhuma duplicata. Medido também em 04/12, com o Gateway em 0,5 CPU: 100% com as proteções, contra 28,9 a 31,5% sem elas.

**Quem recusou.** O contador `gateway_rejeicoes_total` mostrou que, com 1 CPU, todas as recusas foram do bulkhead da Inscrição (24.914 a 25.249 por execução) e o load shedding não recusou nenhuma; com 0,5 CPU, em 04/12, era o contrário (31.665 a 34.986 recusas do load shedding contra 300 a 841 do bulkhead). Com 1 CPU, cada proteção sozinha também atende o critério: só o bulkhead dá p95 das aceitas de 378 ms; só o load shedding, 1.386 ms, porque ele segura até 200 pedidos em voo e as aceitas esperam a fila andar, perto do que a lei de Little prevê (200 em voo ÷ cerca de 200 respostas por segundo ≈ 1 s).

### 8.5 Critério 4: queda de instância no pico

Fonte: `docs/resultados/criterio-4.md`. Execução de 03/12/2026 (código `2bda97d`), 100 pedidos com concorrência 10, uma instância de cada serviço, 0,5 CPU por processo Python. O roteiro `tests/resiliencia/executar.py` segura a carga ao atingir um terço dos envios, executa `docker compose kill -s SIGKILL inscricao vagas-worker`, libera o resto com os processos parados, espera 2 s e executa `start`. Toda retentativa mantém a mesma `Idempotency-Key`.

| Cenário | Verificação | Resultado |
| --- | --- | --- |
| Inscrição e Vagas worker | Pedidos finalmente aceitos | 100 de 100 |
| | Respostas transitórias durante a queda | 80 × `502` |
| | Recuperação até o primeiro novo commit (inclui a pausa de 2 s) | 4,57 s (meta: < 30 s) |
| | Matrículas gravadas / confirmações no read model | 100 / 100 |
| | Perdidas / duplicadas | 0 / 0 |
| RabbitMQ parado | Respostas transitórias | 141 × `503` |
| | Evento sentinela pendente no outbox com o broker parado | 1 |
| | Sentinela no read model após `start rabbitmq` | 3,25 s, sem reiniciar relay nem consumidores |
| | Perdidas / duplicadas | 0 / 0 |

A recuperação medida inclui reiniciar os containers explicitamente; o ensaio não afirma que o Compose reinicia sozinho um container morto pelo operador.

### 8.6 Critério 5: notificação fora do ar

Fonte: `docs/resultados/criterio-5.md`. Mesma execução e mesmo ambiente do critério 4. O provedor de e-mail fica em modo `fora` durante toda a carga; depois, a Notificação é reiniciada para exercitar a persistência, e só então o provedor volta. Nenhum pedido novo é enviado para disparar o reenvio.

| Verificação | Resultado |
| --- | --- |
| `202` na primeira tentativa | 100 de 100 (100%, meta ≥ 95%) |
| Matrículas confirmadas com o provedor fora | 100 |
| E-mails recebidos antes da recuperação | 0 |
| Matrículas perdidas / duplicadas | 0 / 0 |
| E-mails únicos após a recuperação | 100 |
| Tempo até a entrega dos e-mails | 1,78 s |
| Eventos próprios pendentes ao final | 0 |

### 8.7 Ressalvas

- **Uma máquina compartilhada.** O k6 roda na mesma máquina que o sistema, e outros projetos usavam a mesma VM do Docker. Os números servem para comparar configurações, não como valores absolutos de produção.
- **Critério 2 depende da carga do host.** As duas falhas oficiais começaram com a carga média do macOS entre 9,5 e 10; numa máquina dedicada, a expectativa é passar em todas, mas isso não foi medido.
- **Critérios 4 e 5 em escala menor.** Os ensaios usaram 100 pedidos com concorrência 10, não a carga de 5.000 alunos, e o critério 5 usa capacidade igual ao total de pedidos para isolar a falha do e-mail.
- **Poucas execuções por configuração.** De três a seis por configuração nos experimentos; perto do limite de CPU, a variação entre execuções iguais é grande (p99 de 99 a 881 ms no experimento sem OpenTelemetry).

## 9. Observabilidade e diagnóstico

### 9.1 O que a observabilidade entrega

Todos os serviços, inclusive os simulados, expõem `/metrics`, coletados pelo Prometheus a cada 5 s junto com as métricas por fila do RabbitMQ. O Grafana sobe com o dashboard "Matrícula Escalável — RED e Resiliência" (taxa, erros e p50/p95/p99 por serviço, estado do Circuit Breaker, filas e DLQs, recusas 429 e 503 do Gateway). O Jaeger recebe os traces dos dez processos Python, e o contexto atravessa o RabbitMQ pelos headers AMQP (ADR-005).

![Trace de um POST /matriculas no Jaeger](img/jaeger.png)

*Figura 4. Captura do Jaeger: trace de um `POST /matriculas` atravessando Gateway (com o `INCRBY EXPIRE` do rate limit), Inscrição e Base Acadêmica (captura dos slides do Projeto 03, `docs/slides/projeto03/jaeger.png`).*

Uma limitação apareceu ao usar: o trace de um pedido se divide em dois. No teste do PR #34, um trace cobriu Gateway, Inscrição, Base Acadêmica e Vagas worker (17 spans), e outro, Outbox Relay, Consulta e Notificação (3 spans), porque a linha do outbox guarda só dados de negócio e o relay começa um trace novo.

### 9.2 Diagnóstico do critério 2: o gargalo era o throttling do cgroup

Este foi o problema mais difícil do projeto e o que mais ensinou (`docs/resultados/criterio-2.md`, seções "Diagnóstico" e "Causa raiz"). Com o Gateway em 0,5 CPU, o critério 2 falhava em todas as execuções, mas a mediana era de 2 a 3 ms: só a cauda estourava.

**Primeira pista: a Consulta não era o gargalo.** Em 04/12, o Prometheus mostrou a Consulta respondendo com p95 abaixo de 100 ms enquanto o Gateway ficava entre 309 e 375 ms. Chamada direto, sem o Gateway, a Consulta teve p99 de 7 a 14 ms. A hipótese de que o atraso vinha da fila de eventos da Consulta foi descartada pelas métricas.

**Segunda pista: a CPU média engana.** O Gateway usava 0,43 a 0,47 CPU em média, abaixo do limite de 0,5. Mas o cgroup aplica a cota a cada período de 100 ms: quando um período junta mais de 50 ms de trabalho, o processo fica parado até o próximo, e tudo o que está em voo espera junto. O `nr_throttled` / `nr_periods` do `cpu.stat`, lido antes e depois de cada execução, mostrou o Gateway congelado em 23 a 38% dos períodos.

```mermaid
flowchart TD
    A["~248 req/s pelo Gateway"] --> B["1,7 a 1,9 ms de CPU por requisição<br/>(OpenTelemetry 23 a 30%, proxy httpx, JWT 2x, sniffio, log)"]
    B --> C["0,43 a 0,47 CPU necessária<br/>limite do contrato: 0,5"]
    C --> D["throttling em 23 a 38% dos períodos de 100 ms"]
    D --> E["requisições esperam o próximo período<br/>p99 213 a 497 ms"]
    M["outros processos na máquina<br/>+20% de CPU por requisição"] --> C
    C -->|"acima de 0,5"| F["fila cresce até MAX_EM_VOO<br/>p99 > 2 s e 503"]
```

*Figura 5. Causa raiz da cauda do critério 2 com o Gateway em 0,5 CPU (`docs/resultados/criterio-2.md`).*

**Terceira pista: para onde vai a CPU.** Um perfil com o py-spy, rodando num container à parte que compartilha o namespace de processos do Gateway (para não gastar a cota dele), mostrou: proxy httpx 30% das amostras, laço de eventos 14%, um `import sniffio` que falhava a cada operação do httpcore 5,8%, PyJWT 5,7% (o token era validado duas vezes por requisição), thread de exportação do OpenTelemetry 4,5%, rate limit no Redis 4,1% e log de acesso do uvicorn 3,2%.

**Experimentos.** Cada configuração mudou uma coisa em relação ao contrato de então (3 a 6 execuções cada, 07/12):

| Configuração (Gateway) | Passou | p99 `GET /turmas/{turma_id}` | CPU por requisição | Congelado |
| --- | --- | --- | --- | --- |
| Contrato: 0,5 CPU (máquina livre) | 0 de 3 | 213 a 497 ms | 1.719 a 1.772 µs | 23 a 38% |
| 1 CPU | 3 de 3 | 20 a 32 ms | 1.856 a 1.921 µs | 1,6% |
| Duas réplicas de 0,5 CPU | 3 de 3 | 69 a 96 ms | 1.895 a 1.906 µs | 5% |
| Sem OpenTelemetry, 0,5 CPU | 3 de 6 | 99 a 881 ms | 1.369 a 1.681 µs | 9 a 32% |
| Amostragem de 10%, 0,5 CPU | 0 de 3 | 195 a 381 ms | 1.587 a 1.910 µs | 15 a 51% |
| Três ajustes de código, 0,5 CPU | 5 de 6 | 99 a 194 ms | 1.417 a 1.586 µs | 8 a 14% |
| Ajustes e sem OpenTelemetry, 0,5 CPU | 5 de 6 | 9 a 10 ms (uma: 306) | 964 a 1.205 µs | 4 a 10% |

Medida com o Gateway em 1 CPU, sem o ruído do throttling, a CPU por requisição caiu 8% com os ajustes, 23% sem o OpenTelemetry e 40% com os dois.

**Decisão (PR #47, 10/12).** A equipe deu 1 CPU ao Gateway e adotou os três ajustes baratos (`sniffio` instalado, `--no-access-log` e o JWT validado uma vez por requisição), mantendo o OpenTelemetry em 100%. Resultado: 14 de 16 execuções, com o Gateway congelado em 1 a 3% dos períodos. Separando os efeitos, só os ajustes com 0,5 CPU passaram em 3 de 3 execuções novas, mas a 30 a 100 ms da meta; só 1 CPU passou em 3 de 3. Também foi verificado que a falha da primeira execução não era aquecimento do processo: o Gateway foi recriado antes da 7ª, que passou.

**Execuções descartadas, e por quê.** As primeiras execuções de 04/12 rodaram com o Jaeger guardando tudo em memória (chegou a 1,9 GiB) e, numa delas, com o Jaeger morto por falta de memória no meio da carga; os serviços continuaram tentando exportar e o Gateway ficou congelado em 92 a 99% dos períodos. Essas execuções ficaram fora das tabelas, e o Jaeger passou a guardar no máximo 50.000 traces.

## 10. Organização do trabalho

**Divisão por dono de serviço** (`docs/equipe.md`). Daniel ficou com Inscrição, Vagas e a Base Acadêmica simulada; Davi, com Outbox Relay, Notificação, o Provedor de E-mail simulado e a configuração do RabbitMQ; Ian, com Gateway, Consulta, a Identidade simulada, CI, observabilidade e testes de carga. Decisões que afetam mais de um serviço viraram ADR.

**Contratos primeiro.** O PR #1 (Daniel, 30/11) fixou rotas, mensagens (com JSON Schema), filas, schema SQL, variáveis, o Compose com todos os serviços e o `AGENTS.md` antes de qualquer lógica. Mudar um contrato é um PR próprio, revisado pelos três. Foi nesse PR, subindo o Compose, que se descobriu o comportamento do `nack(requeue=True)` no RabbitMQ 4.4.

**Rodadas e issues.** O trabalho foi organizado em issues no GitHub, uma por PR, com labels de dono, de serviço e de rodada:

| Etapa | O que entrou | PRs |
| --- | --- | --- |
| Ground truth | Contratos, schema, topologia, Compose, CI de integração, `AGENTS.md` | #1 |
| Rodada 1 (01 a 03/12) | Lógica de todos os serviços e dos três simuladores | #20 a #31 |
| Rodada 2 (03 a 07/12) | Ponta a ponta no CI, OpenTelemetry, dashboard, resiliência, proteções do Gateway, testes de carga | #32 a #46 |
| Fechamento (10/12) | Gateway com 1 CPU, `scripts/matricula`, slides, ADRs 003 a 005 e documentação final | #47 a #51 |

As issues de uma rodada são independentes entre si, então cada integrante pôde rodar as suas em paralelo, com agentes de código. Os doze PRs da Rodada 1 entraram em três dias, e o fluxo de ponta a ponta passou na primeira execução com todos os serviços reais.

**Regras.** Toda mudança entra por Pull Request revisado por pelo menos outro integrante, e o merge só acontece com o CI verde. O CI (`.github/workflows/ci.yml`) roda, em todo PR e a cada push na `main`, lint, testes de unidade e de integração de cada um dos nove serviços e, depois, sobe o Compose inteiro e roda os testes de ponta a ponta pelo Gateway. O `carga.yml` roda os critérios 2 e 3 toda noite.

## 11. Uso de IA

A declaração completa está no README, seção "Ferramentas de IA utilizadas", e cada PR tem uma seção "Uso de IA" descrevendo o que a ferramenta gerou e o que foi revisado. Resumo:

| Ferramenta | Onde atuou | Como foi orientada | O que funcionou | O que foi corrigido ou descartado |
| --- | --- | --- | --- | --- |
| Claude | Proposta de tema, avaliação de padrões, C4 (Projeto 02), README, ADRs 001 e 002, stack, padrões, Compose e esqueleto FastAPI | Decisões da equipe passadas como contexto; explicações de C4, Mermaid, healthchecks e FastAPI | Estrutura dos documentos e do esqueleto | Rótulos e setas do C4, trechos desatualizados e o que entrou no repositório foram revisados pela equipe |
| Claude Code | Contratos, schema, topologia, `AGENTS.md` e issues (PR #1) | A equipe definiu as decisões; o agente escreveu os contratos e subiu o Compose para verificar | Schema, permissões e roteamento verificados num ambiente real | A regra de retry foi corrigida ao descobrir que `requeue=True` não conta para o limite de entregas |
| Claude Code (Opus 5.5, Sonnet 5 e 5.5) | Rodada 1 do Ian e do Daniel: Identidade, Gateway, Consulta, Base Acadêmica, Vagas e Inscrição (PRs #20 a #27) | Cada agente recebeu a issue, os `AGENTS.md`, o contrato e os ADRs; o código foi explicado antes do commit e revisado por um integrante | Serviços com testes; teste de concorrência do Vagas com 200 matrículas em 10 de 10 execuções | Corrida no lock do cache (double-check), reentrega de pedido já confirmado no worker, retorno do `mandatory=True` no aio-pika, testes de schema que ignoravam `format: uuid` |
| OpenAI Codex | Rodadas 1 e 2 do Davi: Provedor de E-mail, Outbox Relay, Notificação, OpenTelemetry, dashboard e resiliência (PRs #29 a #31, #34, #35 e #37) | Issue, `AGENTS.md`, contrato e schemas, com restrições explícitas (arquivos permitidos, transação do relay até a confirmação, sem merge) | Relay com confirms e `SKIP LOCKED`, Circuit Breaker com fila de retry, traces e ensaios de queda automáticos | Classificação de HTTP 401/403 e ordem do ack no retry; hipótese de trace único descartada por teste real no Jaeger; o ensaio passou a esperar a queda ser confirmada |
| Claude Code (Opus 5.5) | Rodada 2 do Daniel e do Ian: ponta a ponta no CI, critério 1, pool do Gateway, proteções, k6 dos critérios 2 e 3, diagnóstico e PR #47 | Issues, contratos, código e a meta decidida pela equipe; os agentes subiram o ambiente e mediram de verdade antes dos PRs | Reprodução do `502` do Gateway com teste de regressão; localização do gargalo pelo `cpu.stat` do cgroup | Iteração extra do k6 descartada; hipótese da fila da Consulta descartada; execuções com o Jaeger sem limite descartadas; conclusão sobre o bulkhead corrigida no PR #44; hipótese de aquecimento testada e descartada |
| Claude Code (Opus 5.5) | Slides, documentação final (ADRs 003 a 005, C4 nível 2, trade-offs) e este relatório | O README, os ADRs, os contratos e os resultados, com a instrução de usar só decisões tomadas e números dos arquivos de resultado | Cada caixa do C4 conferida no Compose e no código; cada número aponta para `docs/resultados/` | O roteiro da demo dizia que um trace ia até a Notificação; pelo PR #34, são dois, e o texto foi corrigido |

Em todos os casos, as decisões de arquitetura, os valores do contrato e a aceitação de cada PR ficaram com a equipe; os agentes implementaram e mediram dentro do escopo de cada issue.

## 12. Lições aprendidas, limitações e trabalhos futuros

### 12.1 Lições aprendidas

1. **Contratos primeiro deixaram três pessoas e vários agentes trabalharem em paralelo.** Com rotas, mensagens, filas e schemas fixados no PR #1, os doze PRs da Rodada 1 entraram em três dias e o fluxo ponta a ponta passou na primeira execução.
2. **A CPU média engana; o p99 e o throttling do cgroup mostram o problema.** Com 0,43 a 0,47 CPU de média para um limite de 0,5, o Gateway ficava congelado em 23 a 38% dos períodos. Foi o `nr_throttled`, não a média, que achou o gargalo.
3. **Numa máquina compartilhada, a carga do host muda o resultado.** Com outros projetos rodando, a mesma configuração gastou 2,07 ms de CPU por requisição em vez de 1,72 a 1,77 ms. Passamos a registrar a carga em cada execução e a só começar abaixo de 10.
4. **Comportamento de broker se verifica, não se supõe.** O `nack(requeue=True)` do RabbitMQ 4.4 teria virado um laço infinito em produção; descobrimos antes de existir consumidor.
5. **A ferramenta de observação também consome recursos.** O Jaeger sem limite de memória foi morto no meio da carga e invalidou medições; o OpenTelemetry custa 23 a 30% da CPU do Gateway.
6. **Quem recusa depende da capacidade, e prever errou.** Previmos que o bulkhead recusaria no critério 3; com 0,5 CPU era o load shedding, com 1 CPU passou a ser o bulkhead. Valores de proteção precisam ser medidos de novo quando o recurso muda.
7. **Auto-instrumentação não dá um trace de ponta a ponta numa arquitetura com Outbox.** Juntar os dois traces exige gravar o contexto no outbox, uma mudança de contrato.

### 12.2 Limitações

- Medições numa única máquina não dedicada; os números comparam configurações, não preveem produção.
- Critério 2 falhou em 2 de 16 execuções, ambas com o host ocupado.
- Critérios 4 e 5 com 100 pedidos e concorrência 10, não com 5.000 alunos.
- O atraso do read model em relação à transação (staleness) não foi medido diretamente.
- O banco de Vagas é ponto único de falha; replicação ficou fora do escopo.
- Os valores das proteções são fixos, sem ajuste automático; o rate limit falha aberto com o Redis fora.
- A DLQ não é consumida automaticamente.
- Deployment ficou em Compose e CI; canary, blue-green e Kubernetes não foram feitos.

### 12.3 Trabalhos futuros

- Duas réplicas do Gateway atrás de um balanceador, já medidas com p99 de 69 a 96 ms (recomendação 2 do critério 2).
- Medir a Consulta com mais CPU, já que as falhas que sobraram não vêm do Gateway.
- Gravar o contexto do trace na linha do outbox para ter um trace único do Gateway à Notificação.
- Uma fila por turma com consumidor único, se a ordem estrita de chegada virar requisito.
- `JWT_SECRET` com 32 bytes ou mais (recomendação 5 do critério 2, em aberto).
- Repetir os critérios 4 e 5 com a carga do critério 1 e os critérios 2 e 3 numa máquina dedicada.

## 13. Como executar e arquivos de referência

Pré-requisitos: Docker com Compose v2, `curl` e `python3`; o k6 roda pela imagem `grafana/k6:2.4.0`, sem instalação. Na raiz do repositório:

```bash
git clone https://github.com/ianbitt/sigaa2_ESD2026.2.git
cd sigaa2_ESD2026.2
./scripts/matricula up           # sobe tudo com 4 workers de Vagas e mostra as URLs
./scripts/matricula demo         # fluxo completo narrado pelo Gateway
./scripts/matricula e2e          # testes de ponta a ponta
./scripts/matricula carga c1     # critério 1 (também c2 e c3)
./scripts/matricula resiliencia  # critérios 4 e 5 (derruba containers)
./scripts/matricula down         # derruba (--limpar apaga os volumes)
```

O Gateway fica em `http://localhost:8000` (Swagger em `/docs`), o Grafana em `http://localhost:3001`, o Jaeger em `http://localhost:16686` e o RabbitMQ em `http://localhost:15672`. As instruções completas estão no README, seção "Como executar", e o roteiro da demonstração em `docs/demo.md`.

| Arquivo | Conteúdo |
| --- | --- |
| `README.md` | Visão geral, C4, plano de testes, resultados, trade-offs, lições e uso de IA |
| `docs/adr/0001` a `0005` | Os cinco ADRs |
| `docs/padroes.md`, `docs/stack.md` | Padrões aplicados e descartados; stack e alternativas |
| `docs/contratos.md`, `contracts/`, `infra/` | Contratos entre serviços, JSON Schemas, schema SQL e topologia do RabbitMQ |
| `docs/equipe.md` | Divisão de responsabilidades e andamento das issues |
| `docs/resultados/criterio-1.md` a `criterio-5.md` | Ambiente, comandos e números de cada execução |
| `tests/carga/`, `tests/resiliencia/`, `tests/e2e/` | Scripts k6 e SQL, ensaios de queda e testes de ponta a ponta |
| `.github/workflows/ci.yml`, `carga.yml` | CI de todo PR e carga noturna |
| `docs/c4/` | Diagramas C4 do Projeto 02 (nível 1 vigente) |
