# Critério 4 — recuperação após queda no pico

**Resultado: aprovado nesta execução.** Queda real de Inscrição e Vagas worker, com pedidos restantes liberados apenas após confirmação da interrupção.

Execução: `d152af32d515`, em 2026-12-03T16:28:02.689178-03:00. Base de código: `2bda97d` (main após #33). Ambiente local Docker Compose, Python 3.12, uma instância de cada serviço, concorrência 10 e 100 pedidos por cenário. Configurações locais de observabilidade das #15/#16 estavam ativas; o roteiro não depende delas. Limite do Compose: 0,5 CPU e 256 MiB por processo Python. Resultados são desta execução, não uma garantia de latência em qualquer máquina.

Comando reproduzível:

```sh
python tests/resiliencia/executar.py --executar --pedidos 100 --saida /tmp/sigaa-resiliencia.json
```

Metodologia e restauração: [tests/resiliencia/README.md](../../tests/resiliencia/README.md). IDs de turmas e dados de diagnóstico constam no JSON gerado; após sucesso, somente os dados próprios são removidos.

## Inscrição e Vagas worker

| Verificação | Resultado |
| --- | ---: |
| Intenções / pedidos finalmente aceitos | 100 / 100 |
| Respostas transitórias durante indisponibilidade | 80 × HTTP 502 |
| Recuperação até novo commit, incluindo pausa de 2 s | 4.571 s (< 30 s) |
| Matrículas gravadas / confirmações no read model | 100 / 100 |
| Perdidas / duplicadas | 0 / 0 |
| E-mails únicos | 100 |
| Payloads do Outbox validados contra schemas | 101 |

O ensaio executa `kill -s SIGKILL inscricao vagas-worker` no meio da carga e depois `start`. A recuperação medida inclui a intervenção explícita de reiniciar esses processos; não afirma que o Compose reinicia automaticamente um container interrompido pelo operador. Retentativas preservam a chave original, inclusive quando uma resposta poderia ter sido perdida depois do aceite. A conferência final compara todos os IDs aceitos com o banco e exige saldo zero, sem duplicação por aluno.

## Falha do RabbitMQ

| Verificação | Resultado |
| --- | ---: |
| Pedidos finalmente aceitos / matrículas | 100 / 100 |
| Respostas transitórias | 141 × HTTP 503 |
| Evento sentinela pendente com broker parado | 1 |
| Recuperação da sentinela no read model após `start rabbitmq` | 3.253 s |
| Perdidas / duplicadas | 0 / 0 |
| E-mails únicos | 100 |

Apenas o broker é reiniciado nesse cenário. Outbox Relay e consumidores se reconectam sem reinício manual. A sentinela é criada pelo Gateway enquanto o broker está parado; sua linha pendente comprova a indisponibilidade real, e sua projeção posterior comprova a retomada do relay e da Consulta. Os pedidos restantes só são liberados após `stop rabbitmq` terminar.

Não se exige 95% de sucesso HTTP inicial durante a queda da própria entrada/broker: indisponibilidades são registradas e retentadas. A meta ≥95% pertence ao critério 5, que isola a falha do e-mail.
