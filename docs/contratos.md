# Contratos entre serviços (ground truth do Projeto 03)

Este documento é a fonte única de verdade dos formatos que um serviço troca com outro: rotas HTTP, mensagens, filas, tabelas, variáveis de ambiente e portas. Cada PR de feature implementa o seu lado do contrato e testa contra ele, sem depender do código de outro serviço.

**Mudar um contrato é um PR próprio**, que altera este arquivo e os arquivos em `contracts/` e `infra/`, revisado pelos três integrantes. Um PR de feature que precise de algo que não está aqui deve parar e comentar na issue.

Arquivos que acompanham este documento:

| Arquivo | Conteúdo |
| --- | --- |
| `contracts/mensagens/*.schema.json` | JSON Schema de cada mensagem e evento |
| `contracts/exemplos/*.json` | Um exemplo válido de cada mensagem, para usar nos testes |
| `infra/postgres/10-vagas.sql`, `20-consulta.sql` | Schema dos dois databases, criado na primeira subida do PostgreSQL |
| `infra/rabbitmq/definitions.json` | Filas, exchanges, bindings e DLQs, carregados no boot do RabbitMQ |

## Visão geral

```mermaid
flowchart LR
  A[Aluno / Coordenação] -->|HTTPS + JWT| G[Gateway :8000]
  A -->|login| G
  G -->|/login| ID[Identidade :8006]
  G -->|POST /matriculas| I[Inscrição :8001]
  G -->|POST /turmas| V[Vagas API :8002]
  G -->|GET /turmas, GET /matriculas| C[Consulta :8004]
  I -->|GET elegibilidade| B[Base Acadêmica :8007]
  I -->|idempotência| R[(Redis)]
  G -->|rate limit| R
  I -->|matriculas.pedidos| Q[[RabbitMQ]]
  Q -->|matriculas.pedidos| W[Vagas worker]
  W -->|transação| P[(PostgreSQL db vagas)]
  V -->|transação| P
  O[Outbox Relay :8003] -->|lê outbox| P
  O -->|matriculas.eventos| Q
  Q -->|consulta.eventos| C
  Q -->|notificacao.eventos| N[Notificação :8005]
  C --> PC[(PostgreSQL db consulta)]
  C -->|cache| R
  N -->|POST /emails| E[Provedor de E-mail :8008]
```

## Serviços, donos e portas

| Serviço | Pasta | Porta no host | Dono |
| --- | --- | --- | --- |
| Gateway | `services/gateway` | 8000 | Ian |
| Inscrição | `services/inscricao` | 8001 | Daniel |
| Vagas API | `services/vagas` (`app.main:app`) | 8002 | Daniel |
| Vagas worker | `services/vagas` (`app.worker:app`) | sem porta (escala com `--scale vagas-worker=N`) | Daniel |
| Outbox Relay | `services/outbox-relay` | 8003 | Davi |
| Consulta | `services/consulta` | 8004 | Ian |
| Notificação | `services/notificacao` | 8005 | Davi |
| Identidade (simulado) | `services/identidade` | 8006 | Ian |
| Base Acadêmica (simulado) | `services/base-academica` | 8007 | Daniel |
| Provedor de E-mail (simulado) | `services/provedor-email` | 8008 | Davi |

Dentro da rede do Compose, todo serviço escuta na porta 8000 (`http://<servico>:8000`). Todo serviço, inclusive os workers, roda como app FastAPI e expõe `GET /health` e `GET /metrics`. Nos workers, o consumidor roda numa task iniciada no `lifespan` do FastAPI.

## Autenticação (JWT)

- Algoritmo HS256, segredo na variável `JWT_SECRET`, emitido pela Identidade e validado só no Gateway.
- Claims: `sub` (id do usuário, ex.: `aluno0042`), `role` (`aluno` ou `coordenacao`), `iss` = `identidade`, `exp` (1 hora).
- Usuários simulados, para permitir testes de carga com milhares de alunos sem cadastro: qualquer `usuario` no formato `aluno` + dígitos, com senha `123456`, recebe role `aluno` e `sub` igual ao `usuario`. O usuário `coord` com senha `123456` recebe role `coordenacao`.
- O Gateway repassa a identidade aos serviços internos nos headers `X-Usuario-Id` e `X-Usuario-Role`. Os serviços internos confiam nesses headers e não validam JWT.

## API pública (Gateway)

Erros sempre no formato `{"erro": "<codigo>", "mensagem": "<texto>"}`.

| Método e rota | Quem | Corpo / headers | Resposta | Encaminha para |
| --- | --- | --- | --- | --- |
| `POST /auth/login` | todos | `{"usuario": "aluno0042", "senha": "123456"}` | 200 `{"access_token", "token_type": "bearer", "expires_in": 3600}`; 401 `credenciais_invalidas` | Identidade `POST /login` |
| `POST /turmas` | coordenacao | `{"turma_id", "nome", "capacidade"}` | 201 turma; 409 `turma_existente` | Vagas `POST /turmas` |
| `GET /turmas` | todos autenticados | | 200 `[turma]` | Consulta `GET /turmas` |
| `GET /turmas/{turma_id}` | todos autenticados | | 200 turma; 404 `turma_inexistente` | Consulta `GET /turmas/{turma_id}` |
| `POST /matriculas` | aluno | header `Idempotency-Key: <uuid>` obrigatório; `{"turma_id"}` | 202 `{"pedido_id", "status": "em_processamento"}`; 422 `prerequisito_pendente` | Inscrição `POST /matriculas` |
| `GET /matriculas/{pedido_id}` | aluno | | 200 pedido | Consulta `GET /matriculas/{pedido_id}` |

Formato de turma: `{"turma_id", "nome", "capacidade", "vagas_restantes", "versao"}`.
Formato de pedido: `{"pedido_id", "turma_id", "status": "em_processamento" | "confirmada" | "recusada", "motivo": null | "sem_vaga" | "ja_matriculado" | "turma_inexistente"}`.

Códigos comuns do Gateway: 401 `token_invalido`, 403 `sem_permissao`, 429 `limite_excedido` (rate limit por aluno, com header `Retry-After`), 503 `sobrecarga` (load shedding ou bulkhead cheio, com `Retry-After`), 502 `servico_indisponivel` (destino fora ou com timeout).

## API interna dos serviços

| Serviço | Rota | Detalhes |
| --- | --- | --- |
| Identidade | `POST /login` | Mesmo contrato de `POST /auth/login` |
| Inscrição | `POST /matriculas` | Headers `X-Usuario-Id`, `Idempotency-Key`; corpo `{"turma_id"}`; 202 / 422 / 503 |
| Vagas | `POST /turmas` | Corpo `{"turma_id", "nome", "capacidade"}`; grava a turma e o evento `turma_aberta` no outbox na mesma transação; 201 / 409 |
| Consulta | `GET /turmas`, `GET /turmas/{turma_id}` | Lê do Redis (Cache-Aside) e, no miss, de `turmas_leitura` |
| Consulta | `GET /matriculas/{pedido_id}` | Header `X-Usuario-Id`. Lê `pedidos_leitura`. Se não existir: 200 com `status: em_processamento` e `turma_id: null`. Se existir e for de outro aluno: 404 |
| Base Acadêmica | `GET /alunos/{aluno_id}/elegibilidade?turma_id=X` | 200 `{"elegivel": bool, "motivo": null \| "prerequisito_pendente"}`. Regra simulada: alunos cujo id termina em `9` não são elegíveis |
| Provedor de E-mail | `POST /emails` | Corpo `{"para", "assunto", "corpo", "chave_idempotencia"}`; 202. Mesma `chave_idempotencia` não duplica o e-mail |
| Provedor de E-mail | `GET /emails?para=X` | Lista os e-mails recebidos (para os testes) |
| Provedor de E-mail | `POST /admin/modo` | `{"modo": "normal" \| "fora", "taxa_falha": 0.0-1.0, "latencia_ms": int}`; muda o comportamento em tempo de execução, para os testes de resiliência. Em modo `fora`, `POST /emails` responde 503 |

O e-mail do aluno é derivado do id: `<aluno_id>@aluno.ufpb.br`.

## Mensageria (RabbitMQ)

Toda a topologia está em `infra/rabbitmq/definitions.json`, carregada no boot. **Nenhum serviço declara fila ou exchange**: os serviços só publicam e consomem. Isso evita o erro `PRECONDITION_FAILED` que ocorre quando dois serviços declaram a mesma fila com argumentos diferentes.

| Nome | Tipo | Produtor | Consumidor | Observação |
| --- | --- | --- | --- | --- |
| `matriculas.pedidos` | fila quorum | Inscrição (exchange padrão, routing key = nome da fila) | Vagas worker | DLQ `matriculas.pedidos.dlq` |
| `matriculas.eventos` | exchange topic | Outbox Relay (routing key = `tipo` do evento) | | |
| `consulta.eventos` | fila quorum | | Consulta | recebe `turma_aberta`, `matricula_confirmada`, `matricula_recusada`; DLQ `consulta.eventos.dlq` |
| `notificacao.eventos` | fila quorum | | Notificação | recebe `matricula_confirmada`, `matricula_recusada`; DLQ `notificacao.eventos.dlq` |
| `notificacao.eventos.retry` | fila quorum | Notificação (exchange padrão) | Notificação | falhas temporárias; reenvio após sucesso ou periódico; DLQ `notificacao.eventos.dlq` |
| `matriculas.dlx` | exchange direct | RabbitMQ | | roteia para `<fila>.dlq` |

Como uma mensagem chega à DLQ (comportamento verificado no RabbitMQ 4.4):
- **Falha permanente** (JSON inválido, schema errado, erro que não vai sumir): o consumidor faz `nack(requeue=False)`, e a mensagem vai na hora para a DLQ, com o header `x-first-death-reason: rejected`.
- **Falha temporária nos demais consumidores** (por exemplo, banco fora; Notificação segue a exceção abaixo): o consumidor tenta de novo **dentro do próprio processo**, com backoff, até 5 vezes, e só então faz `nack(requeue=False)`. Não use `nack(requeue=True)` como mecanismo de retry: no RabbitMQ 4, isso não conta para o limite de entregas, e a mensagem volta para a fila sem fim.
- **Consumidor caiu** sem dar ack (processo morto, conexão perdida): o RabbitMQ reentrega a mensagem para outro consumidor. O `x-delivery-limit: 5` das filas quorum manda para a DLQ uma mensagem que derruba o consumidor repetidamente.

### Retry da Notificação

- `notificacao.eventos.retry` guarda eventos válidos cujo envio falhou temporariamente (conexão, timeout, HTTP 408/429/5xx e outras respostas não aceitas). Não possui TTL ou limite de ciclos de retry. `notificacao.eventos.dlq` separa eventos inválidos e recusas permanentes de payload (HTTP 400/422); não é consumida automaticamente. HTTP 401/403 é tratado como falha do provedor/configuração, não como evento inválido.
- Na fila normal, tenta enviar até cinco vezes no processo, com backoff e Circuit Breaker. Ao esgotar, publica o mesmo corpo e `message_id` no exchange padrão com routing key `notificacao.eventos.retry`, persistência, `mandatory` e publisher confirms; só depois confirma a mensagem de origem. Com circuito já aberto, novas mensagens vão diretamente para retry pelo mesmo procedimento.
- Um envio bem-sucedido na fila normal dispara o reenvio do retry. Também verifica essa fila a cada `NOTIFICACAO_RETRY_INTERVALO_S` (padrão 5 s), para recuperar mesmo sem novos e-mails. Os gatilhos compartilham um único processamento serial e o mesmo Circuit Breaker.
- O retry é processado em lotes de até `PREFETCH`, intercalados com a fila normal. Cada mensagem recebe uma tentativa por passagem. Sucesso: ack após HTTP 202. Nova falha temporária: republica em retry com confirmação antes do ack, interrompe o lote e espera o próximo intervalo. Falha permanente: `nack(requeue=False)` para a DLQ. Não usa `nack(requeue=True)` como retry.
- Entrega permanece at-least-once: uma queda entre publicar a cópia e confirmar a origem pode duplicar eventos; `chave_idempotencia = evento_id` impede e-mail duplicado. Cancelamento/falha de publicação deixa a origem sem ack para reentrega na desconexão. A proteção existente contra quedas repetidas do consumidor (`x-delivery-limit: 5`) continua em ambas as filas: esse esgotamento também é terminal e requer investigação na DLQ, não deve ser confundido com indisponibilidade HTTP do provedor.
- A fila adicional é declarada somente em `infra/rabbitmq/definitions.json`. Em instalações existentes, importar as definições atualizadas antes de iniciar a nova Notificação (ex.: `docker compose exec rabbitmq rabbitmqctl import_definitions /etc/rabbitmq/definitions.json`). A alteração é aditiva: não apagar filas ou volumes, nem reenviar automaticamente o conteúdo histórico da DLQ, que pode misturar falhas permanentes e temporárias.

Regras para todas as mensagens:
- JSON UTF-8, `content_type=application/json`, `delivery_mode=2` (persistente).
- `message_id` = `pedido_id` (pedidos) ou `evento_id` (eventos).
- Publicação com **publisher confirms**: só considerar publicado depois da confirmação do broker.
- Consumo com **ack manual**, depois que o efeito foi gravado. `prefetch_count` configurável por env (padrão 10).
- Entrega at-least-once: **todo consumidor é idempotente**.

### Mensagens

O formato exato está em `contracts/mensagens/`, e há um exemplo de cada em `contracts/exemplos/`.

- **`pedido_matricula`** (fila `matriculas.pedidos`): `pedido_id`, `aluno_id`, `turma_id`, `criado_em`.
- **Eventos** (exchange `matriculas.eventos`): envelope `{"evento_id", "tipo", "ocorrido_em", "dados"}`. O Outbox Relay publica o `payload` da linha do outbox sem alterá-lo.

| `tipo` | `dados` | Efeito na `versao` da turma |
| --- | --- | --- |
| `turma_aberta` | `turma_id`, `nome`, `capacidade`, `vagas_restantes`, `versao` | versão inicial 1 |
| `matricula_confirmada` | `pedido_id`, `aluno_id`, `turma_id`, `vagas_restantes`, `versao` | +1 |
| `matricula_recusada` | `pedido_id`, `aluno_id`, `turma_id`, `motivo` | não muda |

## Banco de dados

Schema em `infra/postgres/10-vagas.sql` e `20-consulta.sql`. Ele é aplicado pelo próprio PostgreSQL na **primeira** subida do volume. Se o schema mudar, rode `docker compose down -v` para recriar.

### Transação do Vagas worker (ADR-001)

```sql
BEGIN;
UPDATE turmas SET vagas = vagas - 1, versao = versao + 1
 WHERE id = $turma_id AND vagas > 0
RETURNING vagas, versao;
-- 1 linha: INSERT em matriculas + INSERT no outbox de matricula_confirmada (vagas, versao do RETURNING)
-- 0 linhas: INSERT no outbox de matricula_recusada (motivo sem_vaga, ou turma_inexistente se a turma não existe)
COMMIT;  -- só depois: ack da mensagem
```

Se o `INSERT` em `matriculas` violar a restrição `UNIQUE`, a transação inteira é desfeita (inclusive o desconto da vaga), e o worker abre uma nova transação:
- se já existe matrícula com o **mesmo `pedido_id`**, é uma reentrega: só dá ack;
- se existe matrícula do aluno na turma com **outro `pedido_id`**, grava `matricula_recusada` com motivo `ja_matriculado` e dá ack. Assim o segundo pedido não fica preso em "em processamento".

### Outbox Relay

Lê as linhas com `publicado_em IS NULL` em ordem de `id`, em lotes, com `SELECT ... FOR UPDATE SKIP LOCKED`, para que duas instâncias nunca peguem a mesma linha. Publica com confirms e grava `publicado_em = now()` na mesma transação do `SELECT`. Em falha, incrementa `tentativas` e tenta de novo com backoff.

### Consulta (read model, ADR-002)

```sql
INSERT INTO turmas_leitura (turma_id, nome, capacidade, vagas_restantes, versao)
VALUES ($1, $2, $3, $4, $5)
ON CONFLICT (turma_id) DO UPDATE
   SET vagas_restantes = CASE WHEN turmas_leitura.versao < EXCLUDED.versao
                              THEN EXCLUDED.vagas_restantes ELSE turmas_leitura.vagas_restantes END,
       versao          = GREATEST(turmas_leitura.versao, EXCLUDED.versao),
       nome            = COALESCE(turmas_leitura.nome, EXCLUDED.nome),
       capacidade      = COALESCE(turmas_leitura.capacidade, EXCLUDED.capacidade),
       atualizado_em   = now();
```

`nome` e `capacidade` só vêm no `turma_aberta`. Se um `matricula_confirmada` chegar antes, a linha é criada sem nome e completada depois.

`pedidos_leitura` recebe um upsert por `pedido_id` a partir de `matricula_confirmada` (`status = confirmada`) e `matricula_recusada` (`status = recusada`, com `motivo`). Depois de gravar, a Consulta atualiza a chave da turma no Redis.

## Redis

| Chave | Dono | Valor e TTL |
| --- | --- | --- |
| `idem:{aluno_id}:{idempotency_key}` | Inscrição | `pedido_id`; `SET NX`, TTL 24 h. Se a publicação falhar, a chave é apagada |
| `rl:{aluno_id}:{epoch_segundo}` | Gateway | contador `INCR`, TTL 2 s |
| `turma:{turma_id}` | Consulta | JSON da turma; TTL `CACHE_TTL_S` ± 20% de jitter |
| `lock:turma:{turma_id}` | Consulta | lock de recomputação; `SET NX PX 200` |

## Variáveis de ambiente

Definidas no `docker-compose.yml`. Cada serviço lê só as que usa.

| Variável | Serviços | Padrão |
| --- | --- | --- |
| `SERVICE_NAME` | todos | nome do serviço |
| `REDIS_URL` | todos | `redis://redis:6379/0` |
| `RABBITMQ_URL` | todos | `amqp://matricula:matricula@rabbitmq:5672/` |
| `DATABASE_URL` | vagas, vagas-worker, outbox-relay (db vagas); consulta (db consulta) | ver compose |
| `JWT_SECRET` | gateway, identidade | `dev-secret-troque-em-producao` |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | todos | `http://jaeger:4317` (usado na rodada 2) |
| `INSCRICAO_URL`, `VAGAS_URL`, `CONSULTA_URL`, `IDENTIDADE_URL` | gateway | `http://<servico>:8000` |
| `BASE_ACADEMICA_URL` | inscricao | `http://base-academica:8000` |
| `BASE_LATENCIA_MS`, `BASE_TAXA_FALHA` | base-academica | `0`, `0` (latência extra em ms e fração de 0 a 1 das requisições que respondem 503; usados nos testes de resiliência) |
| `EMAIL_URL` | notificacao | `http://provedor-email:8000` |
| `RATE_LIMIT_POR_SEGUNDO`, `MAX_EM_VOO`, `BULKHEAD_POR_DESTINO` | gateway | `5`, `200`, `50` |
| `LOAD_SHEDDING` | gateway | `1` (`0` desliga o load shedding; usado na rodada "sem" do critério 3) |
| `CACHE_TTL_S` | consulta | `5` |
| `NOTIFICACAO_RETRY_INTERVALO_S` | notificacao | `5` (segundos; mínimo efetivo 0,2 s) |
| `PREFETCH` | consumidores | `10` |

## Testes

- **Unidade:** `pytest -m "not integracao"`, sem infraestrutura. Rodam no job `test` do CI.
- **Integração:** testes marcados com `@pytest.mark.integracao`. O job `integracao` do CI sobe PostgreSQL, Redis e RabbitMQ com o Compose (o que aplica o schema e a topologia) e roda `pytest -m integracao` em cada serviço, com as URLs apontando para `localhost`. Para rodar localmente: `docker compose up -d --wait postgres redis rabbitmq` e então `pytest -m integracao` na pasta do serviço. Os testes leem `DATABASE_URL`, `REDIS_URL` e `RABBITMQ_URL` do ambiente e, sem elas, usam `localhost` com as credenciais de desenvolvimento (`postgresql://vagas_user:vagas@localhost:5432/vagas`, `postgresql://consulta_user:consulta@localhost:5432/consulta`, `redis://localhost:6379/0`, `amqp://matricula:matricula@localhost:5672/`).
- Cada teste de integração limpa o que criou (por exemplo, `TRUNCATE` das tabelas do próprio serviço ou ids únicos por teste) e não depende da ordem de execução.
- Testes de mensagem validam o JSON contra os schemas em `contracts/mensagens/` (biblioteca `jsonschema`, já em `requirements-dev.txt`).
