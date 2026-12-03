# Critério 5 — matrículas continuam durante queda do e-mail

**Resultado: aprovado nesta execução.** Provedor em modo `fora` durante toda a carga; reinício da Notificação antes da recuperação.

Execução: `d152af32d515`, em 2026-12-03T16:28:02.689178-03:00. Base de código: `2bda97d` (main após #33). Ambiente local Docker Compose, Python 3.12, uma instância de cada serviço, concorrência 10 e 100 pedidos por cenário. Configurações locais de observabilidade das #15/#16 estavam ativas; o roteiro não depende delas. Limite do Compose: 0,5 CPU e 256 MiB por processo Python. Resultados são desta execução, não uma garantia de latência em qualquer máquina.

Comando reproduzível:

```sh
python tests/resiliencia/executar.py --executar --pedidos 100 --saida /tmp/sigaa-resiliencia.json
```

Metodologia e restauração: [tests/resiliencia/README.md](../../tests/resiliencia/README.md). IDs de turmas e dados de diagnóstico constam no JSON gerado; após sucesso, somente os dados próprios são removidos.

| Verificação | Resultado |
| --- | ---: |
| Pedidos | 100 |
| HTTP 202 na primeira tentativa | 100/100 (100%, meta ≥95%) |
| Matrículas confirmadas enquanto provedor estava fora | 100 |
| E-mails recebidos antes da recuperação | 0 |
| Matrículas perdidas / duplicadas | 0 / 0 |
| E-mails únicos após recuperação | 100 |
| Tempo de recuperação dos e-mails | 1.784 s |
| Eventos próprios pendentes ao final | 0 |
| Payloads validados contra schemas | 101 |

Depois de conferir o banco com o provedor ainda fora, o ensaio mantém a falha por mais 8 s, para atravessar as retentativas imediatas. Executa `stop` e `start` da Notificação e só então retorna o provedor a `normal`. Não produz novos pedidos para disparar a recuperação: todas as notificações pendentes chegam pelo processamento periódico/reentrega persistente.

A chave de cada e-mail precisa ser o UUID determinístico de `matricula_confirmada` derivado do `pedido_id`; a lista por aluno precisa conter exatamente um e-mail. A taxa de sucesso usa exclusivamente a primeira resposta de cada pedido, não o sucesso após retentativas.

O ensaio usa capacidade igual ao total de pedidos para isolar a falha do e-mail. Disputa por vagas e respostas `sem_vaga` são cobertas pelos testes do Vagas e pelos cenários de carga próprios, não por esta medição. Não altera a regra de retry/DLQ do contrato.
