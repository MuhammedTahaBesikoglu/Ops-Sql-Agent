-- 02_roles.sql — application roles. Neither role is a superuser or owns any object.
-- Passwords come from the container environment (docker-compose passes them from .env).

\set ON_ERROR_STOP on

\getenv reader_password AGENT_READER_PASSWORD
\getenv writer_password AGENT_WRITER_PASSWORD

-- Fail loudly instead of creating passwordless roles.
SELECT CASE WHEN length(:'reader_password') = 0 OR length(:'writer_password') = 0
            THEN 1 / 0 END AS "AGENT_*_PASSWORD must be set";

-- Create roles if missing (idempotent), then always (re)set attributes and passwords.
SELECT 'CREATE ROLE agent_reader'
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agent_reader') \gexec
SELECT 'CREATE ROLE agent_writer'
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agent_writer') \gexec

ALTER ROLE agent_reader WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS
    PASSWORD :'reader_password';
ALTER ROLE agent_writer WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS
    PASSWORD :'writer_password';

-- Guardrails enforced by the database itself.
ALTER ROLE agent_reader SET statement_timeout = '5s';
ALTER ROLE agent_writer SET statement_timeout = '5s';
ALTER ROLE agent_reader SET idle_in_transaction_session_timeout = '30s';
ALTER ROLE agent_writer SET idle_in_transaction_session_timeout = '30s';
-- Extra layer: every reader transaction is read-only unless explicitly changed.
ALTER ROLE agent_reader SET default_transaction_read_only = on;

SELECT format('GRANT CONNECT ON DATABASE %I TO agent_reader, agent_writer', current_database())
\gexec

-- agent_reader: SELECT only, on olist and ops.
GRANT USAGE ON SCHEMA olist, ops TO agent_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA olist, ops TO agent_reader;
-- Tables created later by the admin (load script, ops tables) are readable automatically.
ALTER DEFAULT PRIVILEGES IN SCHEMA olist GRANT SELECT ON TABLES TO agent_reader;
ALTER DEFAULT PRIVILEGES IN SCHEMA ops   GRANT SELECT ON TABLES TO agent_reader;

-- agent_writer: only schema USAGE on ops here; table-level INSERT is granted in 03_ops_tables.sql.
GRANT USAGE ON SCHEMA ops TO agent_writer;
