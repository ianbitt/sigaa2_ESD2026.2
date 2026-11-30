# Base Acadêmica (simulado)

- **Dono:** Daniel Victor Carneiro Brandão da Costa
- **Padrões:** (sistema externo simulado)
- **Issues:** label `servico:base-academica` no GitHub

Siga também o `AGENTS.md` da raiz do repositório.

## Responsabilidade

Simula o SIGAA: diz se um aluno cumpre o pré-requisito de uma turma.

## Contrato que este serviço implementa

Seções de `docs/contratos.md`:

- API interna dos serviços (Base Acadêmica)

## Arquivos por issue

Para que as issues desta pasta rodem em paralelo sem conflito, cada uma fica nos seus arquivos:

| Arquivos | Trabalho |
| --- | --- |
| `app/main.py` | Rodada 1: rota de elegibilidade, com latência e taxa de falha configuráveis (`BASE_LATENCIA_MS`, `BASE_TAXA_FALHA`) para os testes de resiliência |

## Testes mínimos

- aluno com id terminado em `9` não é elegível; os demais são
- com `BASE_TAXA_FALHA=1`, responde 503

## Cuidados

- Use `asyncio.sleep` para simular latência, nunca `time.sleep`.
