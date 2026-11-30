# Gateway

- **Dono:** Ian Rocha Bittencourt
- **Padrões:** Rate Limit + Load Shedding, Bulkhead
- **Issues:** label `servico:gateway` no GitHub

Siga também o `AGENTS.md` da raiz do repositório.

## Responsabilidade

Entrada única do sistema. Valida o JWT, aplica rate limit por aluno, load shedding e bulkhead por destino, e encaminha cada rota pública ao serviço interno.

## Contrato que este serviço implementa

Seções de `docs/contratos.md`:

- Autenticação (JWT)
- API pública (Gateway)
- Redis (chave `rl:`)
- Variáveis de ambiente

## Arquivos por issue

Para que as issues desta pasta rodem em paralelo sem conflito, cada uma fica nos seus arquivos:

| Arquivos | Trabalho |
| --- | --- |
| `app/main.py`, `app/auth.py`, `app/rotas.py` | Rodada 1: validação do JWT, checagem de role e encaminhamento com `httpx.AsyncClient` (um cliente por destino, criado no lifespan) |
| `app/protecao.py` | Rodada 2: middleware de rate limit (429), load shedding (503) e bulkhead por destino (503) |

## Testes mínimos

- 401 sem token ou com token expirado; 403 para aluno em `POST /turmas`
- o Gateway repassa `X-Usuario-Id`, `X-Usuario-Role` e `Idempotency-Key` (teste com `httpx.MockTransport`)
- destino fora ou com timeout vira 502 `servico_indisponivel`

## Cuidados

- O segredo vem de `JWT_SECRET`; nunca escreva um segredo fixo no código.
- O load shedding conta requisições em voo **por processo**; documente isso no PR.
