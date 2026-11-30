# Vagas (API e worker)

- **Dono:** Daniel Victor Carneiro Brandão da Costa
- **Padrões:** Competing Consumers, Idempotência (UNIQUE), Transactional Outbox (escrita)
- **Issues:** label `servico:vagas` no GitHub

Siga também o `AGENTS.md` da raiz do repositório.

## Responsabilidade

Dono da escrita de matrícula (ADR-001). A API abre turmas. O worker (`app.worker:app`, serviço `vagas-worker` no Compose, escalável) consome `matriculas.pedidos` e executa a transação que desconta a vaga, grava a matrícula e o evento no outbox.

## Contrato que este serviço implementa

Seções de `docs/contratos.md`:

- Banco de dados (Transação do Vagas worker)
- Mensageria (`pedido_matricula`, `turma_aberta`, `matricula_confirmada`, `matricula_recusada`)
- API interna dos serviços (Vagas)

## Arquivos por issue

Para que as issues desta pasta rodem em paralelo sem conflito, cada uma fica nos seus arquivos:

| Arquivos | Trabalho |
| --- | --- |
| `app/main.py`, `app/turmas.py` | Rodada 1, API: `POST /turmas` grava a turma e o `turma_aberta` no outbox numa transação |
| `app/worker.py`, `app/processador.py` | Rodada 1, worker: consumidor e transação do ADR-001. Cada processo cria o próprio pool `asyncpg` no lifespan |

## Testes mínimos

- **concorrência (critério 1):** 500 pedidos para uma turma com 200 vagas, processados em paralelo, resultam em exatamente 200 matrículas, 300 recusas `sem_vaga` e `vagas = 0`
- reentrega do mesmo pedido não duplica nada
- outro `pedido_id` do mesmo aluno na mesma turma gera `matricula_recusada` com `ja_matriculado` e devolve a vaga
- turma inexistente gera `turma_inexistente`
- o ack só acontece depois do `COMMIT`; mensagem inválida vai para a DLQ com `nack(requeue=False)`
- os payloads gravados no outbox validam contra os schemas

## Cuidados

- A API e o worker usam a mesma imagem e o mesmo `requirements.txt`; não edite os arquivos um do outro.
- Não use `SELECT ... FOR UPDATE` + `UPDATE`: o `UPDATE` condicional resolve em um comando (ADR-001).
