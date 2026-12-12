-- 03_ops_tables.sql — the only table the agent is allowed to write to.

\set ON_ERROR_STOP on

CREATE TABLE IF NOT EXISTS ops.escalations (
    id            BIGSERIAL PRIMARY KEY,
    order_id      TEXT NOT NULL,
    reason        TEXT NOT NULL,
    priority      TEXT NOT NULL CHECK (priority IN ('low','medium','high')),
    created_by    TEXT NOT NULL DEFAULT 'ops-sql-agent',
    approved_by   TEXT NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

COMMENT ON TABLE ops.escalations IS 'Escalation records created by the agent after human approval';

CREATE INDEX IF NOT EXISTS escalations_order_id_idx ON ops.escalations (order_id);

-- agent_writer: INSERT on this one table + the sequence behind id. Nothing else, except
-- column-level SELECT on `id` so `INSERT ... RETURNING id` can report the new record's id.
-- (RETURNING needs SELECT on the returned columns; no other column is readable.)
GRANT INSERT ON ops.escalations TO agent_writer;
GRANT SELECT (id) ON ops.escalations TO agent_writer;
GRANT USAGE ON SEQUENCE ops.escalations_id_seq TO agent_writer;

-- agent_reader can read escalations (default privileges cover new tables; be explicit anyway).
GRANT SELECT ON ops.escalations TO agent_reader;
