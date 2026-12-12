"""The semantic layer must describe the real schema: no invented tables or columns."""

from collections.abc import Callable

import psycopg
import pytest

from ops_sql_agent.config import get_settings
from ops_sql_agent.mcp_server.semantic import load_semantic_layer

Connect = Callable[[str], psycopg.Connection]


@pytest.fixture(scope="module")
def semantic():
    return load_semantic_layer(get_settings().semantic_schema_path)


def test_yaml_loads(semantic) -> None:
    assert len(semantic.tables) == 10
    assert "gecikmis_siparis" in semantic.business_definitions
    assert semantic.raw_yaml.startswith("#")


@pytest.mark.integration
def test_every_table_and_column_exists_and_is_described(semantic, connect: Connect) -> None:
    rows = (
        connect("reader")
        .execute(
            "SELECT table_schema || '.' || table_name, column_name "
            "FROM information_schema.columns WHERE table_schema IN ('olist', 'ops')"
        )
        .fetchall()
    )
    db_columns: dict[str, set[str]] = {}
    for table, column in rows:
        db_columns.setdefault(table, set()).add(column)

    assert set(semantic.tables) == set(db_columns), "tables in YAML and DB differ"
    for table, meta in semantic.tables.items():
        invented = set(meta.columns) - db_columns[table]
        undocumented = db_columns[table] - set(meta.columns)
        assert not invented, f"{table}: YAML describes non-existent columns {invented}"
        assert not undocumented, f"{table}: columns without description {undocumented}"
