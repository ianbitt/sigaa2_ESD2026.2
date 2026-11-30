-- Schema do serviço Vagas (dono da escrita, ADR-001). Também lido pelo Outbox Relay.
-- Fonte da verdade: docs/contratos.md, seção "Banco de dados".
\connect vagas vagas_user

CREATE TABLE turmas (
    id          TEXT PRIMARY KEY,                       -- ex.: 'ESD-T01'
    nome        TEXT NOT NULL,
    capacidade  INT  NOT NULL CHECK (capacidade > 0),
    vagas       INT  NOT NULL CHECK (vagas >= 0),       -- vagas restantes; nunca negativo
    versao      BIGINT NOT NULL DEFAULT 1,              -- sobe 1 a cada mudança da turma
    criado_em   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE matriculas (
    pedido_id   UUID PRIMARY KEY,
    aluno_id    TEXT NOT NULL,
    turma_id    TEXT NOT NULL REFERENCES turmas (id),
    criado_em   TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (aluno_id, turma_id)                         -- barra duplicata em reentregas
);

CREATE TABLE outbox (
    id            BIGSERIAL PRIMARY KEY,
    evento_id     UUID NOT NULL UNIQUE,
    tipo          TEXT NOT NULL,                        -- = routing key no exchange matriculas.eventos
    payload       JSONB NOT NULL,                       -- envelope completo do evento
    criado_em     TIMESTAMPTZ NOT NULL DEFAULT now(),
    publicado_em  TIMESTAMPTZ,                          -- NULL = pendente
    tentativas    INT NOT NULL DEFAULT 0
);

CREATE INDEX outbox_pendentes ON outbox (id) WHERE publicado_em IS NULL;
