-- 04_agent_state.sql — storage for the LangGraph checkpointer (pending approvals survive restarts).
--
-- A third role, isolated from the business data: agent_state owns only the `agent_state` schema
-- and has no privileges on olist or ops. agent_reader/agent_writer get nothing here, so the
-- LLM-driven run_select can never read conversation state (the SQL validator also allowlists
-- only olist and ops).

\set ON_ERROR_STOP on

\getenv state_password AGENT_STATE_PASSWORD

SELECT CASE WHEN length(:'state_password') = 0 THEN 1 / 0 END AS "AGENT_STATE_PASSWORD must be set";

SELECT 'CREATE ROLE agent_state'
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agent_state') \gexec

ALTER ROLE agent_state WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS
    PASSWORD :'state_password';
ALTER ROLE agent_state SET statement_timeout = '5s';
ALTER ROLE agent_state SET idle_in_transaction_session_timeout = '30s';

SELECT format('GRANT CONNECT ON DATABASE %I TO agent_state', current_database()) \gexec

-- The checkpointer creates its own tables (checkpoints, checkpoint_writes, ...) on first use,
-- with unqualified names: the role's search_path points them into its schema.
CREATE SCHEMA IF NOT EXISTS agent_state AUTHORIZATION agent_state;
ALTER ROLE agent_state SET search_path = agent_state;
REVOKE ALL ON SCHEMA agent_state FROM PUBLIC;
