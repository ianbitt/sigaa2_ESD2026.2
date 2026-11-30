# Consulta

- **Dono:** Ian Rocha Bittencourt
- **Padrões:** CQRS + Cache-Aside
- **Issues:** label `servico:consulta` no GitHub

Siga também o `AGENTS.md` da raiz do repositório.

## Responsabilidade

Mantém o read model (database `consulta`) a partir dos eventos e responde às consultas de turmas e de status de pedido, com Cache-Aside no Redis (ADR-002).

## Contrato que este serviço implementa

Seções de `docs/contratos.md`:

- Banco de dados (Consulta)
- Mensageria (fila `consulta.eventos`)
- API interna dos serviços (Consulta)
- Redis (chaves `turma:` e `lock:turma:`)

## Arquivos por issue

Para que as issues desta pasta rodem em paralelo sem conflito, cada uma fica nos seus arquivos:

| Arquivos | Trabalho |
| --- | --- |
| `app/consumidor.py` | Rodada 1: consumidor de `consulta.eventos`, upsert com `versao` e `pedidos_leitura`; iniciado no lifespan em `app/main.py` |
| `app/rotas.py`, `app/cache.py` | Rodada 1: rotas `GET /turmas`, `GET /turmas/{id}`, `GET /matriculas/{pedido_id}`, Cache-Aside com lock de recomputação, TTL com jitter e aquecimento no `turma_aberta` |

## Testes mínimos

- evento repetido e evento com `versao` menor não alteram o read model
- `matricula_confirmada` antes do `turma_aberta` cria a linha, que depois é completada com o nome
- pedido inexistente responde `em_processamento`; pedido de outro aluno responde 404
- com 100 requisições simultâneas e cache vazio, só uma vai ao PostgreSQL (lock)

## Cuidados

- As duas issues desta pasta mexem em `app/main.py` só para registrar o consumidor e o router; mantenha essa mudança mínima.
- Depois de aplicar um evento, atualize a chave do Redis com o novo valor (não basta apagar), para reduzir os misses no pico.
