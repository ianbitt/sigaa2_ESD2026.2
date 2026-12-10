# Critério 2 sob carga: p99 da consulta de vagas

> Critério de sucesso 2 (README): p99 da consulta de vagas abaixo de 200 ms sob a carga do critério 1 (5.000 usuários em 1 minuto disputando 200 vagas).
> Issue #14. A meta passou de p95 para p99 em 07/12/2026, por decisão da equipe. Medição oficial em 10/12/2026, com o Gateway em 1 CPU e os três ajustes de código achados no [Diagnóstico](#diagnóstico). As medições de 07/12, com o Gateway em 0,5 CPU, estão em [Configuração anterior: Gateway com 0,5 CPU](#configuração-anterior-gateway-com-05-cpu-0712), e a de 04/12, com p95, em [Medição de 04/12 (p95)](#medição-de-0412-p95).

## Conclusão

**Com o Gateway em 1 CPU e os ajustes de código, o critério 2 foi atendido em 14 de 16 execuções.** Nas que passaram, o p99 de `GET /turmas/{turma_id}` ficou entre 10 e 140 ms, e o de `GET /turmas`, entre 25 e 200 ms (199,8 ms numa execução; nas outras, até 111 ms). A mediana ficou entre 1,6 e 2,5 ms. O Gateway ficou congelado pelo cgroup em 1 a 3% dos períodos, contra 23 a 38% com 0,5 CPU.

**As duas execuções que falharam (p99 de 239 a 468 ms) começaram com a máquina ocupada por outros projetos.** As 8 execuções que começaram com a carga média do macOS abaixo de 9 passaram todas; das 8 que começaram entre 9 e 10, passaram 6. Nas duas que falharam, o Gateway continuou quase sem throttling (2 a 3% dos períodos), então a cauda não veio do limite dele. Numa delas, a Consulta, que tem 0,5 CPU, ficou congelada em 11% dos períodos, contra 5 a 6% nas execuções que passaram. É uma inferência por correlação; a outra falha (a primeira execução, logo depois de o Docker Desktop voltar de um travamento) não teve a Consulta medida.

**Cada mudança sozinha também passa, com menos folga para os ajustes de código.** Só os ajustes, com o Gateway em 0,5 CPU, passaram em 3 de 3 execuções novas, com p99 de 99 a 167 ms e o Gateway congelado em 8 a 10% dos períodos; em 07/12, a mesma configuração passou em 5 de 6 (experimento 7 do [Diagnóstico](#experimentos)). Só 1 CPU, sem os ajustes, passou em 3 de 3 em 07/12, com p99 de 20 a 32 ms (experimento 3). Os ajustes baixam a CPU por requisição do Gateway: com 0,5 CPU, de 1.719 a 1.772 µs para 1.408 a 1.457 µs (−15 a −20%).

Para a Consulta, o resultado confirma o desenho do [ADR-002](../adr/0002-read-model-proprio-da-consulta.md): read model próprio e Cache-Aside respondem com p99 abaixo de 15 ms sob a carga do critério 1 (medido em 07/12, chamando a Consulta direto).

## Ambiente

| Item | Valor |
| --- | --- |
| Máquina | Apple M4 Pro (10 núcleos de desempenho e 4 de eficiência), 48 GiB de RAM |
| Docker | Docker Desktop, Engine 28.3.0, Compose 2.38.1; VM com 14 CPUs e 19,5 GiB |
| Outros processos | A máquina não estava dedicada: outros projetos tinham containers na mesma VM do Docker e a carga média do macOS variou de 4 a 45 (07/12) e de 4 a 12 (10/12). Cada execução de 10/12, e as de 07/12 a partir da 4ª do Gateway sem OpenTelemetry, só começou com a carga média de 1 minuto abaixo de 10; a carga está em cada linha. Em 10/12, logo antes das medições, o Docker Desktop ficou cerca de 2 h sem responder à API, com dezenas de comandos de outros projetos parados, e voltou sozinho |
| Limites dos serviços | Os do `docker-compose.yml`: o Gateway com 1 CPU e 256 MiB (desde 10/12; antes, 0,5 CPU), os outros serviços Python com 0,5 CPU e 256 MiB |
| Gateway | Proteções da #13 com os valores do contrato: `RATE_LIMIT_POR_SEGUNDO=5`, `MAX_EM_VOO=200`, `BULKHEAD_POR_DESTINO=50`; uvicorn com 1 processo, uvloop e httptools (vêm com `uvicorn[standard]`). Desde 10/12, com os ajustes de código: `sniffio` instalado, `--no-access-log` e o JWT validado uma vez por requisição |
| Workers | `--scale vagas-worker=4`, como no critério 1 |
| Jaeger | Limitado a 50.000 traces (`MEMORY_MAX_TRACES`), desde 10/12 também no `docker-compose.yml` |
| k6 | v2.4.0, imagem `grafana/k6:2.4.0`, na rede do Compose, falando com `http://gateway:8000` |

## Como reproduzir

Na raiz do repositório (detalhes em [`tests/carga/README.md`](../../tests/carga/README.md)):

```bash
compose() { docker compose -f docker-compose.yml -f tests/carga/compose.carga.yml "$@"; }
compose up -d --build --wait --scale vagas-worker=4
REDE=$(docker inspect -f '{{range $k, $v := .NetworkSettings.Networks}}{{$k}}{{end}}' "$(compose ps -q gateway)")
docker run --rm -i --network "$REDE" -v "$PWD/tests/carga:/scripts:ro" grafana/k6:2.4.0 \
  run /scripts/criterio2_consulta.js
```

O k6 termina com código 99 se o critério não for atendido. O workflow [`carga.yml`](../../.github/workflows/carga.yml) roda o mesmo teste toda noite.

Para medir o throttling do Gateway numa execução, leia o `cpu.stat` do cgroup antes e depois: `docker exec <container do gateway> cat /sys/fs/cgroup/cpu.stat` (`nr_throttled` / `nr_periods` é a fração dos períodos congelados; `usage_usec` dividido pelo número de requisições é a CPU por requisição).

## O que o teste faz

O script `tests/carga/criterio2_consulta.js` abre uma turma de 200 vagas, espera ela chegar à Consulta pelo evento `turma_aberta` e roda dois cenários ao mesmo tempo, cada um com 5.000 alunos distintos em 1 minuto (taxa constante, cerca de 83 por segundo):

| Cenário | Requisições | Papel |
| --- | --- | --- |
| `pedidos` | `POST /matriculas` | a carga do critério 1: muda as vagas e gera os eventos que atualizam o read model e o cache |
| `consultas` | `GET /turmas` e `GET /turmas/{turma_id}` | um aluno olhando as vagas; é o que o critério mede |

No total são cerca de 15.000 requisições, 248 por segundo, todas pelo Gateway. Os tokens são assinados no próprio k6 com `JWT_SECRET`, para a carga não passar pela Identidade.

Os limiares do k6 são o critério:

- p99 de cada rota de consulta abaixo de 200 ms;
- 99% das consultas com 200, para que uma recusa rápida (503 do load shedding ou do bulkhead) não passe por consulta rápida.

## Execuções oficiais

Configuração do contrato desde 10/12: uma réplica do Gateway com 1 CPU e os ajustes de código (`sniffio`, `--no-access-log`, JWT validado uma vez). Tempos em ms. "CPU/req" é a CPU do Gateway dividida pelas requisições que ele atendeu; "congelado" é a fração dos períodos de 100 ms com throttling, lidas do `cpu.stat` do cgroup antes e depois de cada execução.

| Execução | Carga do macOS | `GET /turmas/{turma_id}` p50 / p95 / p99 | `GET /turmas` p50 / p95 / p99 | Consultas com 200 | CPU/req do Gateway | Gateway congelado | Veredito |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | 9,6 | 2,5 / 262 / **416** | 3,6 / 276 / **468** | 99,41% | 2.117 µs | 2% | ✗ |
| 2 | 9,9 | 2,0 / 11 / **45** | 3,4 / 20 / **65** | 100% | 1.719 µs | 2% | ✓ |
| 3 | 9,6 | 2,4 / 12 / **54** | 4,0 / 22 / **64** | 100% | 1.901 µs | 2% | ✓ |
| 4 | 9,8 | 2,2 / 11 / **51** | 3,7 / 21 / **71** | 100% | 1.773 µs | 2% | ✓ |
| 5 | 9,3 | 1,8 / 6 / **13** | 3,0 / 10 / **44** | 100% | 1.496 µs | 1% | ✓ |
| 6 | 9,0 | 2,0 / 8 / **18** | 3,3 / 13 / **50** | 100% | 1.648 µs | 1% | ✓ |
| 7 | 7,1 | 2,3 / 9 / **27** | 3,8 / 16 / **55** | 100% | 1.804 µs | 2% | ✓ |
| 8 | 8,1 | 2,0 / 7 / **17** | 3,5 / 13 / **53** | 100% | 1.703 µs | 1% | ✓ |
| 9 | 7,6 | 1,7 / 3 / **11** | 2,5 / 7 / **32** | 100% | 1.397 µs | 1% | ✓ |
| 10 | 6,1 | 1,6 / 3 / **10** | 2,7 / 6 / **25** | 100% | 1.382 µs | 1% | ✓ |
| 11 | 5,7 | 2,3 / 13 / **95** | 3,8 / 28 / **111** | 100% | 1.832 µs | 2% | ✓ |
| 12 | 9,4 | 2,2 / 23 / **140** | 3,7 / 47 / **199,8** | 100% | 1.840 µs | 3% | ✓ |
| 13 | 9,7 | 2,3 / 46 / **239** | 3,8 / 72 / **337** | 100% | 1.951 µs | 3% | ✗ |
| 14 | 8,5 | 2,2 / 8 / **16** | 3,5 / 12 / **47** | 100% | 1.715 µs | 1% | ✓ |
| 15 | 7,8 | 2,2 / 9 / **21** | 3,6 / 14 / **64** | 100% | 1.715 µs | 2% | ✓ |
| 16 | 8,8 | 2,0 / 6 / **15** | 3,4 / 12 / **46** | 100% | 1.618 µs | 1% | ✓ |

- **Execuções 1 a 10:** ambiente subido uma vez, com `--build`. Antes da 7ª, o Gateway foi recriado (`up --force-recreate --no-deps gateway`) para testar se a falha da 1ª era aquecimento do processo; a 7ª passou, então não era.
- **Execuções 11 a 16:** ambiente recriado do zero (`down -v` e `up`), como no workflow noturno. A primeira execução depois de subir passou.
- **Execução 1:** 59 consultas e 23 pedidos receberam 503 do bulkhead, ou seja, mais de 50 requisições ficaram ao mesmo tempo esperando a Consulta e a Inscrição. Com o Gateway congelado em só 2% dos períodos, a espera foi nos serviços de destino ou na VM, não na CPU do Gateway. Foi a primeira execução depois do travamento do Docker Desktop.
- **Execução 13:** a Consulta ficou congelada em 11% dos períodos (5 a 6% nas execuções 14 a 16; não foi medida nas anteriores).
- A CPU por requisição do Gateway variou de 1.382 a 2.117 µs, de novo acompanhando a carga da máquina. Com 248 requisições por segundo, isso é de 0,34 a 0,53 CPU, abaixo do limite de 1.

### Só os ajustes de código, Gateway com 0,5 CPU

Para separar os dois efeitos: o mesmo código, com o Gateway de volta a 0,5 CPU por um override fora do repositório.

| Execução | Carga do macOS | `GET /turmas/{turma_id}` p50 / p95 / p99 | `GET /turmas` p50 / p95 / p99 | Consultas com 200 | CPU/req do Gateway | Gateway congelado | Veredito |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | 5,7 | 1,7 / 13 / **107** | 2,7 / 46 / **133** | 100% | 1.408 µs | 8% | ✓ |
| 2 | 5,3 | 1,7 / 22 / **164** | 3,0 / 63 / **167** | 100% | 1.457 µs | 10% | ✓ |
| 3 | 6,1 | 1,7 / 10 / **99** | 3,0 / 29 / **119** | 100% | 1.432 µs | 8% | ✓ |

Passa, mas o p99 fica a 30 a 100 ms da meta, e estas três execuções começaram com a máquina mais livre (carga de 5 a 6) que as oficiais. Com 1 CPU, o mesmo código fica com folga de mais de 100 ms nas duas rotas em 12 de 16 execuções.

### Configuração anterior: Gateway com 0,5 CPU (07/12)

Medido em 07/12/2026 sobre o `main` (commit `6ea7ceb`), com o Gateway em 0,5 CPU e sem os ajustes de código. Tempos em ms.

| Execução | Carga do macOS | `GET /turmas/{turma_id}` p50 / p95 / p99 | `GET /turmas` p50 / p95 / p99 | Consultas com 200 | CPU/req do Gateway | Gateway congelado | Veredito |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | não registrada | 1.100 / 1.642 / **2.247** | 985 / 1.607 / **2.109** | 69,3% | 2.075 µs | 97% | ✗ |
| 2 | não registrada | 1.006 / 1.769 / **2.317** | 966 / 1.681 / **2.267** | 72,0% | 2.059 µs | 98% | ✗ |
| 3 | não registrada | 900 / 1.736 / **2.607** | 862 / 1.688 / **2.535** | 78,9% | 2.078 µs | 98% | ✗ |
| 4 | 6 | 2,3 / 135 / **213** | 3,7 / 157 / **256** | 100% | 1.719 µs | 23% | ✗ |
| 5 | 5 | 2,3 / 169 / **309** | 3,9 / 190 / **376** | 100% | 1.740 µs | 27% | ✗ |
| 6 | 6 | 2,5 / 248 / **497** | 4,1 / 261 / **492** | 99,86% | 1.772 µs | 38% | ✗ |

Com essa configuração o critério não foi atendido: 0 de 6. As execuções 1 a 3 rodaram com outros projetos ocupando a máquina: a carga do macOS não foi registrada nelas, mas logo antes um container de outro projeto usava 1,3 CPU na mesma VM, e logo depois a carga média do macOS estava em 13. Nelas, o Gateway gastou 20% mais CPU por requisição, passou do limite (2,07 ms × 248/s = 0,51 CPU) e a fila só parou de crescer no load shedding (`MAX_EM_VOO=200`), que recusou de 21 a 31% das consultas. As execuções 4 a 6 eram as de referência: a mediana ficava em 2 a 3 ms, e o que estourava a meta era a cauda.

## Diagnóstico

### Experimentos

Medido em 07/12, antes da mudança de configuração. Cada configuração muda uma coisa em relação ao contrato de então (Gateway com 0,5 CPU), por um override fora do repositório. As mudanças de código foram feitas numa cópia do Gateway; os ajustes (A) entraram depois no Gateway (ver [Execuções oficiais](#execuções-oficiais)). Faixa entre as execuções; tempos em ms.

| # | Configuração | Execuções | p99 `GET /turmas/{turma_id}` | p99 `GET /turmas` | p50 `GET /turmas/{turma_id}` | CPU/req do Gateway | CPU do Gateway | Congelado | Passou |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | Contrato de 07/12 (máquina livre) | 3 | 213 a 497 | 256 a 492 | 2,3 a 2,5 | 1.719 a 1.772 µs | 0,42 a 0,43 | 23 a 38% | 0 de 3 |
| 1b | Contrato de 07/12 (máquina ocupada) | 3 | 2.247 a 2.607 | 2.109 a 2.535 | 900 a 1.100 | 2.059 a 2.078 µs | 0,48 a 0,49 | 97 a 98% | 0 de 3 |
| 2 | Consultas direto na Consulta, sem o Gateway (pedidos ainda pelo Gateway) | 5 | 7 a 14 (uma execução: 495) | 43 a 67 (uma: 1.195) | 0,7 | | | Consulta: 4 a 11% | 4 de 5 |
| 3 | Gateway com 1 CPU | 3 | 20 a 32 | 48 a 60 | 2,3 a 2,5 | 1.856 a 1.921 µs | 0,45 a 0,47 | 1,6% | 3 de 3 |
| 4 | Duas réplicas do Gateway, 0,5 CPU cada | 3 | 69 a 96 | 78 a 110 | 2,1 | 1.895 a 1.906 µs | 0,46 (soma) | 5% | 3 de 3 |
| 5 | Gateway sem OpenTelemetry, 0,5 CPU | 6 | 99 a 881 | 124 a 800 | 1,9 a 2,7 | 1.369 a 1.681 µs | 0,34 a 0,41 | 9 a 32% | 3 de 6 |
| 6 | OpenTelemetry com amostragem de 10%, 0,5 CPU | 3 | 195 a 381 | 252 a 409 | 2,1 a 2,9 | 1.587 a 1.910 µs | 0,39 a 0,47 | 15 a 51% | 0 de 3 |
| 7 | Ajustes de código (A), 0,5 CPU | 6 | 99 a 194 | 127 a 211 | 1,7 a 2,1 | 1.417 a 1.586 µs | 0,35 a 0,39 | 8 a 14% | 5 de 6 |
| 8 | Ajustes de código (A) e sem os spans `send`/`receive` do ASGI, 0,5 CPU | 3 | 110 a 528 | 193 a 587 | 1,9 a 2,4 | 1.490 a 1.652 µs | 0,37 a 0,40 | 16 a 21% | 1 de 3 |
| 9 | Ajustes de código (A) e sem OpenTelemetry, 0,5 CPU | 6 | 9 a 10 (uma execução: 306) | 62 a 69 (uma: 669) | 1,4 a 1,8 | 964 a 1.205 µs | 0,24 a 0,30 | 4 a 10% | 5 de 6 |

(A) Os três ajustes baratos achados no perfil (abaixo): instalar o `sniffio`, desligar o log de acesso do uvicorn (`--no-access-log`) e validar o JWT uma vez por requisição em vez de duas.

Nos experimentos 8 e 9, a execução que falhou foi a primeira depois de recriar o Gateway; pode ser aquecimento do processo, mas não foi isolado. No experimento 2, a que falhou coincidiu com outro processo ocupando a máquina: o Gateway e a Consulta gastaram 1,5 vez mais CPU por requisição do que nas outras quatro.

Para separar o efeito de cada mudança sem o ruído do throttling, a CPU por requisição também foi medida com o Gateway em 1 CPU (uma execução cada, variação de cerca de 5 a 10% entre execuções iguais):

| Gateway | CPU/req | Diferença para o contrato |
| --- | --- | --- |
| Código do contrato | 1.856 a 1.921 µs | |
| Ajustes de código (A) | 1.719 µs | −8% |
| Ajustes (A) e sem spans `send`/`receive` | 1.619 µs | −14% |
| Sem OpenTelemetry | 1.449 µs | −23% |
| Ajustes (A) e sem OpenTelemetry | 1.132 µs | −40% |

### Onde vai a CPU do Gateway

Perfil do Gateway com o [py-spy](https://github.com/benfred/py-spy) (`py-spy record --nonblocking`, 200 amostras por segundo), rodando num container à parte que compartilha o namespace de processos do Gateway, para não gastar a CPU do cgroup dele. Carga de 3.000 alunos por cenário (cerca de 150 requisições por segundo), com 0,5 CPU. Percentual das amostras do processo; um trecho pode estar dentro de outro.

| Trecho | Amostras | Observação |
| --- | --- | --- |
| `httpx.AsyncClient.request` (proxy até a Consulta, à Inscrição ou ao Vagas) | 30% | inclui o span do cliente HTTP do OpenTelemetry |
| Laço de eventos (uvloop, código C) | 14% | |
| `import sniffio` que falha, dentro do httpcore | 5,8% | o httpcore 1.0.9 tenta `import sniffio` a cada evento e cancelamento; o `sniffio` não vem mais com o anyio 4.16 nem com o httpx 0.28, e cada import que falha percorre o `sys.path` no disco (14 µs de CPU, cerca de 3 vezes por requisição) |
| PyJWT | 5,7% | o token é validado duas vezes por requisição: no `ProtecaoMiddleware` (3,1%) e na rota (2,0%); cada validação gasta 24 µs, parte disso num `InsecureKeyLengthWarning` porque o `JWT_SECRET` padrão tem 29 bytes |
| Thread de exportação do OpenTelemetry | 4,5% | |
| Rate limit no Redis | 4,1% | |
| Log de acesso do uvicorn | 3,2% | uma linha no stdout por requisição |
| `prometheus-fastapi-instrumentator` | 1,8% | |

O OpenTelemetry não aparece como um bloco só: ele envolve cada requisição (span do servidor, dois spans `send` do ASGI, span do Redis e span do httpx). O experimento 5 mede o custo total: 23 a 30% da CPU do Gateway.

### Causa raiz

```mermaid
flowchart TD
    A["~248 req/s pelo Gateway"] --> B["1,7 a 1,9 ms de CPU por requisição<br/>(OpenTelemetry 23 a 30%, proxy httpx, JWT 2x, sniffio, log)"]
    B --> C["0,43 a 0,47 CPU necessária<br/>limite do contrato: 0,5"]
    C --> D["throttling em 23 a 38% dos períodos de 100 ms"]
    D --> E["requisições esperam o próximo período<br/>p99 213 a 497 ms"]
    M["outros processos na máquina<br/>+20% de CPU por requisição"] --> C
    C -->|"acima de 0,5"| F["fila cresce até MAX_EM_VOO<br/>p99 > 2 s e 503"]
```

Por categoria:

- **Limite de CPU do container (causa principal).** O Gateway trabalha a 85-95% do limite. Com o mesmo código e a mesma carga, 1 CPU (experimento 3) ou duas réplicas de 0,5 (experimento 4) levam o p99 para 20 a 96 ms em todas as execuções. Mesmo sem saturar na média, o limite do cgroup é aplicado a cada 100 ms: quando um período junta mais de 50 ms de trabalho, o Gateway fica parado até o próximo, e tudo o que está em voo espera junto. Por isso o p99 estoura com a média ainda abaixo de 0,5.
- **Código (causa que soma).** 1,7 a 1,9 ms de CPU por requisição é caro para um proxy: o OpenTelemetry leva 23 a 30%, e os três desperdícios do perfil (`sniffio`, JWT duas vezes, log de acesso) de 8 a 18%. Reduzir isso, sem mudar o limite, fez passar 5 de 6 execuções (experimentos 7 e 9). Sem o OpenTelemetry, mas sem os ajustes, só 3 de 6 (experimento 5).
- **Máquina (amplifica a variação).** Com outros processos ocupando a máquina, a mesma configuração gastou 2,07 ms por requisição em vez de 1,72 a 1,77 ms (execuções 1 a 3 contra 4 a 6) e passou do limite. A VM do Docker Desktop informa 0% de *steal*, então o tempo em que o macOS tira a CPU da VM é contado como CPU do processo que estava rodando e consome a cota do cgroup. É uma inferência a partir da correlação com a carga do macOS; não foi medido de dentro da VM. Explica também a diferença entre as execuções de 04/12 (Apple M4) e as de 07/12 (Apple M4 Pro).
- **Rede (não é causa).** A consulta direta à Consulta tem mediana de 0,7 ms e p99 de 7 a 14 ms; pelo Gateway com 1 CPU, a mediana sobe para 2,3 ms. O salto de rede e o proxy custam cerca de 1,5 ms na mediana, longe dos 200 ms.

A Consulta não é o gargalo: com toda a carga de leitura, usou 0,23 a 0,30 CPU, com 4 a 11% dos períodos congelados.

## Recomendações

Feitas em 07/12, em ordem do efeito medido. **As recomendações 1 e 3 foram adotadas em 10/12** (ver [Execuções oficiais](#execuções-oficiais)); 2, 4 e 5 continuam em aberto.

| # | Mudança | Onde | Efeito medido | Responsável |
| --- | --- | --- | --- | --- |
| 1 | Gateway com 1 CPU | `docker-compose.yml`, só no serviço `gateway` | p99 de 20 a 32 ms, 3 de 3; o Gateway usa 0,45 a 0,47 CPU, com folga | Equipe (Compose) |
| 2 | Duas réplicas do Gateway, 0,5 CPU cada | `docker-compose.yml`; precisa de um balanceador na porta 8000 (no teste, o DNS do Docker distribuiu as conexões do k6 entre as réplicas) | p99 de 69 a 96 ms, 3 de 3. Mantém o limite de 0,5 CPU por container. O `MAX_EM_VOO` é por processo, então o limite total do load shedding dobra | Equipe (Compose) e Ian (Gateway) |
| 3 | Ajustes baratos no Gateway: `sniffio` no `requirements.txt`, `--no-access-log` no `CMD`, e o `ProtecaoMiddleware` guardar o `Usuario` validado no `scope["state"]` para a rota não validar o JWT de novo | `services/gateway/requirements.txt`, `services/gateway/Dockerfile`, `services/gateway/app/protecao.py` e `app/rotas.py` | Com 0,5 CPU: 1.417 a 1.586 µs por requisição contra 1.719 a 1.772 (−14 a −18%), throttling de 8 a 14% dos períodos, e o critério passou em 5 de 6 execuções (p99 de 99 a 194 ms; a que falhou teve `GET /turmas` com 211 ms). Com 1 CPU, numa execução, −8% | Ian |
| 4 | Menos custo de OpenTelemetry no Gateway | `services/gateway` | Sem OpenTelemetry: −23 a −30% de CPU por requisição. Amostragem de 10% e tirar os spans `send`/`receive` não deram ganho medível. Tirar o tracing do Gateway perde a entrada de todos os traces; só vale se a equipe aceitar | Ian |
| 5 | `JWT_SECRET` com 32 bytes ou mais | `docker-compose.yml` (padrão de desenvolvimento) e o ambiente | Some o `InsecureKeyLengthWarning` em cada validação (cerca de 4 µs de 24) | Equipe |

1 ou 2 resolvem com folga e não dependem de mudar código. 3 sozinho, sem mudar o Compose, quase sempre passa, mas a folga é pequena e depende da máquina; junto com 1 ou 2, deixa mais margem. 3 e 4 juntos levaram o p99 a cerca de 10 ms com 0,5 CPU (experimento 9). Com 1 e 3 adotados, as falhas que sobraram não vêm do Gateway: o próximo passo, se for preciso mais margem, é medir a Consulta com mais CPU, não mexer no Gateway.

## Limitações

- **Máquina compartilhada.** Outros projetos usavam a mesma máquina e a mesma VM do Docker durante as medições, e o k6 roda na mesma máquina que o sistema. Os números servem para comparar configurações. Para reduzir o ruído, cada execução esperou a carga média do macOS cair abaixo de 10 (a partir da 4ª execução sem OpenTelemetry, em 07/12, e em todas as de 10/12) e a carga foi registrada em cada execução. As duas falhas da configuração oficial começaram com carga entre 9,5 e 10; numa máquina dedicada, a expectativa é passar em todas, mas isso não foi medido.
- **Três execuções por configuração.** A variação entre execuções iguais é grande perto do limite de CPU (experimento 5: p99 de 99 a 881 ms). As configurações com folga (3 e 4) variaram pouco.
- **A lista cresce com o banco.** `GET /turmas` devolve todas as turmas do read model, e cada execução abre uma turma nova. As medições de 07/12 foram feitas com 1 a 47 turmas, e as de 10/12, com 1 a 13.

## Medição de 04/12 (p95)

Medição anterior, do Ian, com a meta ainda em p95. Apple M4 (4 núcleos de desempenho e 6 de eficiência), 16 GiB, Docker Desktop com VM de 10 CPUs e 7,65 GiB, mesmos limites e mesma carga; `main` com as proteções do Gateway (#13, commit `22540f2`).

Gateway com 0,5 CPU, a configuração do contrato. Tempos em ms.

| Execução | `GET /turmas/{turma_id}` p50 / p95 / p99 | `GET /turmas` p50 / p95 / p99 | Consultas com 200 | Pedidos com 202 | Gateway congelado | Veredito (p95) |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | 2,6 / **203** / 351 | 4,0 / **231** / 410 | 99,69% | 5.000 | 42% dos períodos | ✗ |
| 2 | 2,3 / **216** / 491 | 3,6 / **239** / 483 | 99,80% | 5.000 | 33% | ✗ |
| 3 | 2,3 / **305** / 397 | 3,5 / **327** / 432 | 100% | 5.000 | 34% | ✗ |

Pelo Prometheus, a Consulta respondeu com p95 abaixo de 100 ms nas três execuções, e o Gateway, entre 309 e 375 ms. O Gateway gastou de 1,6 a 2,8 ms de CPU por requisição.

Com 1 CPU no Gateway, o p95 ficou entre 10 e 13 ms em 4 de 6 execuções; as outras 2 falharam (307 e 513 ms) com o Gateway gastando até 1,6 vez mais CPU por requisição na mesma configuração. Sem OpenTelemetry, a CPU por requisição caiu cerca de 10% (1.753 contra 1.572 µs).

### Execuções descartadas

As primeiras execuções de 04/12 rodaram sem o limite de traces do Jaeger e ficaram fora das tabelas:

- **Com o Jaeger guardando tudo em memória:** p95 de `GET /turmas/{turma_id}` de 389 a 707 ms em 4 execuções. A memória dele chegou a 1,9 GiB.
- **Com o Jaeger morto por falta de memória (OOMKilled) no meio da carga do critério 3:** os serviços ficaram tentando exportar traces para um host que não existia mais. O Gateway ficou congelado em 92 a 99% dos períodos, com p95 de 1,3 a 1,7 s em 3 execuções.

Por isso o Jaeger passou a guardar no máximo 50.000 traces: primeiro no `tests/carga/compose.carga.yml` e, desde 10/12, também no `docker-compose.yml`.
