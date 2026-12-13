-- 05_knowledge.sql — few-shot bank: verified question -> SQL pairs with embeddings (pgvector).
--
-- Written only by the admin (scripts/index_examples.py), read by agent_reader through the MCP
-- tool find_similar_queries. The SQL validator does not allowlist this schema, so the
-- LLM-driven run_select cannot query it. agent_writer and agent_state get nothing here.
-- Needs the pgvector image (docker-compose: pgvector/pgvector:*-pg16).

\set ON_ERROR_STOP on

CREATE SCHEMA IF NOT EXISTS knowledge;
COMMENT ON SCHEMA knowledge IS 'Few-shot examples (question -> SQL) for ops-sql-agent';

-- The extension lives in this schema, not in public (which the app roles cannot use).
CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA knowledge;

CREATE TABLE IF NOT EXISTS knowledge.sql_examples (
    id         bigserial PRIMARY KEY,
    model      text        NOT NULL,  -- embedding model, e.g. 'ollama:bge-m3'
    question   text        NOT NULL,
    sql        text        NOT NULL,
    note       text,
    tables     text[]      NOT NULL DEFAULT '{}',  -- schema-qualified tables the SQL reads
    embedding  knowledge.vector NOT NULL,          -- dimension depends on the model
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (model, question)
);
-- A few dozen rows: exact search (sequential scan) is fine, so no ANN index.

REVOKE ALL ON SCHEMA knowledge FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA knowledge FROM PUBLIC;
GRANT USAGE ON SCHEMA knowledge TO agent_reader;
GRANT SELECT ON knowledge.sql_examples TO agent_reader;
