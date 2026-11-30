-- Read model do serviço Consulta (ADR-002). Atualizado só pelos eventos.
-- Fonte da verdade: docs/contratos.md, seção "Banco de dados".
\connect consulta consulta_user

CREATE TABLE turmas_leitura (
    turma_id         TEXT PRIMARY KEY,
    nome             TEXT,                              -- pode chegar depois do 1º evento de matrícula
    capacidade       INT,
    vagas_restantes  INT NOT NULL,
    versao           BIGINT NOT NULL,
    atualizado_em    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE pedidos_leitura (
    pedido_id      UUID PRIMARY KEY,
    aluno_id       TEXT NOT NULL,
    turma_id       TEXT NOT NULL,
    status         TEXT NOT NULL CHECK (status IN ('confirmada', 'recusada')),
    motivo         TEXT,                                -- só em 'recusada'
    atualizado_em  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX pedidos_leitura_aluno ON pedidos_leitura (aluno_id);
