# ADR-004: Mensageria com RabbitMQ e entrega at-least-once (Outbox, consumidores idempotentes, retry, DLQ e Circuit Breaker)

- **Status:** Aceito em 03/12/2026, depois dos ensaios de queda dos critérios 4 e 5: nenhuma matrícula perdida ou duplicada com a Inscrição, o Vagas worker ou o RabbitMQ derrubados, e nenhum e-mail perdido ou duplicado com o provedor de e-mail fora ([critério 4](../resultados/criterio-4.md), [critério 5](../resultados/criterio-5.md))
- **Data:** 06/11/2026 (RabbitMQ, na [stack](../stack.md) do Projeto 02); 30/11/2026 (regras de entrega no [contrato](../contratos.md#mensageria-rabbitmq), PR #1); implementado em 03/12/2026 (PRs #26, #27, #30 e #31)
- **Decisores:** Daniel Victor Carneiro Brandão da Costa, Davi Nasiasene Amorim, Ian Rocha Bittencourt

## Contexto

O [ADR-001](0001-vagas-dono-da-escrita-de-matricula.md) faz a matrícula de forma assíncrona: a Inscrição responde `202` e publica o pedido numa fila, e o Vagas worker decide depois. O resultado precisa chegar à Consulta (read model, [ADR-002](0002-read-model-proprio-da-consulta.md)) e à Notificação (e-mail). Em todo esse caminho há processos que podem cair no meio do trabalho: a Inscrição, os workers, o relay, o broker e o provedor de e-mail. Os critérios 4 e 5 pedem que nada se perca nem se duplique nessas quedas, e que a matrícula continue funcionando com o e-mail fora do ar.

Entrega "exatamente uma vez" não existe entre sistemas que podem cair entre fazer o efeito e confirmar a mensagem. Sobram duas escolhas: perder mensagens (at-most-once) ou repetir mensagens (at-least-once) e fazer quem consome tolerar a repetição.

## Decisão

**Entrega at-least-once em todo o caminho, com todo consumidor idempotente.** As peças:

### Broker: RabbitMQ 4 com filas quorum

- Fila de trabalho `matriculas.pedidos` (Competing Consumers) e exchange topic `matriculas.eventos`, que distribui `turma_aberta`, `matricula_confirmada` e `matricula_recusada` para `consulta.eventos` e `notificacao.eventos`.
- Todas as filas são quorum, com `x-delivery-limit: 5` e dead-letter para `<fila>.dlq` pelo exchange `matriculas.dlx`.
- **Nenhum serviço declara fila ou exchange:** a topologia inteira está em `infra/rabbitmq/definitions.json`, carregada no boot. Isso evita o `PRECONDITION_FAILED` de dois serviços declarando a mesma fila com argumentos diferentes.
- Mensagens persistentes, **publisher confirms** em toda publicação (só conta como publicado depois do ack do broker) e **ack manual** depois que o efeito foi gravado.

### Produtores: nada é publicado sem estar gravado, nada é gravado sem ser publicado

- **Inscrição:** reserva a chave de idempotência no Redis (`SET NX`, 24 h), publica o pedido com confirms e `mandatory`, e só então responde `202`. Se a publicação falhar ou passar de 2 s, apaga a chave e responde `503`, para o aluno tentar de novo com a mesma chave sem receber o `pedido_id` de um pedido que nunca entrou na fila.
- **Vagas (worker e API): Transactional Outbox.** O evento é gravado na tabela `outbox` na mesma transação da matrícula ou da turma ([ADR-001](0001-vagas-dono-da-escrita-de-matricula.md)). Não há dupla escrita banco + broker.
- **Outbox Relay:** lê as linhas não publicadas em ordem, em lotes, com `SELECT ... FOR UPDATE SKIP LOCKED` (duas instâncias nunca pegam a mesma linha), publica com confirms e grava `publicado_em` na mesma transação do `SELECT`. Se o broker falhar, incrementa `tentativas`, faz backoff exponencial até 30 s e tenta de novo. Se o relay cair depois de publicar e antes do `COMMIT`, a linha é publicada de novo: é aí que nasce a duplicata que os consumidores precisam tolerar.

### Consumidores idempotentes

| Consumidor | Como uma reentrega é absorvida |
| --- | --- |
| Vagas worker | `UNIQUE (aluno_id, turma_id)` em `matriculas`: na violação, a transação inteira é desfeita; se a matrícula existente é do mesmo `pedido_id`, é reentrega e só dá ack. O `evento_id` do outbox é determinístico (`uuid5(pedido_id, tipo)`) com `UNIQUE` e `ON CONFLICT DO NOTHING`, então a reentrega não gera um segundo evento |
| Consulta | Só aplica o evento se a `versao` dele for maior que a guardada ([ADR-002](0002-read-model-proprio-da-consulta.md)); repetidos e fora de ordem não mudam o read model |
| Notificação | Envia o e-mail com `chave_idempotencia = evento_id`; o provedor não duplica o e-mail com a mesma chave |

### Retry e DLQ

- **Falha permanente** (JSON inválido, schema errado): `nack(requeue=False)`, e a mensagem vai na hora para a DLQ.
- **Falha temporária** (banco fora, por exemplo): o consumidor tenta de novo **dentro do próprio processo**, com backoff, até 5 vezes, e só então faz `nack(requeue=False)`.
- **Por que não `nack(requeue=True)`:** no teste do contrato (PR #1), no RabbitMQ 4.4, `requeue=True` não contou para o `x-delivery-limit`, e a mensagem voltaria para a fila sem fim. O `x-delivery-limit: 5` continua valendo para o caso em que o consumidor cai sem dar ack repetidamente.

### Notificação: Circuit Breaker e fila de retry persistente

- Até 5 tentativas no processo, com backoff exponencial, atrás de um **Circuit Breaker** (`services/notificacao/app/circuit_breaker.py`): abre depois de 3 falhas seguidas, espera 5 s e passa a meio-aberto; uma falha em meio-aberto reabre.
- Esgotadas as tentativas, ou com o circuito já aberto, o evento é publicado com confirms na fila `notificacao.eventos.retry`, e só depois a mensagem original recebe ack. A fila de retry não tem TTL nem limite de ciclos: um provedor fora por horas não manda e-mails válidos para a DLQ.
- O retry é drenado depois de um envio bem-sucedido ou a cada `NOTIFICACAO_RETRY_INTERVALO_S` (5 s), num único processamento serial que compartilha o mesmo Circuit Breaker.

## Alternativas consideradas

| Alternativa | Motivo do descarte |
| --- | --- |
| Kafka | Log de eventos com partições: mais pesado de operar e otimizado para replay, que não é requisito. O que o sistema precisa é fila de trabalho com ack por mensagem, reentrega quando um worker cai e dead-letter nativo ([stack](../stack.md)) |
| Redis Streams | Menos recursos de roteamento e de DLQ |
| Publicar no broker direto da transação do Vagas (sem Outbox) | Dupla escrita: se o broker falha depois do `COMMIT`, a matrícula existe e o evento se perde; se publica antes, o evento pode sair de uma transação desfeita |
| Inbox (tabela de mensagens já processadas em cada consumidor) | A idempotência já sai do próprio dado: `UNIQUE` no Vagas, `versao` na Consulta, `chave_idempotencia` no provedor ([padrões descartados](../padroes.md#padrões-considerados-e-descartados)) |
| Retry com `nack(requeue=True)` | No RabbitMQ 4 não conta para o limite de entregas: uma mensagem com defeito giraria para sempre |
| Retry da Notificação com fila de atraso (TTL + dead-letter de volta) | Exigiria filas por intervalo e um limite de ciclos; a fila de retry drenada pelo próprio consumidor, com o Circuit Breaker, ficou mais simples de testar |
| Enviar o e-mail dentro da transação de matrícula | Acoplaria a matrícula à disponibilidade do provedor, o oposto do critério 5 |

## Consequências

**Positivas**
- **Critério 4:** com `SIGKILL` na Inscrição e no Vagas worker no meio da carga, 100 de 100 pedidos aceitos com novas tentativas, 100 matrículas, nenhuma perdida ou duplicada e recuperação em 4,6 s. Com o RabbitMQ parado, a Inscrição respondeu 503 (141 respostas transitórias), um evento ficou pendente no outbox e chegou ao read model 3,3 s depois da volta do broker, sem reiniciar o relay nem os consumidores ([critério 4](../resultados/criterio-4.md)).
- **Critério 5:** com o provedor de e-mail fora durante toda a carga, 100% dos pedidos receberam 202 na primeira tentativa, 100 matrículas foram confirmadas e os 100 e-mails chegaram uma única vez 1,8 s depois da recuperação, sem novos pedidos para disparar o reenvio ([critério 5](../resultados/criterio-5.md)).
- **Critério 1:** em todas as execuções, o outbox tem exatamente uma decisão para cada pedido aceito (5.000 de 5.000), mesmo com 4 workers disputando a fila ([critério 1](../resultados/criterio-1.md)).

**Negativas**
- **Duplicatas são normais e todo consumidor precisa tratá-las.** Um consumidor novo que esqueça a idempotência quebra a garantia sem nenhum erro visível.
- **Consistência eventual** entre o `202` e o resultado: o aluno consulta "em processamento" até o evento chegar à Consulta.
- **Mais peças:** tabela de outbox, relay, sete filas (três de trabalho, três DLQs e o retry), configuração de confirms e o Circuit Breaker. A topologia centralizada exige importar as definições quando uma fila nova é adicionada a um ambiente existente.
- **A DLQ não é consumida automaticamente:** mensagens que chegam lá precisam de investigação manual.
- **A ordem entre eventos não é garantida**, só tolerada (pela `versao` na Consulta).
- **O trace se divide no Outbox:** a linha do outbox não guarda o contexto do trace, e o relay começa um trace novo ([ADR-005](0005-observabilidade-opentelemetry-jaeger-prometheus.md)).
- Os ensaios dos critérios 4 e 5 usaram 100 pedidos com concorrência 10, não a carga de 5.000 alunos.

## ADRs relacionados

- **ADR-001:** a transação do Vagas grava o evento no Outbox; o `UNIQUE (aluno_id, turma_id)` é a idempotência do worker.
- **ADR-002:** a `versao` no evento é a idempotência da Consulta.
- **ADR-003:** com o RabbitMQ fora, a Inscrição responde 503 e o Gateway repassa; as proteções do Gateway limitam quanta carga chega à fila.
- **ADR-005:** o contexto do trace atravessa o RabbitMQ pelos headers AMQP, mas não atravessa o Outbox.
