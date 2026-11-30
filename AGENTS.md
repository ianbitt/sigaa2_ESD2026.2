# Instruções para agentes de código (e para humanos)

Projeto: **Matrícula Escalável**, um sistema distribuído de matrícula em disciplinas resistente a picos de acesso (UFPB, Engenharia de Sistemas Distribuídos 2026.2). Leia o `README.md` para o problema e os critérios de sucesso. Leia `docs/adr/` para as decisões.

## Antes de escrever código

1. Leia a issue inteira: `gh issue view <número>`. Ela diz o objetivo, os arquivos que você pode tocar e os critérios de aceite.
2. Leia `docs/contratos.md`. É a fonte única de verdade de rotas, mensagens, filas, tabelas, chaves do Redis, variáveis e portas.
3. Leia o `AGENTS.md` da pasta do serviço (`services/<servico>/AGENTS.md`).

Se o contrato não cobre algo de que você precisa, **pare e comente na issue**. Não invente formato de mensagem, nome de fila, coluna ou rota. Mudar um contrato é um PR separado, revisado pelos três integrantes.

## Escopo de um PR

- Um PR por issue, numa branch própria, com `Closes #<número>` na descrição.
- Toque só nos arquivos que a issue lista. Em particular, **não edite** `docker-compose.yml`, `infra/`, `contracts/`, `docs/contratos.md`, `.github/` nem a pasta de outro serviço, a menos que a issue mande.
- Vários agentes trabalham ao mesmo tempo em issues diferentes. Respeitar o escopo é o que evita conflito de merge.
- As dependências Python de cada serviço já estão no `requirements.txt` dele. Só adicione uma nova se for indispensável, e explique no PR.

## Regras de código

- Python 3.12, FastAPI, código assíncrono. Use só clientes assíncronos: `asyncpg`, `aio-pika`, `redis.asyncio`, `httpx.AsyncClient`. Nunca faça chamada bloqueante dentro de `async def`.
- Configuração só por variável de ambiente (lista em `docs/contratos.md`), com os padrões do Compose.
- Todo serviço mantém `GET /health` e `GET /metrics`. Workers rodam o consumidor numa task iniciada no `lifespan` do FastAPI.
- Mensageria: nunca declare fila ou exchange (a topologia está em `infra/rabbitmq/definitions.json`). Publique com publisher confirms, consuma com ack manual depois de gravar o efeito, e siga as regras de retry e DLQ de `docs/contratos.md`.
- Todo consumidor é idempotente: a entrega é at-least-once.
- SQL parametrizado (`$1`, `$2`), nunca concatenação de strings.
- Comentários explicam o *porquê* (uma restrição, uma decisão incomum), não o que a linha faz. Código, nomes e mensagens em português, como no resto do repositório.

## Testes (obrigatórios em todo PR)

- **Unidade:** lógica pura, sem infraestrutura. Roda com `pytest -m "not integracao"`.
- **Integração:** marque com `@pytest.mark.integracao`. Usa PostgreSQL, Redis e RabbitMQ reais. Localmente: `docker compose up -d --wait postgres redis rabbitmq` e depois `pytest -m integracao` na pasta do serviço. Cada teste limpa o que criou e não depende da ordem.
- Mensagens produzidas ou consumidas são validadas contra `contracts/mensagens/*.schema.json`, e os exemplos de `contracts/exemplos/` servem de fixture.
- Antes de abrir o PR, rode na raiz `ruff check .` e `ruff format --check .`, e na pasta do serviço `pytest`. O CI roda lint, unidade, integração e sobe o Compose inteiro.

## Descrição do PR

- O que foi feito e como os critérios de aceite da issue foram verificados (comandos e saída resumida).
- **Uso de IA:** qual ferramenta, o que ela gerou e o que foi corrigido ou descartado na revisão. A seção "Ferramentas de IA utilizadas" do README é obrigatória na entrega, e estas descrições alimentam essa seção.
- Todo PR é revisado por pelo menos um integrante antes do merge, e só entra com o CI verde.

## Mapa do repositório

| Caminho | O que é |
| --- | --- |
| `services/<servico>/` | Um serviço FastAPI por pasta, com `app/`, `tests/`, `Dockerfile`, `requirements.txt` e `AGENTS.md` |
| `docs/contratos.md` | Contratos entre serviços |
| `contracts/` | JSON Schemas e exemplos das mensagens |
| `infra/postgres/` | Schema dos databases `vagas` e `consulta` |
| `infra/rabbitmq/` | Topologia do RabbitMQ |
| `docs/adr/` | Decisões arquiteturais (ADR-001: transação de matrícula; ADR-002: read model da Consulta) |
| `docs/padroes.md`, `docs/stack.md` | Padrões aplicados e justificativa da stack |
