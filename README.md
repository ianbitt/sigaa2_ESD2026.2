# Matrícula Escalável

Sistema distribuído de inscrição em disciplinas resiliente a picos de acesso.
Projeto Final de Engenharia de Sistemas Distribuídos — UFPB, 2026.2.

## Equipe

| Integrante | Contato |
| --- | --- |
| Daniel Victor Carneiro Brandão da Costa | danielvictorcarneiro21@gmail.com |
| Davi Nasiasene Amorim | davi.ted@hotmail.com |
| Ian Rocha Bittencourt | ianbittencourt03@gmail.com |

## Problema

No início do período, milhares de alunos disputam poucas vagas no mesmo instante. Sistemas monolíticos degradam, caem ou aceitam matrículas além da capacidade (overbooking). Este projeto propõe uma arquitetura distribuída que absorve o pico por meio de fila, protege o núcleo com rate limit e load shedding e garante que nenhuma vaga seja excedida nem duplicada, mesmo com retentativas e falhas parciais.

## Áreas técnicas

- **Aprofundadas:** Escalabilidade e Desempenho
- **Complementar:** Confiabilidade (e Deployment, como bônus)

## Padrões arquiteturais

| # | Padrão | Área |
| --- | --- | --- |
| 1 | Queue / Competing Consumers | Escalabilidade |
| 2 | Rate Limit + Load Shedding | Desempenho |
| 3 | CQRS + Cache-Aside | Desempenho |
| 4 | Idempotência | Confiabilidade |
| 5 | Transactional Outbox + Retry/DLQ | Confiabilidade |
| 6 | Circuit Breaker + Bulkhead | Confiabilidade |

Onde cada padrão aparece e por que SAGA/Orchestration, Inbox, Request Hedging, Service Mesh e Event Sourcing foram descartados: [`docs/padroes.md`](docs/padroes.md).

## Arquitetura

### C4 Nível 1 — Contexto

![C4 Nível 1 — Contexto do Sistema de Matrículas](docs/c4/contexto-sistema-de-matriculas.png)

### C4 Nível 2 — Containers

O sistema como foi construído no Projeto 03, conferido contra o `docker-compose.yml`, o [`docs/contratos.md`](docs/contratos.md) e o `infra/rabbitmq/definitions.json`. Cinza: sistemas externos simulados; tracejado: observabilidade.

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

Toda fila de trabalho tem uma DLQ (`<fila>.dlq`, pelo exchange `matriculas.dlx`), omitida do diagrama. Diferenças para a versão do Projeto 02 (abaixo): o login passa pelo Gateway, que repassa à Identidade; Vagas API e Vagas worker são containers separados; o Gateway ganhou o bulkhead por destino e 1 CPU; a Notificação tem a fila de retry; e entraram Prometheus, Grafana e Jaeger.

<details>
<summary>Versão do Projeto 02 (06/11/2026)</summary>

![C4 Nível 2 — Containers do Sistema de Matrículas, versão do Projeto 02](docs/c4/containers-sistema-de-matriculas.png)

</details>

### Serviços

| Serviço | Responsabilidade |
| --- | --- |
| Gateway | Entrada única: valida o JWT, load shedding, rate limit por aluno e bulkhead por destino (ADR-003) |
| Inscrição | Valida pré-requisito e idempotência, publica o pedido na fila e responde 202 |
| Vagas (API e worker) | Abre turmas; os workers consomem a fila e fazem a transação de matrícula (ADR-001) |
| Outbox Relay | Publica os eventos gravados no outbox, com publisher confirms (ADR-004) |
| Consulta | Read model de turmas e pedidos, com Cache-Aside (ADR-002) |
| Notificação | Envia confirmações e recusas por e-mail, com Circuit Breaker e fila de retry (ADR-004) |
| Identidade, Base Acadêmica, Provedor de E-mail | Sistemas externos simulados |

Os formatos trocados entre serviços (rotas, mensagens, filas, tabelas) estão em [`docs/contratos.md`](docs/contratos.md). As regras para quem implementa, humanos ou agentes de código, estão em [`AGENTS.md`](AGENTS.md).

### Decisões arquiteturais (ADRs)

Os ADRs ficam em [`docs/adr/`](docs/adr/).

| ADR | Decisão | Status |
| --- | --- | --- |
| [001](docs/adr/0001-vagas-dono-da-escrita-de-matricula.md) | Vagas como único dono da escrita de matrícula | Aceito (confirmado pelo [teste do critério 1](docs/resultados/criterio-1.md)) |
| [002](docs/adr/0002-read-model-proprio-da-consulta.md) | Read model próprio da Consulta (CQRS + Cache-Aside) | Aceito (chamada direto, a Consulta respondeu com p99 de 7 a 14 ms sob a carga do critério 1; ver o [critério 2](docs/resultados/criterio-2.md)) |
| [003](docs/adr/0003-protecoes-do-gateway.md) | Proteções do Gateway (load shedding, rate limit por aluno, bulkhead por destino) e Gateway com 1 CPU | Aceito (critério 3: 100% de sucesso das aceitas com as proteções; critério 2 de 0 de 6 para 14 de 16 execuções com 1 CPU; ver o [critério 3](docs/resultados/criterio-3.md)) |
| [004](docs/adr/0004-mensageria-e-entrega-at-least-once.md) | Mensageria com RabbitMQ e entrega at-least-once (Outbox, consumidores idempotentes, retry, DLQ e Circuit Breaker) | Aceito (critérios [4](docs/resultados/criterio-4.md) e [5](docs/resultados/criterio-5.md): nada perdido nem duplicado nas quedas) |
| [005](docs/adr/0005-observabilidade-opentelemetry-jaeger-prometheus.md) | Observabilidade com OpenTelemetry, Jaeger, Prometheus e Grafana, mantendo o tracing em 100% | Aceito (custo medido: 23 a 30% da CPU do Gateway; ver o [diagnóstico do critério 2](docs/resultados/criterio-2.md#diagnóstico)) |

## Stack

Python com FastAPI · RabbitMQ · PostgreSQL · Redis · Docker Compose · GitHub Actions · k6 · Prometheus · Grafana · OpenTelemetry + Jaeger. Justificativas e alternativas descartadas em [`docs/stack.md`](docs/stack.md).

## Como executar

### Pré-requisitos

- **Docker com Compose v2** (o comando `docker compose`). No macOS e no Windows, Docker Desktop. O primeiro build das imagens leva alguns minutos.
- **`curl` e `python3`**, usados pelo `scripts/matricula`. Os testes de ponta a ponta e de resiliência criam sozinhos um ambiente virtual em `.venv/` (com o `python3.12`, se existir).
- **k6 não precisa ser instalado:** os testes de carga rodam a imagem `grafana/k6:2.4.0` na rede do Compose.
- Portas livres no host: 8000 a 8008, 5432, 5672, 6379, 3001, 9090, 15672, 16686 e 4317.

### Subir, demonstrar e derrubar

O `scripts/matricula` reúne os comandos (bash; roda no macOS e no Linux). Na raiz do repositório:

```bash
git clone https://github.com/ianbitt/sigaa2_ESD2026.2.git
cd sigaa2_ESD2026.2

./scripts/matricula up           # sobe tudo com 4 workers de Vagas e mostra as URLs
./scripts/matricula status       # serviços, saúde e /health do Gateway
./scripts/matricula demo         # fluxo completo narrado pelo Gateway (--rapido pula as pausas)
./scripts/matricula abrir        # abre Swagger, Grafana, Jaeger e RabbitMQ no navegador
./scripts/matricula down         # derruba (--limpar apaga também os volumes)
```

Todos os comandos do script:

| Comando | O que faz |
| --- | --- |
| `./scripts/matricula up [--workers N]` | Sobe o ambiente inteiro (padrão: 4 workers de Vagas), espera todos ficarem saudáveis e mostra as URLs |
| `./scripts/matricula status` | Mostra os serviços, a saúde de cada um e o `/health` do Gateway |
| `./scripts/matricula abrir` | Abre Swagger, Grafana, Jaeger, RabbitMQ e a caixa de e-mails no navegador |
| `./scripts/matricula demo [--vagas N] [--rapido]` | Fluxo narrado pelo Gateway: turma de 2 vagas, 3 alunos (2 confirmados, 1 recusado por `sem_vaga`), idempotência, aluno sem pré-requisito (422) e e-mails |
| `./scripts/matricula queda <servico> [segundos]` | Derruba um serviço (ex.: `inscricao`), espera (padrão: 10 s) e religa, mostrando a recuperação |
| `./scripts/matricula carga c1` | Critério 1: 5.000 alunos em 1 minuto contra 200 vagas, e o veredito da verificação no banco (APROVADO/REPROVADO) |
| `./scripts/matricula carga c2` | Critério 2: p99 da consulta de vagas sob a carga do critério 1 |
| `./scripts/matricula carga c3` | Critério 3: sobrecarga com e sem as proteções do Gateway (restaura o Gateway no fim) |
| `./scripts/matricula resiliencia` | Critérios 4 e 5: quedas de Inscrição, Vagas worker, RabbitMQ e provedor de e-mail durante a carga |
| `./scripts/matricula e2e` | Testes de ponta a ponta (`tests/e2e`) contra o ambiente no ar |
| `./scripts/matricula down [--limpar]` | Derruba o ambiente; `--limpar` apaga também os volumes (dados do banco) |
| `./scripts/matricula help` | Lista os comandos |

Roteiro típico de uma demonstração:

```bash
./scripts/matricula up
./scripts/matricula abrir
./scripts/matricula demo
./scripts/matricula queda inscricao 5
./scripts/matricula carga c1
./scripts/matricula down
```

Sem o script, o equivalente é `docker compose up -d --build --wait --scale vagas-worker=4` e `docker compose down` (`-v` apaga os volumes). Também há `queda <servico> [segundos]`, que derruba um serviço e o religa; `./scripts/matricula help` lista tudo. Se o Docker esgotou as sub-redes da máquina, passe um override de rede em `MATRICULA_COMPOSE_FILES` (arquivos separados por `:`). O roteiro de uma apresentação ao vivo está em [`docs/demo.md`](docs/demo.md).

O schema do PostgreSQL e a topologia do RabbitMQ são criados na primeira subida (ver [`docs/contratos.md`](docs/contratos.md#banco-de-dados)). Depois de mudar o schema, recrie o volume com `./scripts/matricula down --limpar`.

| Serviço / painel | URL | Observação |
| --- | --- | --- |
| Gateway | `http://localhost:8000` | Swagger em `/docs`; é a única entrada pública |
| Inscrição | `http://localhost:8001` | |
| Vagas (API) | `http://localhost:8002` | os workers não têm porta no host |
| Outbox Relay | `http://localhost:8003` | |
| Consulta | `http://localhost:8004` | |
| Notificação | `http://localhost:8005` | |
| Identidade (simulado) | `http://localhost:8006` | qualquer `aluno` + dígitos, ou `coord`, com a senha `123456` |
| Base Acadêmica (simulado) | `http://localhost:8007` | alunos com id terminado em 9 não são elegíveis |
| Provedor de E-mail (simulado) | `http://localhost:8008` | `GET /emails?para=<email>` lista os e-mails recebidos |
| Jaeger | `http://localhost:16686` | |
| Grafana | `http://localhost:3001` | `admin` / `admin`; dashboard "Matrícula Escalável — RED e Resiliência" |
| Prometheus | `http://localhost:9090` | |
| RabbitMQ (management) | `http://localhost:15672` | `matricula` / `matricula` |

Todo serviço expõe `/health` e `/metrics`. O andamento e a divisão de cada serviço estão em [`docs/equipe.md`](docs/equipe.md#andamento).

## Testes

### Plano de testes

| Tipo | O que valida | Como rodar |
| --- | --- | --- |
| Lint e formatação | Ruff em todo o repositório | `ruff check .` e `ruff format --check .` (versão em `requirements-dev.txt`) |
| Unidade | Regras de cada serviço, sem infraestrutura | em `services/<servico>`: `pip install -r requirements.txt -r ../../requirements-dev.txt` e `python -m pytest -m "not integracao"` |
| Integração | Transação do Vagas, Outbox, retry e DLQ, cache, com PostgreSQL, Redis e RabbitMQ reais | `docker compose up -d --wait postgres redis rabbitmq` e, em `services/<servico>`, `python -m pytest -m integracao` |
| Concorrência | 500 pedidos para 200 vagas com 4 consumidores, sem overbooking | o mesmo comando de integração, em `services/vagas` |
| Ponta a ponta | Fluxo completo pelo Gateway com todos os serviços reais | `./scripts/matricula e2e` (ou `python -m pytest tests/e2e` com o ambiente de pé) |
| Carga (critérios 1 a 3) | Overbooking, p99 da consulta e sobrecarga com e sem load shedding | `./scripts/matricula carga c1`, `c2` e `c3` (passo a passo em [`tests/carga/README.md`](tests/carga/README.md)) |
| Resiliência (critérios 4 e 5) | Queda de Inscrição, Vagas worker, RabbitMQ e provedor de e-mail | `./scripts/matricula resiliencia` (detalhes em [`tests/resiliencia/README.md`](tests/resiliencia/README.md)) |

O CI ([`ci.yml`](.github/workflows/ci.yml)) roda lint, unidade e integração de cada serviço e, depois, sobe o Compose inteiro e roda os testes de ponta a ponta, em todo PR e a cada push na `main`. O workflow [`carga.yml`](.github/workflows/carga.yml) roda os critérios 2 e 3 toda noite.

### Como rodar cada critério

Com o ambiente de pé (`./scripts/matricula up`). Os logs ficam em `.resultados/` (ignorado pelo git).

| Critério | Comando | O que esperar |
| --- | --- | --- |
| 1 | `./scripts/matricula carga c1` | 5.000 alunos em 1 minuto por 200 vagas; o SQL imprime o veredito (`APROVADO`: 200 matrículas, nenhuma duplicata, `vagas = 0`) |
| 2 | `./scripts/matricula carga c2` | o k6 termina com código 99 se o p99 de uma rota de consulta passar de 200 ms |
| 3 | `./scripts/matricula carga c3` | duas rodadas, com e sem proteções; a rodada "sem" deve falhar o limiar, porque é o comparativo. O Gateway volta à configuração do contrato no fim |
| 4 e 5 | `./scripts/matricula resiliencia` | derruba containers do ambiente; não rode junto com outra carga |

Os critérios 2 e 3 dependem da máquina: nas medições oficiais, as duas falhas do critério 2 começaram com a máquina ocupada por outros projetos ([critério 2](docs/resultados/criterio-2.md#limitações)). Rode numa máquina sem outra carga.

Sem o script, o critério 1 na raiz do repositório (detalhes em [`docs/resultados/criterio-1.md`](docs/resultados/criterio-1.md#como-reproduzir)):

```bash
docker compose up -d --build --wait --scale vagas-worker=4
TURMA_ID=C1-$(date +%Y%m%d-%H%M%S)
REDE=$(docker inspect -f '{{range $k, $v := .NetworkSettings.Networks}}{{$k}}{{end}}' "$(docker compose ps -q gateway)")
docker run --rm -i --network "$REDE" -v "$PWD/tests/carga:/scripts:ro" -e TURMA_ID="$TURMA_ID" \
  grafana/k6 run /scripts/criterio1_overbooking.js
until docker compose exec -T rabbitmq rabbitmqctl -q list_queues name messages \
  | awk '$1 == "matriculas.pedidos" { exit $2 != 0 }'; do sleep 1; done
docker compose exec -T postgres psql -U vagas_user -d vagas -v turma_id="$TURMA_ID" \
  < tests/carga/verificar_criterio1.sql
```

### Critérios de sucesso

1. Com 5.000 usuários em 1 minuto disputando 200 vagas: zero matrículas além da capacidade e zero duplicadas.
2. p99 da consulta de vagas abaixo de 200 ms sob essa carga.
3. Sob sobrecarga, taxa de sucesso das matrículas aceitas ≥ 95%, com comparativo com e sem load shedding.
4. Queda de uma instância de inscrição no pico: nenhuma matrícula perdida ou duplicada e recuperação em menos de 30 s.
5. Serviço de notificação fora do ar: inscrição continua com taxa de sucesso ≥ 95% e notificações pendentes entregues após a recuperação.

### Resultados

| Critério | Resultado | Detalhes |
| --- | --- | --- |
| 1. Zero overbooking e zero duplicata | **Atendido.** Em 4 de 4 execuções (5.000 alunos em 1 minuto, 200 vagas, 4 workers): exatamente 200 matrículas, nenhuma duplicata, `vagas = 0`, 4.800 recusas `sem_vaga` e uma decisão por pedido aceito. 100% dos pedidos receberam 202, com p99 do `POST /matriculas` entre 30 e 35 ms. Repetido em 10/12 com o Gateway em 1 CPU: APROVADO, p99 de 60 ms. Também atendido nos testes de estresse (pico com 100 e 500 alunos simultâneos e fila represada) | [`docs/resultados/criterio-1.md`](docs/resultados/criterio-1.md) |
| 2. p99 da consulta de vagas | **Atendido** em 14 de 16 execuções, com o Gateway em 1 CPU e três ajustes de código nele (10/12). Nas que passaram, o p99 de `GET /turmas/{turma_id}` ficou entre 10 e 140 ms, e o de `GET /turmas`, entre 25 e 200 ms (mediana de 1,6 a 2,5 ms). As duas que falharam (p99 de 239 a 468 ms) começaram com a máquina ocupada por outros projetos, com o Gateway congelado pelo cgroup em só 2 a 3% dos períodos. Com o Gateway em 0,5 CPU, a configuração anterior, foram 0 de 6 (p99 de 213 a 497 ms), com ele congelado em 23 a 38% dos períodos. A Consulta, chamada direto, fica com p99 de 7 a 14 ms | [`docs/resultados/criterio-2.md`](docs/resultados/criterio-2.md) |
| 3. Taxa de sucesso sob sobrecarga, com e sem load shedding | **Atendido.** Num pico de até 600 pedidos por segundo, com load shedding e bulkhead, 100% das matrículas aceitas tiveram sucesso nas 3 execuções, com p99 das aceitas de 465 a 481 ms; o Gateway recusou 59 a 60% dos pedidos com 503 em até 10 ms (p95), todos pelo bulkhead da Inscrição. Sem as proteções, o sucesso caiu para 39,5 a 40,4%: 60% dos pedidos receberam 502 depois de 2 s esperando a Inscrição, e as aceitas tiveram p99 de 3,0 s. Em todas as execuções, exatamente 200 matrículas e nenhuma duplicata. Medido em 10/12 com o Gateway em 1 CPU; em 04/12, com 0,5 CPU, o critério também foi atendido (100% contra 29 a 31%) | [`docs/resultados/criterio-3.md`](docs/resultados/criterio-3.md) |
| 4. Queda de uma instância de inscrição no pico | **Atendido.** Com `SIGKILL` em Inscrição e Vagas worker no meio da carga: 100 de 100 pedidos aceitos (com novas tentativas), nenhuma matrícula perdida ou duplicada e recuperação em 4,6 s (meta: 30 s). Com o RabbitMQ parado, a Inscrição respondeu 503 e o evento pendente chegou à Consulta 3,3 s depois da volta do broker. Ensaio com 100 pedidos e concorrência 10, não com a carga de 5.000 alunos | [`docs/resultados/criterio-4.md`](docs/resultados/criterio-4.md) |
| 5. Notificação fora do ar | **Atendido.** Com o provedor de e-mail fora durante toda a carga: 100% dos pedidos com 202 na primeira tentativa (meta: 95%), 100 matrículas confirmadas, nenhum e-mail perdido ou duplicado, e os 100 e-mails entregues 1,8 s depois da recuperação. Ensaio com 100 pedidos e concorrência 10 | [`docs/resultados/criterio-5.md`](docs/resultados/criterio-5.md) |

Os cinco critérios foram atendidos. O critério 2 passou depois que o Gateway, a porta de entrada de todas as requisições, ganhou 1 CPU (os outros serviços continuam com 0,5) e três ajustes de código; com a máquina ocupada por outros projetos, ainda falhou em 2 de 16 execuções. A Consulta em si ficou dentro da meta, o que confirma o desenho do ADR-002. Os ensaios dos critérios 4 e 5 usaram 100 pedidos com concorrência 10, não a carga de 5.000 alunos.

## Trade-offs

Cada decisão de arquitetura trocou alguma coisa por outra. A tabela resume o que ganhamos, o que pagamos e onde está a medição ou a mitigação; a justificativa completa está no ADR de cada linha.

| Decisão | O que ganhamos | O que pagamos | Como medimos ou mitigamos |
| --- | --- | --- | --- |
| Matrícula assíncrona: a Inscrição publica na fila e responde 202 ([ADR-001](docs/adr/0001-vagas-dono-da-escrita-de-matricula.md)) | A entrada absorve o pico sem esperar o banco: p99 do `POST /matriculas` de 30 a 35 ms com 5.000 alunos em 1 minuto | O aluno não recebe o resultado na resposta; ele chega depois, por consulta ou e-mail (consistência eventual) | `GET /matriculas/{pedido_id}` devolve `em_processamento` até a decisão; o outbox teve exatamente uma decisão para cada um dos 5.000 pedidos aceitos ([critério 1](docs/resultados/criterio-1.md)) |
| Vagas como único dono da escrita, com `UPDATE ... WHERE vagas > 0` e `UNIQUE` numa transação ([ADR-001](docs/adr/0001-vagas-dono-da-escrita-de-matricula.md)) | Zero overbooking e zero duplicata garantidos pelo banco, sem SAGA nem compensação | Uma turma disputada vira linha quente, em que os workers serializam; a ordem de chegada é aproximada; o banco de Vagas é ponto único de falha | Com 5.000 pedidos represados e 4 workers ligados de uma vez, a fila esvaziou em 6 s e o banco terminou com 200 matrículas ([critério 1](docs/resultados/criterio-1.md#execuções-adicionais-estresse)); replicação ficou fora do escopo |
| Read model próprio da Consulta, com Cache-Aside ([ADR-002](docs/adr/0002-read-model-proprio-da-consulta.md)) | Leituras do pico fora do banco de escrita: a Consulta, chamada direto, respondeu com p99 de 7 a 14 ms | A consulta pode mostrar, por instantes, uma vaga já ocupada (staleness); mais código (consumidor, invalidação, carga inicial) | A `versao` no evento descarta repetidos e fora de ordem; quem decide a vaga é a transação, então a staleness não causa overbooking. O atraso do read model não foi medido diretamente ([critério 2](docs/resultados/criterio-2.md#experimentos)) |
| Load shedding e bulkhead recusam cedo, com 503 e `Retry-After` ([ADR-003](docs/adr/0003-protecoes-do-gateway.md)) | Sob sobrecarga, 100% de sucesso das aceitas, contra 39,5 a 40,4% sem as proteções; as aceitas com p99 de 465 a 481 ms em vez de 3,0 s | 59 a 60% dos pedidos recusados no pico de 600 por segundo; o aluno precisa tentar de novo | A recusa chega em 8 a 10 ms (p95) e repetir com a mesma `Idempotency-Key` é seguro; `gateway_rejeicoes_total` conta as recusas por motivo ([critério 3](docs/resultados/criterio-3.md)) |
| Rate limit por aluno no Redis, que falha aberto ([ADR-003](docs/adr/0003-protecoes-do-gateway.md)) | Um aluno não ocupa a capacidade dos outros, e o limite vale entre réplicas do Gateway | Uma ida ao Redis por requisição de aluno; com o Redis fora, não há limite por aluno | Timeout de 0,2 s no Redis; a falha é contada em `gateway_rate_limit_falhas_total`, e o load shedding continua valendo |
| Gateway com 1 CPU, os outros serviços com 0,5 ([ADR-003](docs/adr/0003-protecoes-do-gateway.md)) | Critério 2 de 0 de 6 para 14 de 16 execuções; Gateway congelado pelo cgroup em 1 a 3% dos períodos, contra 23 a 38% | O dobro do recurso dos outros serviços, numa réplica só | `cpu.stat` do cgroup em cada execução; a alternativa de duas réplicas com 0,5 CPU também passou (p99 de 69 a 96 ms), mas pede um balanceador ([critério 2](docs/resultados/criterio-2.md#recomendações)) |
| Entrega at-least-once com consumidores idempotentes ([ADR-004](docs/adr/0004-mensageria-e-entrega-at-least-once.md)) | Nada se perde nas quedas: recuperação em 4,6 s com Inscrição e Vagas worker derrubados, e o evento pendente na Consulta 3,3 s depois da volta do RabbitMQ, sem perdas nem duplicatas | Duplicatas são normais, e cada consumidor precisa de uma proteção própria (`UNIQUE`, `versao`, `chave_idempotencia`); mais peças (outbox, relay, sete filas) | Testes de integração de reentrega em cada consumidor e ensaios de queda ([critério 4](docs/resultados/criterio-4.md)) |
| Retry dentro do processo e DLQ por `nack(requeue=False)` ([ADR-004](docs/adr/0004-mensageria-e-entrega-at-least-once.md)) | Uma mensagem com defeito não gira para sempre no RabbitMQ 4 | Uma falha temporária que dure mais que as 5 tentativas manda a mensagem para a DLQ, que precisa de investigação manual | Comportamento do `requeue=True` verificado no RabbitMQ 4.4 antes de qualquer consumidor (PR #1); `x-delivery-limit: 5` para consumidores que caem |
| Circuit Breaker e fila de retry persistente na Notificação ([ADR-004](docs/adr/0004-mensageria-e-entrega-at-least-once.md)) | A matrícula não depende do e-mail: 100% dos pedidos com 202 na primeira tentativa com o provedor fora | O e-mail atrasa até a recuperação; mais uma fila, sem TTL | Os 100 e-mails chegaram uma única vez 1,8 s depois da recuperação, sem novos pedidos ([critério 5](docs/resultados/criterio-5.md)) |
| OpenTelemetry em 100% em todos os serviços ([ADR-005](docs/adr/0005-observabilidade-opentelemetry-jaeger-prometheus.md)) | Todo pedido tem trace, sem mudar o código dos serviços | 23 a 30% da CPU do Gateway; o trace de um pedido se divide em dois no Outbox; o Jaeger guarda os traces em memória | Gateway com 1 CPU; Jaeger limitado a 50.000 traces depois de ser morto por falta de memória ([critério 2](docs/resultados/criterio-2.md#execuções-descartadas)) |

## Lições aprendidas

1. **Contratos primeiro deixaram três pessoas e vários agentes de código trabalharem em paralelo.** O PR #1 fixou rotas, mensagens, filas, schemas e variáveis antes de qualquer lógica; os doze PRs da Rodada 1 (#20 a #31) entraram em três dias, e o fluxo de ponta a ponta passou na primeira execução com todos os serviços reais.
2. **A CPU média engana; o p99 e o throttling do cgroup mostram o problema.** Com 0,5 CPU, o Gateway usava 0,43 a 0,47 CPU em média, abaixo do limite, mas o cgroup aplica a cota a cada 100 ms e o congelava em 23 a 38% dos períodos: mediana de 2 a 3 ms e p99 de 213 a 497 ms. Foi o `nr_throttled` do `cpu.stat`, não a média, que achou o gargalo ([critério 2](docs/resultados/criterio-2.md#causa-raiz)).
3. **Numa máquina compartilhada, a carga do host muda o resultado.** Com outros projetos rodando, a mesma configuração gastou 2,07 ms de CPU por requisição em vez de 1,72 a 1,77 ms, e as duas falhas oficiais do critério 2 começaram com a carga média do macOS perto de 10. Passamos a registrar a carga em cada execução e a só começar abaixo de 10; os números servem para comparar configurações, não como valor absoluto.
4. **Comportamento de broker se verifica, não se supõe.** No RabbitMQ 4.4, `nack(requeue=True)` não conta para o `x-delivery-limit`; descobrimos subindo o Compose ao escrever o contrato, antes de existir consumidor, e a regra de retry foi corrigida ali, em vez de virar um laço infinito em produção.
5. **A ferramenta de observação também consome recursos.** O Jaeger sem limite de memória chegou a 1,9 GiB e foi morto no meio da carga; os serviços continuaram tentando exportar traces, o Gateway ficou congelado em 92 a 99% dos períodos e essas execuções tiveram de ser descartadas. O próprio OpenTelemetry custa de 23 a 30% da CPU do Gateway.
6. **Quem recusa depende da capacidade, e prever errou.** Previmos que o bulkhead recusaria no critério 3; o contador por motivo mostrou que, com 0,5 CPU, era o load shedding (PR #44). Com 1 CPU, inverteu: todas as recusas foram do bulkhead. Valores de proteção precisam ser medidos de novo quando o recurso muda.
7. **Auto-instrumentação não dá um trace de ponta a ponta numa arquitetura com Outbox.** O contexto atravessa o RabbitMQ, mas a linha do outbox não o guarda e os consumidores processam fora do callback instrumentado: o mesmo pedido gera um trace até o Vagas worker e outro a partir do Outbox Relay (PR #34). Juntar os dois exige gravar o contexto no outbox, uma mudança de contrato.

## Cronograma

| Entrega | Data | Status |
| --- | --- | --- |
| Projeto 01: grupo e tema | 09/10/2026 | Concluído |
| Projeto 02: documentação inicial | 06/11/2026 | Concluído |
| Projeto 03: documentação final e apresentação | 11/12/2026 | Pendente |

Slides: [Projeto 02](docs/slides/slides-matricula-escalavel-projeto02.pdf) · [Projeto 03](docs/slides/projeto03/slides-projeto03.pdf), com o roteiro das falas ([PDF](docs/slides/projeto03/falas.pdf), [texto](docs/slides/projeto03/falas.md)). A demonstração ao vivo segue [`docs/demo.md`](docs/demo.md).

## Ferramentas de IA utilizadas

> Seção obrigatória. A omissão desclassifica a entrega. Atualizar ao longo do projeto.

| Ferramenta | Onde atuou | Como foi orientada | O que funcionou | O que precisou ser corrigido ou foi descartado |
| --- | --- | --- | --- | --- |
| Claude | Avaliação dos padrões e rascunho da proposta de tema | [contexto fornecido: documento do projeto e material de padrões] | Ajudou na criação do documento e definição de testes | - |
| Claude | Diagramas C4 (níveis 1 e 2) | A equipe descreveu os atores, serviços e fluxos do sistema; Claude ensinou a notação C4 e a sintaxe Mermaid para montá-los | Ensinou a montar o diagrama; o conteúdo (atores, containers, fluxos) foi definido pela equipe | Alguns rótulos e setas foram ajustados manualmente após a primeira versão |
| Claude | Documentação (README, ADRs, `docs/stack.md`, `docs/padroes.md`, `docs/equipe.md`) | Decisões e informações já definidas pela equipe (stack, padrões, divisão de tarefas) foram passadas como contexto para estruturar e redigir os documentos | Ajudou a manter os documentos organizados e consistentes entre si | Trechos desatualizados (TODOs, links, status) foram revisados e corrigidos manualmente depois |
| Claude | `docker-compose.yml` e esqueleto dos serviços (FastAPI) | Pedimos explicações sobre healthchecks, variáveis de ambiente, Dockerfile e estrutura de um serviço FastAPI | Ajudou a entender boas práticas de Docker Compose e FastAPI e a montar o esqueleto | A equipe revisou e ajustou o que entrou no repositório |
| Claude (Claude Code) | Slides do Projeto 02 e roteiro de apresentação | A equipe forneceu o README, os ADRs, `docs/padroes.md` e `docs/stack.md`; Claude gerou o deck e as falas a partir desse material | Deck com o problema, C4, padrões, ADRs, stack e plano de testes, com notas de apresentação | Diagramas C4 redesenhados para caber no slide; layout corrigido após revisão visual |
| Claude (Claude Code) | Slides e roteiro do Projeto 03 (`docs/slides/projeto03/`) | A equipe definiu a divisão das falas e o estilo; Claude montou o deck em HTML a partir do README, dos ADRs e de `docs/resultados/`, com capturas reais do Grafana e do Jaeger | Diagramas da arquitetura, da jornada do pedido e das proteções, com os números medidos | Os números dos critérios 2 e 3 foram refeitos depois da mudança para p99 e do Gateway em 1 CPU; o diagrama de traces desenhado foi trocado por capturas reais |
| Claude (Claude Code) | Ground truth do Projeto 03: `docs/contratos.md`, `contracts/`, schema SQL, topologia do RabbitMQ, `AGENTS.md` e issues | A equipe definiu as decisões (ADRs, divisão por dono de serviço); Claude escreveu os contratos e verificou subindo o Compose | Schema, permissões entre databases, roteamento de eventos e DLQ verificados num ambiente real | No teste, `nack(requeue=True)` no RabbitMQ 4 não contou para o limite de entregas; a regra de retry do contrato foi corrigida |
| Claude Code (Opus 5.5, Sonnet 5 e Sonnet 5.5) | Rodada 1 do Ian e do Daniel: Identidade, Gateway, Consulta, Base Acadêmica, Vagas (API e worker) e Inscrição (PRs #20 a #27), e a atualização do andamento (#28) | Cada agente recebeu a issue, o `AGENTS.md` raiz e do serviço, o `docs/contratos.md` e, conforme o caso, os ADRs, o schema SQL e a topologia do RabbitMQ; o código foi explicado antes do commit e todo PR foi revisado por um integrante | Serviços implementados com testes de unidade e integração; o teste de concorrência do Vagas (500 pedidos, 200 vagas, 4 consumidores) deu exatamente 200 matrículas em 10 de 10 execuções. Cada PR descreve o uso de IA na seção "Uso de IA" | Na Consulta, uma corrida no lock do cache apareceu no teste de 100 requisições simultâneas e foi corrigida com double-check. No Vagas worker, a regra literal do contrato transformaria a reentrega de um pedido já confirmado em recusa por `sem_vaga`; o worker passou a checar a matrícula existente antes de recusar. Na Inscrição, com `mandatory=True` o aio-pika não levanta exceção quando a mensagem volta sem fila, e foi preciso checar o retorno. Também foram corrigidos uma anotação de retorno que quebrava o FastAPI no startup (Identidade), testes de JSON Schema que ignoravam `format: uuid` e uma fila de teste transiente recusada pelo RabbitMQ 4 |
| OpenAI Codex | Rodada 1 do Davi: Provedor de E-mail, Outbox Relay e Notificação (PRs #29 a #31) | Recebeu a issue, os `AGENTS.md`, o contrato e os schemas, com restrições explícitas: só os arquivos permitidos, clientes assíncronos, não declarar topologia, manter a transação do relay até a confirmação do broker e testar duas instâncias do relay sobre 1.000 eventos | Simulador com idempotência e modo fora do ar; relay com publisher confirms e `SKIP LOCKED`; Notificação com Circuit Breaker, fila de retry persistente e DLQ, com o contrato atualizado no mesmo PR | O teste da DLQ passou a esperar o encaminhamento assíncrono do broker. Na revisão do retry, foram ajustadas a classificação de HTTP 401/403, a confirmação da transferência para a fila de retry antes do ack e a organização dos gatilhos num único processamento serial. Imports e formatação ajustados na revisão |
| OpenAI Codex | Rodada 2 do Davi: OpenTelemetry e Jaeger (PR #34), dashboard Grafana (PR #35) e testes de resiliência dos critérios 4 e 5 (PR #37) | Recebeu cada issue, os `AGENTS.md` e os contratos, com a restrição de tocar só nos arquivos permitidos e de não fazer merge | Traces ponta a ponta no Jaeger, dashboard RED e ensaios automáticos de queda com resultados em `docs/resultados/` | A hipótese de trace único só com auto-instrumentação foi descartada depois de um teste real no Jaeger; o dashboard deixou explícito que separar 429 de 503 depende da #13; o ensaio de resiliência passou a esperar a queda ser confirmada antes de liberar o resto da carga |
| Claude Code (Opus 5.5) | Rodada 2 do Daniel: testes de ponta a ponta pelo Gateway no CI (PRs #32 e #33) e critério 1 sob carga (issue #19: script k6, verificação SQL, `docs/resultados/criterio-1.md`, este README) | Recebeu as issues, o `AGENTS.md`, o contrato, o `docker-compose.yml`, o CI e o código dos serviços; subiu o ambiente inteiro e rodou os testes de verdade antes de abrir os PRs | O fluxo ponta a ponta passou na primeira execução com todos os serviços reais (10 execuções). O critério 1 foi atendido nas 4 execuções oficiais e nas 5 de estresse | A fixture dos testes E2E reabria um `httpx.Client` já usado e foi corrigida. A nova pasta `tests/` mudou a classificação de um import da Consulta no ruff (`I001`), corrigido no #32 sem mexer no `ruff.toml`. No k6, o executor `constant-arrival-rate` às vezes iniciava 5.001 iterações; o script passou a descartar a extra e as execuções foram refeitas. O pico com 500 alunos simultâneos deixou o login pelo Gateway preso em 502; ficou registrado para a #13, sem mexer no Gateway |
| Claude Code (Opus 5.5) | Rodada 2 do Ian: correção do pool de conexões do Gateway (PR #40), rate limit, load shedding e bulkhead (PR #41) e testes k6 dos critérios 2 e 3 com workflow noturno (PRs #43 e #44) | Recebeu as issues, os `AGENTS.md`, o contrato e o script do critério 1 como referência; explicou a causa do defeito do pool e a ordem das proteções antes de cada commit | Reproduziu o 502 no login do Gateway e escreveu o teste de regressão antes da correção; mediu os critérios 2 e 3 e localizou o gargalo no Gateway com métricas de CPU do cgroup e do Prometheus | A hipótese de que o atraso do critério 2 vinha da fila de eventos da Consulta foi descartada pelas métricas; as primeiras execuções foram descartadas porque o Jaeger sem limite de memória distorcia a medição; uma conclusão sobre o bulkhead no critério 3 foi corrigida no PR #44 |
| Claude Code (Opus 5.5) | Critério 2 com p99 (PR #46 e o PR do Gateway com 1 CPU): diagnóstico do Gateway, ajustes de código nele, CPU do Gateway e limite do Jaeger no `docker-compose.yml`, medições dos critérios 1, 2 e 3 | Recebeu a meta em p99 decidida pela equipe, o diagnóstico do PR #46 e a lista exata de mudanças; os valores das proteções e o OpenTelemetry ficaram fora do escopo | Mediu cada configuração com o `cpu.stat` do cgroup e a carga da máquina registrada; separou o efeito da CPU e o dos ajustes de código; o critério 2 passou de 0 de 6 para 14 de 16 execuções | As medições começaram com o Docker Desktop travado por outros projetos e esperaram ele voltar; a primeira execução, logo depois, falhou e foi mantida na tabela. A hipótese de aquecimento do Gateway foi testada e descartada |
| Claude Code (Opus 5.5) | Documentação final do Projeto 03: ADR-003 a ADR-005, C4 nível 2 em Mermaid, trade-offs, lições aprendidas, "Como executar" e plano de testes neste README, e ajustes em `docs/padroes.md`, `docs/stack.md` e `docs/demo.md` | Recebeu o README, os ADRs, `docs/contratos.md`, o `docker-compose.yml`, a topologia do RabbitMQ, o código dos serviços, os resultados dos critérios e as descrições dos PRs, com a instrução de registrar só decisões já tomadas e implementadas e de citar o arquivo de resultado de cada número | Cada caixa e seta do diagrama foi conferida no Compose, no contrato e no código; cada número dos ADRs e dos trade-offs aponta para `docs/resultados/` | O roteiro da demonstração dizia que um trace do Jaeger ia até a Notificação; pelo PR #34, são dois traces, e o texto foi corrigido. Os ADRs novos registram decisões da equipe e passam pela revisão dos três antes do merge |

## Licença e atribuições

Projeto acadêmico da disciplina Engenharia de Sistemas Distribuídos (UFPB, 2026.2). O repositório não define licença de uso.

- **Código:** escrito pela equipe, com o apoio das ferramentas de IA declaradas em [Ferramentas de IA utilizadas](#ferramentas-de-ia-utilizadas). Cada PR descreve o que a IA gerou e o que foi revisado.
- **Bibliotecas e imagens de terceiros:** usadas como dependências, sob as licenças de cada projeto: as bibliotecas Python estão no `requirements.txt` de cada serviço (FastAPI, asyncpg, aio-pika, redis, httpx, OpenTelemetry e outras), e as imagens de infraestrutura no `docker-compose.yml` (PostgreSQL, Redis, RabbitMQ, Prometheus, Grafana, Jaeger). Os testes de carga usam a imagem `grafana/k6`.
- **Diagramas:** os C4 em `docs/c4/` foram feitos pela equipe; o C4 nível 2 atualizado está neste README em Mermaid.
