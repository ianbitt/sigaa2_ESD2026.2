-- Verificação do critério de sucesso 1 (issue #19) no database vagas, depois do k6
-- (tests/carga/criterio1_overbooking.js) e com a fila matriculas.pedidos já vazia.
--
-- Uso (o PostgreSQL do Compose, por dentro do container):
--   docker compose exec -T postgres psql -U vagas_user -d vagas -v turma_id=<TURMA_ID> \
--     < tests/carga/verificar_criterio1.sql
\set ON_ERROR_STOP on
\pset footer off

\echo '== Turma'
SELECT id AS turma_id, capacidade, vagas AS vagas_restantes, versao
  FROM turmas
 WHERE id = :'turma_id';

\echo '== Matrículas gravadas'
SELECT count(*)                                  AS matriculas,
       count(DISTINCT aluno_id)                  AS alunos_distintos,
       count(*) - count(DISTINCT aluno_id)       AS duplicatas
  FROM matriculas
 WHERE turma_id = :'turma_id';

\echo '== Decisões registradas no outbox (uma por pedido processado)'
SELECT tipo,
       payload -> 'dados' ->> 'motivo'           AS motivo,
       count(*)                                  AS eventos,
       count(*) FILTER (WHERE publicado_em IS NULL) AS nao_publicados
  FROM outbox
 WHERE payload -> 'dados' ->> 'turma_id' = :'turma_id'
   AND tipo IN ('matricula_confirmada', 'matricula_recusada')
 GROUP BY 1, 2
 ORDER BY 1, 2;

-- Deve bater com o número de 202 do k6: cada pedido aceito tem exatamente uma decisão.
\echo '== Pedidos decididos'
SELECT count(*)                                          AS decisoes,
       count(DISTINCT payload -> 'dados' ->> 'pedido_id') AS pedidos_distintos
  FROM outbox
 WHERE payload -> 'dados' ->> 'turma_id' = :'turma_id'
   AND tipo IN ('matricula_confirmada', 'matricula_recusada');

\echo '== Veredito'
WITH t AS (
    SELECT capacidade, vagas, versao FROM turmas WHERE id = :'turma_id'
), m AS (
    SELECT count(*) AS total, count(DISTINCT aluno_id) AS distintos
      FROM matriculas
     WHERE turma_id = :'turma_id'
)
SELECT m.total                                   AS matriculas,
       t.capacidade,
       t.vagas                                   AS vagas_restantes,
       m.total - m.distintos                     AS duplicatas,
       -- A vaga descontada e a matrícula gravada saem da mesma transação (ADR-001).
       t.capacidade - t.vagas = m.total          AS desconto_bate_com_matriculas,
       CASE
           WHEN m.total = t.capacidade AND m.total = m.distintos AND t.vagas = 0
           THEN 'APROVADO'
           ELSE 'REPROVADO'
       END                                       AS criterio_1
  FROM t CROSS JOIN m;
