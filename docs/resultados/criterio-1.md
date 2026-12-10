# Critério 1 sob carga: zero overbooking e zero duplicata

> Critério de sucesso 1 (README): com 5.000 usuários em 1 minuto disputando 200 vagas, zero matrículas além da capacidade e zero duplicadas.
> Issue #19. Medido em 03/12/2026 sobre o `main` com toda a Rodada 1 (commit `5b0cf26`).

## Conclusão

**O critério 1 foi atendido em todas as execuções.** Nas quatro execuções oficiais (5.000 alunos distintos em 1 minuto contra uma turma de 200 vagas, pelo Gateway, com `--scale vagas-worker=4`), o banco terminou com exatamente 200 matrículas, nenhuma duplicata e `vagas = 0`. Os outros 4.800 pedidos foram recusados com `sem_vaga`, e o outbox tem exatamente uma decisão para cada um dos 5.000 pedidos aceitos (202): nenhum pedido se perdeu nem foi decidido duas vezes. Execuções adicionais mais agressivas (pico com 100 alunos simultâneos, fila represada com os 4 workers ligados de uma vez e pico com 500 alunos simultâneos que saturou o Gateway) deram o mesmo resultado no banco.

Isso confirma a decisão do [ADR-001](../adr/0001-vagas-dono-da-escrita-de-matricula.md) (o `UPDATE ... WHERE vagas > 0` e a matrícula na mesma transação, com `UNIQUE (aluno_id, turma_id)`), que passou para **Aceito**.

## Ambiente

| Item | Valor |
| --- | --- |
| Máquina | Apple M4 Pro, 14 núcleos, 48 GiB de RAM, macOS 26.7.3 |
| Docker | Docker Desktop, Engine 28.3.0, Compose v2.38.1; VM com 14 CPUs e 19,5 GiB |
| Limites dos serviços | Os do `docker-compose.yml`: cada serviço Python com 0,5 CPU e 256 MiB (bulkhead na infra) |
| Workers | `--scale vagas-worker=4`, `PREFETCH=10` (4 consumidores em `matriculas.pedidos`, confirmado no RabbitMQ) |
| k6 | v2.4.0, imagem `grafana/k6`, rodando na rede do Compose e falando com `http://gateway:8000` |
| Gateway | Nas quatro execuções oficiais (03/12), só JWT e roteamento (Rodada 1). Rate limit, load shedding e bulkhead (#13) entraram depois, no PR #41; a reexecução de 06/12 (abaixo) já roda com eles |

## Como reproduzir

Na raiz do repositório:

```bash
# 1. Ambiente inteiro com 4 workers de Vagas
docker compose up -d --build --wait --scale vagas-worker=4

# 2. Carga: 5.000 alunos em 1 minuto contra uma turma nova de 200 vagas (pelo Gateway)
TURMA_ID=C1-$(date +%Y%m%d-%H%M%S)
REDE=$(docker inspect -f '{{range $k, $v := .NetworkSettings.Networks}}{{$k}}{{end}}' "$(docker compose ps -q gateway)")
docker run --rm -i --network "$REDE" -v "$PWD/tests/carga:/scripts:ro" -e TURMA_ID="$TURMA_ID" \
  grafana/k6 run /scripts/criterio1_overbooking.js

# 3. Esperar a fila matriculas.pedidos esvaziar
until docker compose exec -T rabbitmq rabbitmqctl -q list_queues name messages \
  | awk '$1 == "matriculas.pedidos" { exit $2 != 0 }'; do sleep 1; done

# 4. Verificação no banco (pelo container, para não cair num PostgreSQL local na porta 5432)
docker compose exec -T postgres psql -U vagas_user -d vagas -v turma_id="$TURMA_ID" \
  < tests/carga/verificar_criterio1.sql
```

Com o k6 instalado no host, o passo 2 vira `k6 run -e GATEWAY_URL=http://localhost:8000 -e TURMA_ID="$TURMA_ID" tests/carga/criterio1_overbooking.js`. O script aceita também `ALUNOS`, `VAGAS`, `DURACAO`, `MODO` (`constante` ou `pico`) e `VUS` (ver o cabeçalho de `tests/carga/criterio1_overbooking.js`). Cada execução precisa de um `TURMA_ID` novo.

## O que o teste faz

```mermaid
sequenceDiagram
    participant K as k6
    participant G as Gateway
    participant I as Inscrição
    participant Q as RabbitMQ (matriculas.pedidos)
    participant W as Vagas worker x4
    participant P as PostgreSQL (vagas)
    K->>G: setup: login coord, POST /turmas (200 vagas)
    loop 5.000 alunos distintos, 1 minuto
        K->>G: POST /auth/login (alunoNNN)
        K->>G: POST /matriculas + Idempotency-Key nova
        G->>I: encaminha
        I->>Q: publica o pedido (confirms)
        I-->>K: 202 em_processamento
    end
    Q->>W: 4 consumidores disputam a fila
    W->>P: UPDATE vagas > 0, INSERT matrícula + outbox (1 transação)
    Note over K,P: depois da fila vazia: verificar_criterio1.sql
```

- **Alunos distintos:** cada iteração usa um aluno novo (`aluno<prefixo da execução><número>`), sem repetir entre execuções. Os ids nunca terminam em 9, porque pela regra simulada da Base Acadêmica esses alunos não são elegíveis (422) e não entrariam na disputa. Nenhum 422 foi contado nas execuções.
- **Taxa:** o modo padrão (`constante`) usa o executor `constant-arrival-rate` do k6: 5.000 chegadas espalhadas em 60 s (cerca de 83 alunos por segundo), cada uma com login e pedido. Esse executor às vezes inicia uma iteração extra no último instante; o script a descarta, então são sempre 5.000 pedidos.
- **Quem julga:** o k6 só mede as respostas HTTP. O veredito vem do SQL, que confere a turma, as matrículas e as decisões no outbox depois que a fila esvazia.

## Execuções oficiais (modo constante)

| Execução | Turma | Pedidos aceitos (202) | Outras respostas | p95 `POST /matriculas` | mediana / p99 / máx | p95 login | Fila vazia após o k6 | Matrículas | Duplicatas | `vagas` | Recusas `sem_vaga` | Veredito |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | `C1-CONST-R1-161536` | 5.000 (100%) | 0 | 5,52 ms | 3,22 / 35,47 / 75,74 ms | 1,68 ms | 1 s | 200 | 0 | 0 | 4.800 | APROVADO |
| 2 | `C1-CONST-R2-161637` | 5.000 (100%) | 0 | 5,35 ms | 3,20 / 30,15 / 80,87 ms | 1,67 ms | 1 s | 200 | 0 | 0 | 4.800 | APROVADO |
| 3 | `C1-CONST-R3-161739` | 5.000 (100%) | 0 | 5,56 ms | 3,23 / 30,09 / 74,93 ms | 1,65 ms | 0 s | 200 | 0 | 0 | 4.800 | APROVADO |
| 4 | `C1-20261203-162542` | 5.000 (100%) | 0 | 5,32 ms | 3,12 / 30,40 / 69,94 ms | 1,68 ms | não cronometrado | 200 | 0 | 0 | 4.800 | APROVADO |

A execução 4 foi feita colando literalmente os comandos de [Como reproduzir](#como-reproduzir), para validá-los.

Cada execução fez 10.002 requisições HTTP (5.000 logins de aluno, 5.000 pedidos, mais o login da coordenação e a abertura da turma), com 0% de falhas, a cerca de 167 requisições por segundo. A fila estava vazia até 1 s depois do fim do k6, ou seja, os 4 workers acompanharam a chegada dos pedidos.

Resumo do k6 da execução 1 (as outras são equivalentes):

```text
  █ TOTAL RESULTS

    checks_total.......: 10000   166.641143/s
    checks_succeeded...: 100.00% 10000 out of 10000
    checks_failed......: 0.00%   0 out of 10000

    ✓ login do aluno 200
    ✓ POST /matriculas 202

    CUSTOM
    pedidos_aceitos_202............: 5000   83.320571/s

    HTTP
    http_req_duration..............: avg=2.88ms min=793.91µs med=2.68ms max=75.74ms p(90)=3.87ms p(95)=4.42ms p(99)=26.85ms
      { expected_response:true }...: avg=2.88ms min=793.91µs med=2.68ms max=75.74ms p(90)=3.87ms p(95)=4.42ms p(99)=26.85ms
      { name:POST /auth/login }....: avg=1.68ms min=793.91µs med=1.18ms max=67.06ms p(90)=1.53ms p(95)=1.68ms p(99)=17.83ms
      { name:POST /matriculas }....: avg=4.08ms min=2.5ms    med=3.22ms max=75.74ms p(90)=4.26ms p(95)=5.52ms p(99)=35.47ms
    http_req_failed................: 0.00%  0 out of 10002
      { name:POST /matriculas }....: 0.00%  0 out of 5000
    http_reqs......................: 10002  166.674471/s

    EXECUTION
    iteration_duration.............: avg=5.96ms min=3.58ms   med=4.59ms max=77.27ms p(90)=6.01ms p(95)=7.9ms  p(99)=49.11ms
    iterations.....................: 5000   83.320571/s
    vus............................: 1      min=0          max=6
    vus_max........................: 300    min=300        max=300
```

### Saída do SQL

Execução 1:

```text
== Turma
      turma_id      | capacidade | vagas_restantes | versao
--------------------+------------+-----------------+--------
 C1-CONST-R1-161536 |        200 |               0 |    201

== Matrículas gravadas
 matriculas | alunos_distintos | duplicatas
------------+------------------+------------
        200 |              200 |          0

== Decisões registradas no outbox (uma por pedido processado)
         tipo         |  motivo  | eventos | nao_publicados
----------------------+----------+---------+----------------
 matricula_confirmada |          |     200 |              0
 matricula_recusada   | sem_vaga |    4800 |              0

== Pedidos decididos
 decisoes | pedidos_distintos
----------+-------------------
     5000 |              5000

== Veredito
 matriculas | capacidade | vagas_restantes | duplicatas | desconto_bate_com_matriculas | criterio_1
------------+------------+-----------------+------------+------------------------------+------------
        200 |        200 |               0 |          0 | t                            | APROVADO
```

Execução 2:

```text
== Turma
      turma_id      | capacidade | vagas_restantes | versao
--------------------+------------+-----------------+--------
 C1-CONST-R2-161637 |        200 |               0 |    201

== Matrículas gravadas
 matriculas | alunos_distintos | duplicatas
------------+------------------+------------
        200 |              200 |          0

== Decisões registradas no outbox (uma por pedido processado)
         tipo         |  motivo  | eventos | nao_publicados
----------------------+----------+---------+----------------
 matricula_confirmada |          |     200 |              0
 matricula_recusada   | sem_vaga |    4800 |              0

== Pedidos decididos
 decisoes | pedidos_distintos
----------+-------------------
     5000 |              5000

== Veredito
 matriculas | capacidade | vagas_restantes | duplicatas | desconto_bate_com_matriculas | criterio_1
------------+------------+-----------------+------------+------------------------------+------------
        200 |        200 |               0 |          0 | t                            | APROVADO
```

Execução 3:

```text
== Turma
      turma_id      | capacidade | vagas_restantes | versao
--------------------+------------+-----------------+--------
 C1-CONST-R3-161739 |        200 |               0 |    201

== Matrículas gravadas
 matriculas | alunos_distintos | duplicatas
------------+------------------+------------
        200 |              200 |          0

== Decisões registradas no outbox (uma por pedido processado)
         tipo         |  motivo  | eventos | nao_publicados
----------------------+----------+---------+----------------
 matricula_confirmada |          |     200 |              0
 matricula_recusada   | sem_vaga |    4800 |              0

== Pedidos decididos
 decisoes | pedidos_distintos
----------+-------------------
     5000 |              5000

== Veredito
 matriculas | capacidade | vagas_restantes | duplicatas | desconto_bate_com_matriculas | criterio_1
------------+------------+-----------------+------------+------------------------------+------------
        200 |        200 |               0 |          0 | t                            | APROVADO
```

Execução 4:

```text
== Turma
      turma_id      | capacidade | vagas_restantes | versao
--------------------+------------+-----------------+--------
 C1-20261203-162542 |        200 |               0 |    201

== Matrículas gravadas
 matriculas | alunos_distintos | duplicatas
------------+------------------+------------
        200 |              200 |          0

== Decisões registradas no outbox (uma por pedido processado)
         tipo         |  motivo  | eventos | nao_publicados
----------------------+----------+---------+----------------
 matricula_confirmada |          |     200 |              0
 matricula_recusada   | sem_vaga |    4800 |              0

== Pedidos decididos
 decisoes | pedidos_distintos
----------+-------------------
     5000 |              5000

== Veredito
 matriculas | capacidade | vagas_restantes | duplicatas | desconto_bate_com_matriculas | criterio_1
------------+------------+-----------------+------------+------------------------------+------------
        200 |        200 |               0 |          0 | t                            | APROVADO
```

A `versao` 201 é a versão inicial 1 mais um incremento por matrícula, e `desconto_bate_com_matriculas` confirma que cada vaga descontada corresponde a uma matrícula gravada.

## Execuções adicionais (estresse)

No modo constante, os workers acompanham a chegada e a fila quase não acumula. Para pôr os 4 workers disputando a mesma linha da turma com mais força, rodamos três variações. Todas usam o mesmo script e o mesmo SQL.

| Variação | Como | Pedidos aceitos (202) | p95 `POST /matriculas` | Matrículas | Duplicatas | `vagas` | Recusas `sem_vaga` | Veredito |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Pico, 100 VUs (3 execuções) | `-e MODO=pico -e VUS=100`: 100 alunos simultâneos, o mais rápido possível; as 5.000 iterações terminaram em cerca de 29 s (172 a 177 por segundo) | 5.000 em cada | 788 / 794 / 732 ms | 200 | 0 | 0 | 4.800 | APROVADO nas 3 |
| Fila represada (1 execução) | `docker compose stop vagas-worker`, k6 no modo constante, 5.000 pedidos acumulados na fila, depois `docker compose start vagas-worker` | 5.000 | 5,28 ms | 200 | 0 | 0 | 4.800 | APROVADO |
| Pico, 500 VUs (1 execução) | `-e MODO=pico -e VUS=500` | 1.617 | 3,35 s | 200 | 0 | 0 | 1.417 | APROVADO |

- **Fila represada:** com os 4 workers ligados ao mesmo tempo sobre 5.000 pedidos já na fila, a fila esvaziou em 6 s contados do `docker compose start` (o que inclui a subida dos containers). É o caso de maior disputa pela linha da turma, a "linha quente" que o ADR-001 previa medir, e o resultado foi o mesmo.
- **Pico com 500 VUs:** o Gateway, limitado a 0,5 CPU e ainda sem load shedding, saturou. Das 4.771 iterações iniciadas, 3.050 falharam no login (502 ou timeout de 60 s do k6), 104 pedidos receberam 502 e 229 iterações nem começaram dentro do minuto. Mesmo assim, o banco terminou com 200 matrículas, nenhuma duplicata e `vagas = 0`, e as 1.617 decisões no outbox (200 + 1.417) batem com os 1.617 pedidos aceitos: os 104 pedidos com 502 não chegaram à fila. Esse cenário é o que as proteções do Gateway (#13) e o teste de carga progressiva (#14) vão tratar.
- **Observação para o Gateway (#13):** depois do pico com 500 VUs, o `POST /auth/login` pelo Gateway passou a responder `502 servico_indisponivel` em 2 s mesmo sem carga, enquanto a Identidade respondia direto em 10 ms e as outras rotas do Gateway funcionavam. Continuou assim nas duas execuções seguintes (que falharam já no login da coordenação e foram descartadas) e nos testes manuais, até um `docker compose restart gateway`; não esperamos para ver se voltaria sozinho. A hipótese (não verificada) é que o pool de conexões do cliente httpx da Identidade ficou com conexões presas depois dos timeouts. Não afeta o critério 1, mas vale cobrir no teste de carga progressiva. **Corrigido no PR #40** (Ian): um semáforo por destino no Gateway evita as conexões presas no pool do httpx.

## Limitações

- Uma máquina só, com Docker Desktop: os números de latência valem para este ambiente, não para produção. O critério 1 é de correção, não de latência.
- As execuções oficiais rodaram antes do rate limit e do load shedding do Gateway (#13, PR #41). Com eles, parte de um pico pode ser recusada com 429/503 antes de chegar à Inscrição, o que só reduz a disputa; a garantia de não haver overbooking continua sendo da transação do Vagas. A reexecução de 06/12 confirma o critério com as proteções ativas.
- O teste não derruba instâncias durante a carga; a queda de instância no pico é o critério 4 (#17).

## Reexecução com as proteções do Gateway (06/12/2026)

Depois do merge do rate limit, load shedding e bulkhead do Gateway (#13, PR #41) e da correção do pool de conexões (PR #40), o teste foi rodado de novo no `main` (`22540f2`), com os mesmos comandos de [Como reproduzir](#como-reproduzir), na mesma máquina e com 4 workers. Os testes de ponta a ponta (`tests/e2e`) também passaram (5 de 5).

| Execução | 202 | p95 `POST /matriculas` | Matrículas | Duplicatas | `vagas` | Recusas `sem_vaga` | Pedidos decididos | Veredito |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `C1-CHECK-20261206-153243` | 5.000 | 59,6 ms | 200 | 0 | 0 | 4.800 | 5.000 | APROVADO |

Nenhum pedido recebeu 429 ou 503: cada aluno faz um único pedido, abaixo do limite por aluno, e o número de requisições simultâneas fica longe do limite do load shedding. O p95 subiu de cerca de 5,5 ms para 59,6 ms, o que é compatível com o trabalho extra do Gateway (Redis do rate limit e bulkhead) e com outros containers ativos na máquina; o critério 1 é de correção e não depende dessa latência.

## Reexecução com o Gateway em 1 CPU (10/12/2026)

Depois de o Gateway passar a 1 CPU e ganhar os ajustes de código do [critério 2](criterio-2.md) (`sniffio`, `--no-access-log` e o JWT validado uma vez), o teste foi rodado de novo com os mesmos comandos, numa Apple M4 Pro, com 4 workers e a carga média do macOS em 5,4 no início. Os testes de ponta a ponta (`tests/e2e`) também passaram (5 de 5).

| Execução | 202 | p95 / p99 `POST /matriculas` | Matrículas | Duplicatas | `vagas` | Recusas `sem_vaga` | Pedidos decididos | Veredito |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `C1-20261210-163451` | 5.000 | 14,0 / 59,8 ms | 200 | 0 | 0 | 4.800 | 5.000 | APROVADO |

Nenhuma das 10.002 requisições falhou.
