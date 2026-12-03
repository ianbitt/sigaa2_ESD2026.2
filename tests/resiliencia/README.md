# Testes de resiliência — critérios 4 e 5

Executar **somente no Compose local dedicado a testes**, sem outros testes/cargas simultâneos. O script interrompe Inscrição, Vagas worker, RabbitMQ e Notificação e altera o modo do Provedor. Espera uma instância ativa de cada serviço e provedor inicialmente normal. Não apaga volumes nem purga filas; restaura os serviços interrompidos em `finally`.

## Execução

Na raiz do repositório, com Python 3.12 e Docker Compose:

```sh
python3.12 -m venv /tmp/sigaa-resiliencia-venv
/tmp/sigaa-resiliencia-venv/bin/pip install -r tests/resiliencia/requirements.txt -r requirements-dev.txt
docker compose up -d --build --wait
/tmp/sigaa-resiliencia-venv/bin/python -m pytest tests/resiliencia -q
/tmp/sigaa-resiliencia-venv/bin/python tests/resiliencia/executar.py \
  --executar --cenario todos --pedidos 100 --saida /tmp/sigaa-resiliencia.json
```

`--executar` é obrigatório para evitar quedas acidentais ao apenas consultar o programa. `--cenario` aceita `criterio4`, `broker`, `criterio5` ou `todos`. O código de saída é diferente de zero quando qualquer assertiva/timeout falha; o JSON registra erro e turmas usadas. `--pedidos` deve ser pelo menos 10; 100 é o ensaio padrão, com concorrência 10.

Variáveis opcionais: `GATEWAY_URL`, `PROVEDOR_EMAIL_URL`, `VAGAS_DATABASE_URL`, `CONSULTA_DATABASE_URL`, `REDIS_URL`. Os padrões são as portas e credenciais locais de desenvolvimento do contrato. O alvo dos comandos de falha é o projeto do `docker-compose.yml` da raiz; não aponte URLs para um ambiente diferente.

## O que é comprovado

- **Critério 4:** prepara alunos elegíveis e turma com capacidade suficiente; inicia carga pelo Gateway. Ao atingir um terço dos envios, segura os demais, executa `docker compose kill -s SIGKILL inscricao vagas-worker` e libera a carga restante com os processos já parados. Espera 2 s e executa `start`. Mede do início da interrupção até o primeiro novo commit de matrícula depois da retomada, incluindo a pausa e o tempo dos comandos. Exige menos de 30 s; depois aguarda e confere todo o lote.
- **Broker:** pausa a carga restante até o `stop rabbitmq` terminar. Cria uma turma sentinela pelo Gateway e comprova sua linha pendente no Outbox durante a indisponibilidade. Após 3 s inicia apenas o broker; espera a sentinela aparecer no read model, sem reiniciar relay ou consumidores. Mede essa retomada desde o início do `start`, com teto de espera de 60 s. Depois confere todo o lote e os e-mails.
- **Critério 5:** coloca o Provedor em `fora`, envia a carga e verifica as matrículas enquanto os e-mails ainda não foram entregues. Exige ≥95% de HTTP 202 **na primeira tentativa**, sem contar retentativa como sucesso inicial. Mantém a falha por mais 8 s, reinicia a Notificação para exercitar persistência e retorna o provedor a `normal`. Sem novos pedidos, exige um e-mail por aluno com a chave do evento esperado.
- Em todos os cenários, cada intenção de matrícula mantém a mesma `Idempotency-Key` em timeouts e respostas 429/502/503/504. 4xx permanentes falham imediatamente. Retentativas têm teto de 60 s e são contabilizadas separadamente.
- O banco deve conter exatamente os IDs aceitos, um por aluno, sem perdas, duplicações ou vagas negativas. Consulta deve refletir todas as confirmações. Payloads do Outbox validam contra os schemas do contrato, e não pode sobrar evento próprio pendente. O provedor deve conter exatamente um e-mail por aluno.

## Isolamento e recuperação

Turmas, alunos e chaves são únicos por execução. Após sucesso, remove somente linhas e chaves da execução, depois de confirmar processamento e e-mails. E-mails do simulador ficam em memória até seu reinício; não há rota de exclusão no contrato. Em falha, preserva dados para diagnóstico, identificados no JSON. Não trunque bancos ou purgue filas de outros trabalhos.

A carga usa `TaskGroup`: erro em um envio cancela os irmãos, evitando carga órfã durante a restauração. Cada cenário tenta restaurar os serviços em `finally`. Se a máquina/Docker cair ou o processo for morto à força, restaure manualmente:

```sh
docker compose start rabbitmq inscricao vagas-worker notificacao
curl --fail -X POST http://localhost:8008/admin/modo \
  -H 'Content-Type: application/json' -d '{"modo":"normal","taxa_falha":0,"latencia_ms":0}'
docker compose up -d --wait
```

O script não altera o código dos serviços nem depende de OpenTelemetry/Grafana. Os testes de falha não fazem parte do CI existente: são executados explicitamente, pois interrompem containers. O CI continua rodando os testes de serviço e ponta a ponta. Os resultados medidos estão em `docs/resultados/criterio-4.md` e `criterio-5.md`; JSON adicional pode ser salvo com `--saida` na pasta central de documentação.
