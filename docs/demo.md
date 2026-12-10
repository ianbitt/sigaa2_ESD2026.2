# Roteiro da demonstração ao vivo (3 a 4 minutos)

Tudo roda com `scripts/matricula`, na raiz do repositório. Antes de entrar na sala, suba o ambiente (o primeiro build leva alguns minutos) e confira:

```bash
./scripts/matricula up
./scripts/matricula status
./scripts/matricula abrir      # deixa Grafana, Jaeger, RabbitMQ e o Swagger abertos em abas
```

Se o Docker reclamar de sub-redes esgotadas, use `MATRICULA_COMPOSE_FILES=/caminho/net.override.yml` (um override com a sub-rede da rede padrão) em todos os comandos.

## Roteiro

| Tempo | O que digitar | O que mostrar |
| --- | --- | --- |
| 0:00 | `./scripts/matricula status` | Todos os serviços saudáveis, 4 workers de Vagas, Gateway respondendo em `/health`. |
| 0:30 | `./scripts/matricula demo` | Narrar cada passo enquanto ele roda: coordenação abre a turma de 2 vagas, 3 alunos pedem matrícula e todos recebem 202 na hora (o trabalho vai para a fila), 2 viram `confirmada` e 1 `recusada` por `sem_vaga` (zero overbooking), repetir a `Idempotency-Key` devolve o mesmo `pedido_id`, o aluno com id terminado em 9 leva 422, a turma fecha com 0 vagas e os e-mails chegam ao Provedor. |
| 1:30 | (durante o `demo`) | **RabbitMQ** (`:15672`, `matricula` / `matricula`), aba Queues: a fila `matriculas.pedidos` e os consumidores dos workers. **Jaeger** (`:16686`), serviço `gateway`: um trace do `POST /matriculas` atravessando Inscrição, Base Acadêmica, fila e Vagas worker. A Consulta e a Notificação aparecem num segundo trace, que começa no Outbox Relay (o contexto do trace não atravessa o outbox; ver o [ADR-005](adr/0005-observabilidade-opentelemetry-jaeger-prometheus.md)). |
| 2:00 | `./scripts/matricula demo --vagas 20 --rapido` | **Grafana** (`:3001`, `admin` / `admin`), painel RED: o pico de requisições, as latências e a taxa de erro do Gateway. |
| 2:30 | `./scripts/matricula queda inscricao 10` | Derruba a Inscrição por 10 s e a religa. Mostrar no Grafana e em `status` a queda e a recuperação; depois da volta, rodar `demo --rapido` para provar que o fluxo voltou ao normal. |
| 3:15 | `./scripts/matricula carga c1` (opcional, 1 a 2 minutos) | Só se houver tempo: 5.000 alunos por 200 vagas; o final imprime o veredito do SQL (`APROVADO`: 200 matrículas, nenhuma duplicata, `vagas = 0`). |

## Se algo der errado

- **Docker não sobe ou a máquina não aguenta:** não insista em cima do palco. Mostre os resultados já medidos em [`docs/resultados/`](resultados/) (`criterio-1.md` a `criterio-5.md`, com a máquina, os comandos e os números de cada execução) (os critérios 4 e 5 cobrem justamente as quedas).
- **Um serviço ficou fora do ar depois de uma queda:** `./scripts/matricula up` religa o que faltar; `./scripts/matricula down --limpar` seguido de `up` recomeça do zero.
- **Porta 5432 ocupada por um Postgres local:** o `scripts/matricula` nunca usa o Postgres do host; ele entra no container com `docker compose exec`.
- **Demonstração lenta na primeira vez:** rode `demo --rapido` uma vez antes de entrar para aquecer o ambiente.
