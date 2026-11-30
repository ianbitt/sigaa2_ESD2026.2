# Inscrição

- **Dono:** Daniel Victor Carneiro Brandão da Costa
- **Padrões:** Idempotência, Queue (produtor)
- **Issues:** label `servico:inscricao` no GitHub

Siga também o `AGENTS.md` da raiz do repositório.

## Responsabilidade

Recebe o pedido de matrícula, verifica o pré-requisito na Base Acadêmica, garante a idempotência pelo `Idempotency-Key`, publica o pedido na fila `matriculas.pedidos` e responde 202. Não escreve em banco.

## Contrato que este serviço implementa

Seções de `docs/contratos.md`:

- API interna dos serviços (Inscrição e Base Acadêmica)
- Mensageria (`pedido_matricula`)
- Redis (chave `idem:`)

## Arquivos por issue

Para que as issues desta pasta rodem em paralelo sem conflito, cada uma fica nos seus arquivos:

| Arquivos | Trabalho |
| --- | --- |
| `app/main.py`, `app/matriculas.py`, `app/fila.py` | Rodada 1: rota `POST /matriculas`, cliente da Base Acadêmica com timeout, idempotência e publicação com publisher confirms |

## Testes mínimos

- o mesmo `Idempotency-Key` duas vezes devolve o mesmo `pedido_id` e publica uma única mensagem
- aluno não elegível recebe 422 `prerequisito_pendente`
- Base Acadêmica fora ou lenta: resposta 503 rápida, sem publicar
- se a publicação falhar, a chave `idem:` é apagada e a resposta é 503
- a mensagem publicada valida contra `contracts/mensagens/pedido_matricula.schema.json`

## Cuidados

- Crie a conexão com o RabbitMQ e o canal com confirms uma vez, no lifespan, e não a cada requisição.
- Timeout curto para a Base Acadêmica (por exemplo, 500 ms): ela fica no caminho de toda matrícula.
