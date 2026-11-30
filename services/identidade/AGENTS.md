# Identidade (simulado)

- **Dono:** Ian Rocha Bittencourt
- **Padrões:** (sistema externo simulado)
- **Issues:** label `servico:identidade` no GitHub

Siga também o `AGENTS.md` da raiz do repositório.

## Responsabilidade

Simula o login institucional: `POST /login` emite um JWT HS256 com `sub`, `role`, `iss` e `exp`.

## Contrato que este serviço implementa

Seções de `docs/contratos.md`:

- Autenticação (JWT)
- API interna dos serviços (Identidade)

## Arquivos por issue

Para que as issues desta pasta rodem em paralelo sem conflito, cada uma fica nos seus arquivos:

| Arquivos | Trabalho |
| --- | --- |
| `app/main.py`, `app/tokens.py` | Rodada 1: rota de login e emissão do token |

## Testes mínimos

- `aluno0042` / `123456` recebe role `aluno`; `coord` / `123456` recebe `coordenacao`; senha errada recebe 401
- o token decodifica com `JWT_SECRET` e expira em 1 hora

## Cuidados

- Não há banco: a regra de usuários é a do contrato, para permitir testes de carga com milhares de alunos.
