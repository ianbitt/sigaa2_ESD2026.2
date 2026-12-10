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

Padrões considerados e descartados (com justificativa nos ADRs): SAGA/Orchestration, Inbox, Request Hedging, Service Mesh, Event Sourcing.

## Arquitetura

### C4 Nível 1 — Contexto

![C4 Nível 1 — Contexto do Sistema de Matrículas](docs/c4/contexto-sistema-de-matriculas.png)

### C4 Nível 2 — Containers

![C4 Nível 2 — Containers do Sistema de Matrículas](docs/c4/containers-sistema-de-matriculas.png)

### Serviços

| Serviço | Responsabilidade |
| --- | --- |
| Gateway | Entrada única: valida o JWT, rate limit, load shedding, bulkhead |
| Inscrição | Valida pré-requisito e idempotência, publica o pedido na fila e responde 202 |
| Vagas (API e worker) | Abre turmas; os workers consomem a fila e fazem a transação de matrícula (ADR-001) |
| Outbox Relay | Publica os eventos gravados no outbox |
| Consulta | Read model de turmas e pedidos, com Cache-Aside (ADR-002) |
| Notificação | Envia confirmações e recusas por e-mail, com Circuit Breaker |
| Identidade, Base Acadêmica, Provedor de E-mail | Sistemas externos simulados |

Os formatos trocados entre serviços (rotas, mensagens, filas, tabelas) estão em [`docs/contratos.md`](docs/contratos.md). As regras para quem implementa, humanos ou agentes de código, estão em [`AGENTS.md`](AGENTS.md).

### Decisões arquiteturais (ADRs)

Os ADRs ficam em [`docs/adr/`](docs/adr/).

| ADR | Decisão | Status |
| --- | --- | --- |
| [001](docs/adr/0001-vagas-dono-da-escrita-de-matricula.md) | Vagas como único dono da escrita de matrícula | Aceito (confirmado pelo [teste do critério 1](docs/resultados/criterio-1.md)) |
| [002](docs/adr/0002-read-model-proprio-da-consulta.md) | Read model próprio da Consulta (CQRS + Cache-Aside) | Aceito (chamada direto, a Consulta respondeu com p99 de 7 a 14 ms sob a carga do critério 1; ver o [critério 2](docs/resultados/criterio-2.md)) |

## Stack

Python com FastAPI · RabbitMQ · PostgreSQL · Redis · Docker Compose · GitHub Actions · k6 · Prometheus · Grafana · OpenTelemetry + Jaeger

## Como executar

```bash
# pré-requisitos: Docker e Docker Compose
git clone https://github.com/ianbitt/sigaa2_ESD2026.2.git
cd sigaa2_ESD2026.2
docker compose up --build
```

### Atalho: `scripts/matricula`

Um único comando sobe o ambiente, roda a demonstração e os testes (precisa só de Docker, curl e python3):

```bash
./scripts/matricula up           # sobe tudo com 4 workers de Vagas e mostra as URLs
./scripts/matricula demo         # fluxo completo narrado pelo Gateway (--rapido pula as pausas)
./scripts/matricula abrir        # abre Swagger, Grafana, Jaeger e RabbitMQ no navegador
./scripts/matricula carga c1     # critério 1 sob carga (5.000 alunos, 200 vagas) e o veredito do SQL
./scripts/matricula down         # derruba (--limpar apaga também os volumes)
```

Também: `status`, `carga c2|c3`, `e2e`, `resiliencia` e `queda <servico> [segundos]`; `./scripts/matricula help` lista tudo. Se o Docker esgotou as sub-redes da máquina, passe um override de rede em `MATRICULA_COMPOSE_FILES` (arquivos separados por `:`). O roteiro de uma apresentação ao vivo está em [`docs/demo.md`](docs/demo.md).

Todo serviço expõe `/health` e `/metrics`. A lógica de negócio entra no Projeto 03, uma issue por PR. O andamento de cada serviço está em [`docs/equipe.md`](docs/equipe.md#andamento).

| Serviço / painel | URL |
| --- | --- |
| Gateway | `http://localhost:8000` |
| Inscrição | `http://localhost:8001` |
| Vagas | `http://localhost:8002` |
| Outbox Relay | `http://localhost:8003` |
| Consulta | `http://localhost:8004` |
| Notificação | `http://localhost:8005` |
| Identidade (simulado) | `http://localhost:8006` |
| Base Acadêmica (simulado) | `http://localhost:8007` |
| Provedor de E-mail (simulado) | `http://localhost:8008` |
| Jaeger | `http://localhost:16686` |
| Grafana | `http://localhost:3001` |
| Prometheus | `http://localhost:9090` |
| RabbitMQ (management) | `http://localhost:15672` |

## Testes

| Tipo | O que valida | Como rodar |
| --- | --- | --- |
| Carga progressiva | Fila, rate limit, load shedding (p99 da consulta, taxa de sucesso) | k6 em `tests/carga/criterio2_consulta.js` e `tests/carga/criterio3_load_shedding.js`, com o override `tests/carga/compose.carga.yml` (passo a passo em [`tests/carga/README.md`](tests/carga/README.md)); o workflow `carga.yml` roda o critério 2 toda noite |
| Critério 1 sob carga | 5.000 alunos distintos em 1 minuto disputando 200 vagas pelo Gateway, com 4 workers: exatamente 200 matrículas, nenhuma duplicata, `vagas = 0` | k6 em `tests/carga/criterio1_overbooking.js` e verificação no banco com `tests/carga/verificar_criterio1.sql` (comandos abaixo) |
| Concorrência | Muitas requisições para a mesma vaga, sem overbooking | `docker compose up -d --wait postgres redis rabbitmq` e, em `services/vagas`, `python -m pytest -m integracao` (500 pedidos, 200 vagas, 4 consumidores) |
| Resiliência | Queda de instância de inscrição, do broker e da notificação | `docker compose up -d --build --wait` e `python tests/resiliencia/executar.py --executar --pedidos 100` (detalhes em [`tests/resiliencia/README.md`](tests/resiliencia/README.md)) |
| Integração | Fluxo completo, Outbox, retry e DLQ | `docker compose up -d --wait postgres redis rabbitmq` e `python -m pytest -m integracao` na pasta de cada serviço (o CI roda em todo PR) |

Critério 1 sob carga, na raiz do repositório (detalhes em [`docs/resultados/criterio-1.md`](docs/resultados/criterio-1.md#como-reproduzir)):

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

## Cronograma

| Entrega | Data | Status |
| --- | --- | --- |
| Projeto 01: grupo e tema | 09/10/2026 | Concluído |
| Projeto 02: documentação inicial | 06/11/2026 | Concluído |
| Projeto 03: documentação final e apresentação | 11/12/2026 | Pendente |

Slides: [Projeto 02](docs/slides/slides-matricula-escalavel-projeto02.pdf) · [Projeto 03](docs/slides/projeto03/slides-projeto03.pdf), com o [roteiro das falas](docs/slides/projeto03/falas.md). A demonstração ao vivo segue [`docs/demo.md`](docs/demo.md).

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

## Licença e atribuições