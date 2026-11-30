# Outbox Relay

- **Dono:** Davi Nasiasene Amorim
- **Padrões:** Transactional Outbox + Retry
- **Issues:** label `servico:outbox-relay` no GitHub

Siga também o `AGENTS.md` da raiz do repositório.

## Responsabilidade

Lê a tabela `outbox` do database `vagas` e publica cada evento no exchange `matriculas.eventos`, com a routing key igual ao `tipo`. Pode rodar com mais de uma instância.

## Contrato que este serviço implementa

Seções de `docs/contratos.md`:

- Banco de dados (Outbox Relay)
- Mensageria (eventos)

## Arquivos por issue

Para que as issues desta pasta rodem em paralelo sem conflito, cada uma fica nos seus arquivos:

| Arquivos | Trabalho |
| --- | --- |
| `app/main.py`, `app/relay.py` | Rodada 1: laço de leitura em lotes com `FOR UPDATE SKIP LOCKED`, publicação com confirms, `publicado_em` e backoff |

## Testes mínimos

- duas instâncias em paralelo nunca publicam a mesma linha
- com o broker fora, as linhas continuam pendentes, `tentativas` sobe e tudo é publicado na volta
- publica o `payload` sem alterar, com `message_id` = `evento_id`
- a ordem de publicação segue o `id`

## Cuidados

- Só marque `publicado_em` depois da confirmação do broker, dentro da mesma transação do `SELECT`.
- Evite laço ocupado: espere um intervalo curto quando não houver linhas pendentes.
