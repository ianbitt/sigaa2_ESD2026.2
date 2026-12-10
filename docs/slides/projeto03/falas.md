# Roteiro da apresentação do Projeto 03

A apresentação tem entre 12 e 15 minutos, um limite rígido do enunciado, e todos os integrantes falam. Ela é dividida em três blocos seguidos, sem intercalar: começo (Ian), meio (Daniel) e fim (Davi). A estrutura segue a sugerida no enunciado: contexto e problema, arquitetura e decisões, demo ao vivo, resultados e métricas, lições aprendidas.

| Bloco | Quem | Slides | Tempo | Marco no relógio |
| --- | --- | --- | --- | --- |
| Começo: problema e arquitetura | Ian | 1 a 5 | ~4 min | termina em 4:00 |
| Meio: decisões e demo | Daniel | 6 a 9 | ~5 min | termina em 9:00 |
| Fim: resultados e lições | Davi | 10 a 15 | ~4 min | termina em 13:00 |

Isso deixa 2 minutos de folga antes dos 15. Se a demo atrasar, o Davi encurta o slide 13 (processo) e o 15 (limitações), não os resultados.

Os números vêm de `README.md` e de `docs/resultados/`. Os slides estão em `slides.html` (fonte) e `slides-projeto03.pdf`. A demo usa `./scripts/matricula`, e o passo a passo dela está em `docs/demo.md`.

## Antes de começar (10 minutos antes)

1. Notebook ligado na tomada, Docker aberto.
2. `./scripts/matricula up`, depois `./scripts/matricula status`: tudo saudável.
3. Uma vez `./scripts/matricula demo --rapido`, para aquecer o ambiente.
4. Abas abertas, nesta ordem: slides em tela cheia, terminal com fonte grande, Grafana (`localhost:3001`, admin/admin, painel "Matrícula Escalável"), Jaeger (`localhost:16686`).
5. Plano B se o Docker falhar: seguir nos slides. O slide 9 mostra o que a demo faria, e o slide 11 tem capturas reais do Grafana e do Jaeger.

## Começo · Ian (slides 1 a 5, ~4 min)

**1. Capa (15 s).** "Somos Ian, Daniel e Davi. O projeto é a Matrícula Escalável: um sistema de matrícula que aguenta o primeiro minuto do período, quando milhares de alunos disputam poucas vagas ao mesmo tempo."

**2. O problema (45 s).** "A carga é muito desigual: quase nada durante o período e um pico enorme na abertura. Um sistema monolítico, nesse pico, fica lento, porque a consulta disputa recurso com a gravação. Ele também cai, porque não tem limite de entrada. E, o pior, vende vaga a mais: duas requisições leem que há uma vaga e as duas matriculam. Isso é o overbooking."

**3. Critérios (45 s).** "Antes de escrever código, fixamos cinco critérios com números, todos no mesmo cenário: 5.000 alunos em 1 minuto disputando 200 vagas. O primeiro é correção, sem overbooking. O segundo é leitura rápida, com p99 abaixo de 200 ms. Usamos o p99, e não a média, porque a média esconde quem espera mais. Os outros são taxa de sucesso sob sobrecarga, queda de instância no pico e e-mail fora do ar."

**4. Arquitetura (1 min 15 s).** "A ideia central é separar entrar, decidir e ler. O Gateway é a porta: autentica e protege. A Inscrição valida e põe o pedido numa fila. Os workers de Vagas decidem, no banco. A Consulta lê de uma cópia própria, atualizada por eventos que saem do outbox. A Identidade, a Base Acadêmica e o provedor de e-mail são simulados. Os números pretos são os seis padrões: fila com competing consumers, rate limit e load shedding, CQRS com cache, idempotência, outbox com DLQ, e circuit breaker com bulkhead."

**5. A jornada de um pedido (1 min).** "O aluno só espera a parte síncrona, Gateway e Inscrição, que leva milissegundos. A Inscrição não matricula ninguém: ela devolve 202 com um recibo, o `pedido_id`. A fila absorve o pico, e o worker decide no ritmo que o banco aguenta. O aluno acompanha pelo status até ficar confirmada. O Daniel vai mostrar como essa decisão é segura."

## Meio · Daniel (slides 6 a 9, ~5 min)

**6. Zero overbooking, ADR-001 (1 min).** "Quem garante a vaga é o banco, numa transação só: um `UPDATE` com `vagas > 0`, que é atômico, a matrícula com `UNIQUE` de aluno e turma, e o evento no outbox. O ack na fila só sai depois do commit. Se o worker cai no meio, a fila reentrega e o `UNIQUE` impede a duplicata. Com 5.000 pedidos, saem exatamente 200 matrículas em todas as execuções. Escolhemos isso em vez de SAGA porque vaga, matrícula e evento ficam no mesmo banco: não há transação distribuída para compensar."

**7. Leitura separada, ADR-002 (45 s).** "No pico, o aluno aperta F5 sem parar. Essas leituras nunca tocam o banco da matrícula: vão para uma cópia da Consulta, com Redis na frente. Cada evento carrega a versão da turma, então um evento atrasado ou repetido é ignorado. O preço é consistência eventual: por um instante, a tela pode mostrar uma vaga que já acabou. Mas quem decide é o worker, então não há overbooking."

**8. Proteções do Gateway (45 s).** "Recusar cedo é melhor do que falhar tarde. São três portões: rate limit por aluno, load shedding pelo total de requisições em voo e bulkhead por serviço de destino. No pico de 600 pedidos por segundo, com as proteções, 100% das matrículas aceitas deram certo. Sem elas, só 40% deram certo, e o resto esperou 2 s para receber erro. Nos dois casos, exatamente 200 matrículas."

**9. Demo ao vivo (2 min 30 s).** "Agora ao vivo, tudo pelo Gateway."
- Rodar `./scripts/matricula demo` (sem `--rapido`, porque as pausas ajudam a narrar).
- Narrar: "A coordenação abre uma turma de 2 vagas. Três alunos pedem, e cada um recebe 202 na hora. Dois ficam confirmados e um é recusado por falta de vaga. Se eu repito o mesmo pedido, volta o mesmo recibo, sem pedido novo. Um aluno sem pré-requisito recebe 422. A turma termina com 0 vagas, e os três e-mails chegaram."
- Se sobrar tempo, rodar `./scripts/matricula queda inscricao 5` e mostrar a Inscrição voltando.
- Fechar: "O Davi mostra o que acontece quando derrubamos peças de verdade, no meio da carga."

## Fim · Davi (slides 10 a 15, ~4 min)

**10. Resiliência (45 s).** "Derrubamos peças no meio da carga, de forma automatizada. Matamos a Inscrição e os workers com SIGKILL: tudo voltou em 4,6 s, sem pedido perdido nem duplicado. Paramos o RabbitMQ: o outbox guardou o evento, que chegou 3,3 s depois da volta. Com o e-mail fora durante toda a carga, as matrículas seguiram, e os e-mails saíram 1,8 s após a volta."

**11. Observabilidade (30 s).** "Todos os serviços exportam métricas e traces. À esquerda, o Grafana durante o teste do critério 1. À direita, um pedido atravessando Gateway, Inscrição, Base Acadêmica e fila em 5,6 ms. Foi com isso que achamos o gargalo do critério 2."

**12. Resultados (1 min).** "Os cinco critérios foram atendidos, um deles por pouco. O critério 2 não passava com o Gateway em 0,5 CPU: o limite do container o congelava em até 38% do tempo. Demos 1 CPU ao Gateway e cortamos o custo de cada requisição, por exemplo validando o JWT uma vez só. Passou em 14 de 16 execuções; as duas falhas foram com a máquina ocupada por outros programas."

**13. Processo e IA (30 s).** "Trabalhamos com contratos primeiro. Isso permitiu que cada um rodasse agentes de IA em paralelo, com um PR por issue, todos passando no CI com testes de unidade, integração e ponta a ponta. A arquitetura, os ADRs e os contratos foram decisões nossas, e cada PR registra o uso de IA."

**14. Lições aprendidas (45 s).** "Quatro coisas que não sabíamos no começo. Contratos antes do código foram o que deixou o trabalho em paralelo funcionar. A média esconde a cauda: a mediana da consulta era 2 ms, e só o p99 mostrou o problema. Quem recusa depende da capacidade: com mais CPU, o bulkhead passou a recusar no lugar do load shedding. E observabilidade também cai: o Jaeger sem limite de memória morreu no meio da carga."

**15. Limitações e encerramento (30 s).** "O que não resolvemos: o Gateway ainda é a porta que pesa, e o próximo passo seriam réplicas dele. O banco de Vagas é ponto único de falha. A ordem de chegada é aproximada. E tudo foi medido num notebook. Obrigado. Perguntas?"

## Perguntas prováveis

- **Por que fila e não matricular direto?** Para que o pico vire uma fila de trabalho e o banco receba só o que aguenta. O aluno recebe 202 na hora.
- **E se o worker cair no meio?** O ack só sai depois do commit. A fila reentrega, e o `UNIQUE` transforma a reentrega em "já processado".
- **É exactly-once?** Não. A entrega é at-least-once, e a idempotência (`UNIQUE`, `versao` e ids de evento determinísticos) faz o efeito ser único.
- **Por que não um contador no Redis?** Contador e matrícula ficariam em lugares diferentes, e uma falha entre os dois recria o overbooking.
- **O 14 de 16 do critério 2 conta?** As duas falhas começaram com a máquina ocupada por outros projetos. Todas as execuções com a máquina livre passaram. Está em `docs/resultados/criterio-2.md`.
- **Por que RabbitMQ e não Kafka?** Precisamos de fila de trabalho, com ack por mensagem, reentrega e DLQ nativa, e não de replay de histórico.
- **Por que só 3 integrantes?** (Se perguntarem pela regra de 5.) Responder conforme o combinado com o professor no Projeto 01.
