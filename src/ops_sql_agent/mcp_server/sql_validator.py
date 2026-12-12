"""SELECT-only SQL validation with sqlglot (spec §8).

Security property: the SQL that reaches the database is **re-generated from the validated
AST** (without comments), never the raw text the LLM produced. Whatever sqlglot understood
is exactly what runs.

This is one layer of several; the `agent_reader` DB role (SELECT only, 5 s timeout) is the
layer that must hold even if this one is bypassed.

Error messages are written for the LLM so it can fix its own query, hence English.
"""

from __future__ import annotations

from dataclasses import dataclass

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

DIALECT = "postgres"
DEFAULT_MAX_ROWS = 200
HARD_MAX_ROWS = 1000
MAX_SQL_LENGTH = 20_000
ALLOWED_SCHEMAS: frozenset[str] = frozenset({"olist", "ops"})

# Schema names that must not appear anywhere (tables, columns, function qualifiers).
FORBIDDEN_SCHEMAS: frozenset[str] = frozenset({"pg_catalog", "information_schema", "pg_toast"})

# Nodes that write data, change state, or are not plain queries; rejected anywhere in the tree.
FORBIDDEN_NODES: tuple[type[exp.Expression], ...] = (
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Merge,
    exp.Drop,
    exp.Create,
    exp.Alter,
    exp.TruncateTable,
    exp.Grant,
    exp.Revoke,
    exp.Copy,
    exp.Command,
    exp.Set,
    exp.Into,  # SELECT ... INTO creates a table
    exp.Lock,  # FOR UPDATE / FOR SHARE take row locks
    exp.Transaction,
    exp.Commit,
    exp.Rollback,
    exp.Use,
    exp.Analyze,
    exp.LoadData,
    exp.Refresh,
    exp.Cache,
    exp.Uncache,
    exp.Pragma,
    exp.Describe,
    exp.Show,
)

# Function blacklist: exact names and prefixes (lower-case).
FORBIDDEN_FUNCTIONS: frozenset[str] = frozenset(
    {
        "set_config",
        "current_setting",
        "ts_stat",  # executes a query passed as a string
        "nextval",
        "setval",
        "currval",
        "lastval",
        "txid_current",
        "txid_current_if_assigned",
        "inet_server_addr",
        "inet_server_port",
        "inet_client_addr",
        "inet_client_port",
    }
)
FORBIDDEN_FUNCTION_PREFIXES: tuple[str, ...] = (
    "pg_",  # pg_sleep, pg_read_file, pg_ls_dir, pg_terminate_backend, pg_advisory_lock, ...
    "lo_",  # large objects: lo_import, lo_export, ...
    "dblink",
    "query_to_xml",  # these run SQL passed as a string
    "table_to_xml",
    "cursor_to_xml",
    "schema_to_xml",
    "database_to_xml",
)


class SQLValidationError(ValueError):
    """Raised when a query is rejected. `code` is machine-readable, `message` is for the LLM."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class ValidatedQuery:
    """A query that passed validation, ready to execute as `agent_reader`."""

    sql: str
    """Safe SQL re-generated from the AST, comments stripped, LIMIT enforced."""
    tables: tuple[str, ...]
    """Sorted `schema.table` names referenced by the query (CTE names excluded)."""
    limit: int
    """Effective row limit of the outermost query."""
    limit_modified: bool
    """True if the LIMIT was added or lowered by the validator."""


def validate_select(
    sql: str,
    max_rows: int = DEFAULT_MAX_ROWS,
    allowed_schemas: frozenset[str] = ALLOWED_SCHEMAS,
) -> ValidatedQuery:
    """Validate a read-only query and return a safe, LIMIT-enforced version of it.

    Raises:
        SQLValidationError: if the query is not a single, safe SELECT.
        ValueError: if `max_rows` < 1.
    """
    if max_rows < 1:
        raise ValueError("max_rows must be >= 1")
    max_rows = min(max_rows, HARD_MAX_ROWS)

    root = _parse_single_statement(sql)
    _check_root_is_query(root)
    _check_no_forbidden_nodes(root)
    _check_functions(root)
    tables = _check_schemas_and_tables(root, allowed_schemas)
    root, limit, modified = _enforce_limit(root, max_rows)

    return ValidatedQuery(
        sql=root.sql(dialect=DIALECT, comments=False),
        tables=tables,
        limit=limit,
        limit_modified=modified,
    )


# --- steps ----------------------------------------------------------------------------------


def _parse_single_statement(sql: str) -> exp.Expression:
    """Rule 1: exactly one statement. Empty statements (stray `;`) are ignored."""
    if len(sql) > MAX_SQL_LENGTH:
        raise SQLValidationError(
            "too_long", f"Query is too long ({len(sql)} chars, max {MAX_SQL_LENGTH})."
        )
    if not sql.strip():
        raise SQLValidationError("empty", "Query is empty. Send a single SELECT statement.")
    try:
        statements = [s for s in sqlglot.parse(sql, read=DIALECT) if s is not None]
    except SqlglotError as exc:
        raise SQLValidationError(
            "parse_error", f"Could not parse SQL as PostgreSQL: {_first_line(exc)}"
        ) from exc
    if not statements:
        raise SQLValidationError("empty", "Query is empty. Send a single SELECT statement.")
    if len(statements) > 1:
        raise SQLValidationError(
            "multiple_statements",
            f"Only one statement is allowed, got {len(statements)}. "
            "Remove the extra statements and semicolons.",
        )
    return statements[0]


def _check_root_is_query(root: exp.Expression) -> None:
    """Rule 2a: the statement itself is a SELECT or a set operation (UNION/INTERSECT/EXCEPT)."""
    if not isinstance(root, exp.Select | exp.SetOperation):
        kind = root.key.upper() if not isinstance(root, exp.Command) else str(root.this).upper()
        raise SQLValidationError(
            "not_select",
            f"Only read-only SELECT queries are allowed (optionally WITH ... SELECT), "
            f"got {kind}. Data changes go through the dedicated tools, never through SQL.",
        )


def _check_no_forbidden_nodes(root: exp.Expression) -> None:
    """Rule 2b: no DML/DDL/locking/SELECT INTO hidden anywhere (e.g. in a CTE)."""
    for node in root.walk():
        if isinstance(node, FORBIDDEN_NODES):
            raise SQLValidationError(
                "forbidden_statement",
                f"The query contains a forbidden {_describe(node)} clause. "
                "Only plain SELECTs are allowed: no INSERT/UPDATE/DELETE (also not inside "
                "WITH), no SELECT ... INTO, no FOR UPDATE/SHARE.",
            )


def _check_functions(root: exp.Expression) -> None:
    """Rule 4: blacklisted and schema-qualified functions are rejected."""
    for node in root.find_all(exp.Func):
        name = _function_name(node)
        if name in FORBIDDEN_FUNCTIONS or name.startswith(FORBIDDEN_FUNCTION_PREFIXES):
            raise SQLValidationError(
                "forbidden_function",
                f"Function `{name}` is not allowed. Use standard SQL functions "
                "(count, sum, avg, date_trunc, extract, coalesce, ...).",
            )
        if isinstance(node.parent, exp.Dot) and node.parent.expression is node:
            raise SQLValidationError(
                "forbidden_function",
                f"Schema-qualified function call `{node.parent.sql(dialect=DIALECT)}` is not "
                f"allowed. Call `{name}(...)` without a schema prefix.",
            )


def _check_schemas_and_tables(
    root: exp.Expression, allowed_schemas: frozenset[str]
) -> tuple[str, ...]:
    """Rule 3: only `olist`/`ops` tables, schema-qualified; CTE names valid only in scope."""
    allowed_list = ", ".join(sorted(allowed_schemas))

    for ident in root.find_all(exp.Identifier):
        name = ident.name.lower()
        if name in FORBIDDEN_SCHEMAS or name.startswith("pg_temp"):
            raise SQLValidationError(
                "forbidden_schema",
                f"Schema `{name}` is not allowed. Allowed schemas: {allowed_list}. "
                "Use list_tables / describe_table to explore the data model.",
            )

    for column in root.find_all(exp.Column):
        db, catalog = column.args.get("db"), column.args.get("catalog")
        if catalog or (db and db.name.lower() not in allowed_schemas):
            raise SQLValidationError(
                "forbidden_schema",
                f"Column reference `{column.sql(dialect=DIALECT)}` uses a schema outside "
                f"the allowed ones ({allowed_list}).",
            )

    tables: set[str] = set()
    for table in root.find_all(exp.Table):
        if not isinstance(table.this, exp.Identifier):
            continue  # table functions such as generate_series(...): checked as functions
        name = table.name
        schema = table.db.lower()
        if table.catalog:
            raise SQLValidationError(
                "forbidden_schema",
                f"Table `{table.sql(dialect=DIALECT)}` has a database qualifier. "
                f"Use schema.table, e.g. olist.{name}.",
            )
        if not schema:
            if _is_visible_cte(table, name):
                continue
            raise SQLValidationError(
                "unqualified_table",
                f"Table `{name}` must be schema-qualified, e.g. olist.{name}. "
                f"Allowed schemas: {allowed_list}.",
            )
        if schema not in allowed_schemas:
            raise SQLValidationError(
                "forbidden_schema",
                f"Schema `{schema}` is not allowed. Allowed schemas: {allowed_list}. "
                "Use list_tables / describe_table to explore the data model.",
            )
        tables.add(f"{schema}.{name.lower()}")
    return tuple(sorted(tables))


def _enforce_limit(root: exp.Expression, max_rows: int) -> tuple[exp.Expression, int, bool]:
    """Rule 5: ensure the outermost query has `LIMIT n` with n <= max_rows."""
    current = _literal_row_limit(root.args.get("limit"))
    if current is not None and current <= max_rows:
        if isinstance(root.args.get("limit"), exp.Fetch):
            root = root.limit(current, copy=False)  # normalise FETCH FIRST n to LIMIT n
        return root, current, False
    return root.limit(max_rows, copy=False), max_rows, True


# --- helpers --------------------------------------------------------------------------------


def _literal_row_limit(node: exp.Expression | None) -> int | None:
    """Return the integer row count of a LIMIT/FETCH clause, or None if absent/non-literal."""
    if isinstance(node, exp.Limit):
        count = node.expression
    elif isinstance(node, exp.Fetch):
        options = node.args.get("limit_options")
        if options and (options.args.get("percent") or options.args.get("with_ties")):
            return None
        count = node.args.get("count")
    else:
        return None
    if isinstance(count, exp.Literal) and count.is_int:
        return int(count.this)
    return None


def _is_visible_cte(table: exp.Table, name: str) -> bool:
    """True if an enclosing query defines a CTE called `name` (Postgres scoping rules)."""
    target = name.lower()
    node: exp.Expression | None = table.parent
    while node is not None:
        with_clause = node.args.get("with_") or node.args.get("with")
        if isinstance(with_clause, exp.With) and any(
            cte.alias.lower() == target for cte in with_clause.expressions
        ):
            return True
        node = node.parent
    return False


def _function_name(node: exp.Func) -> str:
    """Lower-case function name as written (Anonymous) or sqlglot's canonical name."""
    if isinstance(node, exp.Anonymous):
        return str(node.name).lower()
    return node.sql_name().lower()


def _describe(node: exp.Expression) -> str:
    """Human-readable label for a forbidden node."""
    labels = {exp.Into: "SELECT ... INTO", exp.Lock: "FOR UPDATE/FOR SHARE"}
    for cls, label in labels.items():
        if isinstance(node, cls):
            return label
    return node.key.upper()


def _first_line(exc: Exception) -> str:
    """First line of an exception message, trimmed for the LLM."""
    return str(exc).strip().splitlines()[0][:300] if str(exc).strip() else type(exc).__name__
