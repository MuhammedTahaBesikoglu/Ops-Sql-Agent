-- 01_schemas.sql — runs once, as the admin (superuser), on an empty data volume.
-- olist: read-only analytical data (loaded by scripts/load_olist.py)
-- ops:   action tables the agent may write to (only ops.escalations)

\set ON_ERROR_STOP on

CREATE SCHEMA IF NOT EXISTS olist;
CREATE SCHEMA IF NOT EXISTS ops;

COMMENT ON SCHEMA olist IS 'Olist e-commerce dataset (read-only for the agent)';
COMMENT ON SCHEMA ops   IS 'Operational action tables written by ops-sql-agent';

-- Nobody but the admin may use or create objects in the public schema.
REVOKE ALL ON SCHEMA public FROM PUBLIC;

-- Lock the database down by default; app roles get CONNECT explicitly in 02_roles.sql.
-- TEMPORARY is revoked so app roles cannot create temp tables.
SELECT format('REVOKE ALL ON DATABASE %I FROM PUBLIC', current_database()) \gexec
