# Notificação

- **Dono:** Davi Nasiasene Amorim
- **Padrões:** Circuit Breaker, Retry/DLQ
- **Issues:** label `servico:notificacao` no GitHub

Siga também o `AGENTS.md` da raiz do repositório.

## Responsabilidade

Consome `notificacao.eventos` e envia o e-mail de confirmação ou recusa pelo Provedor de E-mail, protegido por Circuit Breaker.

## Contrato que este serviço implementa

Seções de `docs/contratos.md`:

- Mensageria (fila `notificacao.eventos`)
- API interna dos serviços (Provedor de E-mail)

## Arquivos por issue

Para que as issues desta pasta rodem em paralelo sem conflito, cada uma fica nos seus arquivos:

| Arquivos | Trabalho |
| --- | --- |
| `app/main.py`, `app/consumidor.py`, `app/circuit_breaker.py`, `app/email.py` | Rodada 1: consumidor, cliente do provedor, Circuit Breaker (fechado, aberto, meio-aberto), retry com backoff e DLQ |

## Testes mínimos

- com o provedor em modo `fora`, o breaker abre, as mensagens ficam na fila sem ack e são entregues quando o provedor volta (critério 5)
- evento repetido não gera dois e-mails (`chave_idempotencia` = `evento_id`)
- falha permanente vai para a DLQ com `nack(requeue=False)`
- estados do Circuit Breaker testados como unidade

## Cuidados

- Com o breaker aberto, pare de consumir (ou não dê ack) em vez de jogar a mensagem na DLQ: o objetivo é entregar depois.
- Exponha o estado do breaker em `/metrics`, para aparecer no Grafana.
