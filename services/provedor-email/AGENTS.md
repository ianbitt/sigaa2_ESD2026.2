# Provedor de E-mail (simulado)

- **Dono:** Davi Nasiasene Amorim
- **Padrões:** (sistema externo simulado)
- **Issues:** label `servico:provedor-email` no GitHub

Siga também o `AGENTS.md` da raiz do repositório.

## Responsabilidade

Simula o serviço de e-mail. Guarda os e-mails em memória e pode ser colocado fora do ar em tempo de execução, para os testes do Circuit Breaker e de resiliência.

## Contrato que este serviço implementa

Seções de `docs/contratos.md`:

- API interna dos serviços (Provedor de E-mail)

## Arquivos por issue

Para que as issues desta pasta rodem em paralelo sem conflito, cada uma fica nos seus arquivos:

| Arquivos | Trabalho |
| --- | --- |
| `app/main.py` | Rodada 1: `POST /emails`, `GET /emails`, `POST /admin/modo` |

## Testes mínimos

- mesma `chave_idempotencia` não duplica o e-mail
- em modo `fora`, `POST /emails` responde 503; de volta ao `normal`, aceita de novo
- `taxa_falha` e `latencia_ms` são aplicadas

## Cuidados

- O estado fica em memória do processo: rode uma instância só.
