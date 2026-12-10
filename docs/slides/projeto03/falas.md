# Roteiro da apresentação do Projeto 03

Cerca de 10 minutos, em três blocos seguidos: começo (Ian), meio (Daniel) e fim (Davi). Cada bloco tem uns 3 minutos. Os números vêm de `README.md` e `docs/resultados/`.

Os slides estão em `slides.html` (fonte) e `slides-projeto03.pdf`. A demo ao vivo, se houver, segue `docs/demo.md` e usa `./scripts/matricula`.

## Começo · Ian (slides 1 a 4, ~3 min)

**1. Capa.** "Somos Ian, Daniel e Davi. O projeto é um sistema de matrícula que aguenta o primeiro minuto do período, quando milhares de alunos disputam poucas vagas ao mesmo tempo."

**2. O problema.** "A carga é desigual: quase nada durante o período, e um pico enorme na abertura da matrícula. Um sistema monolítico, nesse pico, fica lento, cai ou, o pior, vende vaga a mais: duas requisições leem que há uma vaga e as duas matriculam."

**3. Critérios.** "Antes de escrever código, definimos cinco critérios com números, todos medidos no mesmo cenário: 5.000 alunos em 1 minuto disputando 200 vagas. Correção sem overbooking, consulta com p99 abaixo de 200 ms, taxa de sucesso sob sobrecarga, queda de instância no pico e e-mail fora do ar."

**4. Arquitetura.** "A ideia central é separar entrar, decidir e ler. O Gateway é a porta: autentica e protege. A Inscrição valida e põe o pedido numa fila. Os workers de Vagas decidem, um pedido por vez por turma, no banco. A Consulta lê de uma cópia própria, atualizada por eventos. Os números pretos são os seis padrões, um em cada ponto. Agora o Daniel mostra o caminho de um pedido."

## Meio · Daniel (slides 5 a 8, ~3 min)

**5. Jornada de um pedido.** "O aluno só espera a parte síncrona: Gateway e Inscrição, alguns milissegundos. A Inscrição não matricula ninguém: devolve 202 com um recibo, o `pedido_id`. A fila absorve o pico, e o worker decide no ritmo que o banco aguenta. O aluno acompanha pelo status até ficar confirmada."

**6. Zero overbooking (ADR-001).** "Quem garante a vaga é o banco, numa transação só: um `UPDATE` com `vagas > 0`, que é atômico, a matrícula com `UNIQUE` de aluno e turma, e o evento no outbox. O ack na fila só sai depois do commit. Se o worker cai, a fila reentrega e o `UNIQUE` impede a duplicata. Resultado: 5.000 pedidos viram exatamente 200 matrículas, em todas as execuções."

**7. Leitura separada (ADR-002).** "No pico o aluno aperta F5 sem parar. Essas leituras nunca tocam o banco da matrícula: vão para uma cópia da Consulta, com Redis na frente. Cada evento carrega a versão da turma, então um evento atrasado ou repetido é ignorado. O preço é consistência eventual: a tela pode mostrar uma vaga que já acabou por um instante, mas quem decide é o worker, então não há overbooking."

**8. Proteções do Gateway.** "Recusar cedo é melhor que falhar tarde. São três portões: rate limit por aluno, load shedding pelo total em voo e bulkhead por serviço de destino. No pico de 600 pedidos por segundo, com as proteções 100% das matrículas aceitas deram certo; sem elas, só 40%, e o resto esperou 2 s para receber erro. Em todos os casos, exatamente 200 matrículas. Com isso, o Davi mostra o que acontece quando as peças caem."

## Fim · Davi (slides 9 a 13, ~3 a 4 min)

**9. Resiliência.** "Derrubamos peças no meio da carga, de propósito e de forma automatizada. Matamos Inscrição e workers com SIGKILL: tudo voltou em 4,6 s, nenhum pedido perdido nem duplicado. Paramos o RabbitMQ: o outbox guardou o evento e ele chegou 3,3 s depois da volta. Com o e-mail fora a carga inteira, as matrículas seguiram e os e-mails saíram 1,8 s após a volta."

**10. Observabilidade.** "Todos os serviços exportam métricas e traces. À esquerda, o Grafana durante o teste do critério 1. À direita, um pedido de matrícula atravessando Gateway, Inscrição, Base Acadêmica e a fila em 5,6 ms. Foi com isso que achamos o gargalo do critério 2."

**11. Resultados.** "Os cinco critérios foram atendidos, um deles por pouco. O critério 2 não passava com o Gateway em 0,5 CPU: o limite do container o congelava em até 38% do tempo. Demos 1 CPU ao Gateway e cortamos custo por requisição, como validar o JWT uma vez só. Passou em 14 de 16 execuções; as duas falhas foram com a máquina ocupada por outros programas."

**12. Processo e IA.** "Trabalhamos com contratos primeiro: rotas, mensagens e tabelas fixadas antes do código. Isso permitiu que cada um rodasse agentes de IA em paralelo, um PR por issue, todos passando pelo CI com testes de unidade, integração e ponta a ponta. A arquitetura, os ADRs e os contratos foram decisões nossas; cada PR registra o uso de IA."

**13. Limitações.** "O que não resolvemos: a porta de entrada pesa e o próximo passo seriam réplicas do Gateway; o banco de Vagas é ponto único de falha; a ordem de chegada é aproximada; e tudo foi medido num notebook. Obrigado. Perguntas?"

## Perguntas prováveis

- **Por que fila e não matricular direto?** Para que o pico vire uma fila de trabalho e o banco receba só o que aguenta. O aluno recebe 202 na hora.
- **E se o worker cair no meio?** O ack só sai depois do commit; a fila reentrega, e o `UNIQUE` transforma a reentrega em "já processado".
- **Por que não um contador no Redis?** Contador e matrícula ficariam em lugares diferentes, e uma falha entre os dois recria o overbooking.
- **O 14 de 16 do critério 2 conta?** As duas falhas começaram com a máquina ocupada por outros projetos; todas as execuções com a máquina livre passaram. Está documentado em `docs/resultados/criterio-2.md`.
- **Por que RabbitMQ e não Kafka?** Precisamos de fila de trabalho com ack por mensagem, reentrega e DLQ nativa, não de replay de histórico.
