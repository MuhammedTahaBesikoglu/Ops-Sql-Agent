"""Load the Olist CSV files from `data/raw/` into the `olist` schema.

The schema is derived from the CSV headers and a full scan of the values:
  * `*_zip_code_prefix` columns are always TEXT (postal codes keep their leading zeros),
  * otherwise a column becomes SMALLINT/INTEGER/BIGINT, NUMERIC, TIMESTAMP or TEXT,
    whichever is the narrowest type every non-empty value fits. Integers with a leading
    zero (e.g. "01037") are TEXT. Hash IDs (`order_id`, ...) are TEXT because they are hex,
    while ordinals such as `order_item_id` stay integers.

Each table is dropped and recreated, so the script is idempotent. Primary keys are only
added after checking uniqueness in the loaded data; otherwise a plain index is created.

Usage:
    uv run python scripts/load_olist.py [--data-dir data/raw]

Connects as the admin user from `.env` (POSTGRES_ADMIN_USER / POSTGRES_ADMIN_PASSWORD).
"""

from __future__ import annotations

import argparse
import csv
import logging
import re
import sys
import time
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

import psycopg
from psycopg import sql

from ops_sql_agent.config import get_settings

log = logging.getLogger("load_olist")

SCHEMA = "olist"
EXPECTED_FILES = (
    "olist_customers_dataset.csv",
    "olist_geolocation_dataset.csv",
    "olist_order_items_dataset.csv",
    "olist_order_payments_dataset.csv",
    "olist_order_reviews_dataset.csv",
    "olist_orders_dataset.csv",
    "olist_products_dataset.csv",
    "olist_sellers_dataset.csv",
    "product_category_name_translation.csv",
)

# Candidate primary keys; each is verified against the data before being created.
PRIMARY_KEY_CANDIDATES: dict[str, tuple[str, ...]] = {
    "customers": ("customer_id",),
    "orders": ("order_id",),
    "order_items": ("order_id", "order_item_id"),
    "order_payments": ("order_id", "payment_sequential"),
    "order_reviews": ("review_id", "order_id"),
    "products": ("product_id",),
    "sellers": ("seller_id",),
    "product_category_name_translation": ("product_category_name",),
}

# Secondary indexes for common joins and filters (columns must exist in the CSV header).
INDEXES: dict[str, tuple[tuple[str, ...], ...]] = {
    "customers": (("customer_unique_id",), ("customer_state",), ("customer_zip_code_prefix",)),
    "geolocation": (("geolocation_zip_code_prefix",),),
    "orders": (
        ("customer_id",),
        ("order_status",),
        ("order_purchase_timestamp",),
    ),
    "order_items": (("order_id",), ("product_id",), ("seller_id",)),
    "order_payments": (("order_id",),),
    "order_reviews": (("order_id",),),
    "products": (("product_category_name",),),
    "sellers": (("seller_state",),),
}

_INT_RE = re.compile(r"^-?(0|[1-9]\d*)$")
_NUMERIC_RE = re.compile(r"^-?\d+\.\d+$|^-?\d+(\.\d+)?[eE][-+]?\d+$")
_TIMESTAMP_RE = re.compile(r"^\d{4}-\d{2}-\d{2}( \d{2}:\d{2}:\d{2}(\.\d+)?)?$")

_SMALLINT_MAX = 32_767
_INTEGER_MAX = 2_147_483_647
_BIGINT_MAX = 9_223_372_036_854_775_807

# Narrowing order: a column starts as the narrowest candidate and widens as values demand.
_TYPE_ORDER = ("SMALLINT", "INTEGER", "BIGINT", "NUMERIC", "TIMESTAMP", "TEXT")


@dataclass(frozen=True)
class TableSpec:
    """A CSV file mapped to a target table with inferred column types."""

    path: Path
    table: str
    columns: tuple[str, ...]
    types: tuple[str, ...]


def table_name_for(filename: str) -> str:
    """Map a CSV filename to a table name: `olist_order_items_dataset.csv` -> `order_items`."""
    name = Path(filename).stem
    name = name.removeprefix("olist_").removesuffix("_dataset")
    return name


def is_forced_text(column: str) -> bool:
    """Postal-code columns are always TEXT, even if every value looks numeric."""
    return column.endswith("_zip_code_prefix")


def classify_value(value: str) -> str:
    """Return the narrowest SQL type that can hold a single non-empty CSV value."""
    if _INT_RE.match(value):
        magnitude = abs(int(value))
        if magnitude <= _SMALLINT_MAX:
            return "SMALLINT"
        if magnitude <= _INTEGER_MAX:
            return "INTEGER"
        if magnitude <= _BIGINT_MAX:
            return "BIGINT"
        return "NUMERIC"
    if _NUMERIC_RE.match(value):
        return "NUMERIC"
    if _TIMESTAMP_RE.match(value):
        return "TIMESTAMP"
    return "TEXT"


def merge_types(current: str | None, new: str) -> str:
    """Widen `current` so it can also hold `new`. Numbers and timestamps don't mix -> TEXT."""
    if current is None or current == new:
        return new
    numeric = {"SMALLINT", "INTEGER", "BIGINT", "NUMERIC"}
    if current in numeric and new in numeric:
        return max(current, new, key=_TYPE_ORDER.index)
    return "TEXT"


def infer_column_types(header: list[str], rows: Iterable[list[str]]) -> list[str]:
    """Infer one SQL type per column from all rows. Empty strings are NULLs and are ignored."""
    inferred: list[str | None] = [None] * len(header)
    forced = [is_forced_text(col) for col in header]
    for row in rows:
        for i, value in enumerate(row):
            if forced[i] or value == "" or inferred[i] == "TEXT":
                continue
            inferred[i] = merge_types(inferred[i], classify_value(value))
    return [
        "TEXT" if forced[i] or inferred[i] is None else inferred[i]  # all-NULL column -> TEXT
        for i in range(len(header))
    ]


def read_table_spec(path: Path) -> TableSpec:
    """Read a CSV header (BOM-tolerant) and infer column types from a full scan."""
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.reader(f)
        header = [col.strip() for col in next(reader)]
        types = infer_column_types(header, reader)
    return TableSpec(
        path=path, table=table_name_for(path.name), columns=tuple(header), types=tuple(types)
    )


def create_table(cur: psycopg.Cursor, spec: TableSpec) -> None:
    """Drop and recreate the target table."""
    table = sql.Identifier(SCHEMA, spec.table)
    cols = sql.SQL(", ").join(
        sql.SQL("{} {}").format(sql.Identifier(c), sql.SQL(t))
        for c, t in zip(spec.columns, spec.types, strict=True)
    )
    cur.execute(sql.SQL("DROP TABLE IF EXISTS {} CASCADE").format(table))
    cur.execute(sql.SQL("CREATE TABLE {} ({})").format(table, cols))


def copy_csv(cur: psycopg.Cursor, spec: TableSpec, block_size: int = 1 << 20) -> int:
    """Stream the CSV into the table with COPY. Unquoted empty fields become NULL."""
    stmt = sql.SQL(
        "COPY {} ({}) FROM STDIN WITH (FORMAT csv, HEADER true, ENCODING 'UTF8')"
    ).format(
        sql.Identifier(SCHEMA, spec.table),
        sql.SQL(", ").join(sql.Identifier(c) for c in spec.columns),
    )
    with spec.path.open("rb") as f, cur.copy(stmt) as copy:
        while block := f.read(block_size):
            copy.write(block)
    return cur.rowcount


def add_keys_and_indexes(cur: psycopg.Cursor, spec: TableSpec) -> None:
    """Create verified primary keys and the configured secondary indexes."""
    table = sql.Identifier(SCHEMA, spec.table)
    pk = PRIMARY_KEY_CANDIDATES.get(spec.table)
    if pk and all(c in spec.columns for c in pk):
        pk_cols = sql.SQL(", ").join(sql.Identifier(c) for c in pk)
        cur.execute(
            sql.SQL(
                "SELECT count(*) FROM (SELECT 1 FROM {t} GROUP BY {c} HAVING count(*) > 1) d"
            ).format(t=table, c=pk_cols)
        )
        duplicates = cur.fetchone()[0]
        cur.execute(
            sql.SQL("SELECT count(*) FROM {t} WHERE {cond}").format(
                t=table,
                cond=sql.SQL(" OR ").join(
                    sql.SQL("{} IS NULL").format(sql.Identifier(c)) for c in pk
                ),
            )
        )
        nulls = cur.fetchone()[0]
        if duplicates == 0 and nulls == 0:
            cur.execute(sql.SQL("ALTER TABLE {} ADD PRIMARY KEY ({})").format(table, pk_cols))
            log.info("  PK %s(%s)", spec.table, ", ".join(pk))
        else:
            log.warning(
                "  PK skipped on %s(%s): %d duplicate keys, %d NULL keys -> plain index",
                spec.table,
                ", ".join(pk),
                duplicates,
                nulls,
            )
            cur.execute(
                sql.SQL("CREATE INDEX {} ON {} ({})").format(
                    sql.Identifier(f"{spec.table}_{'_'.join(pk)}_idx"), table, pk_cols
                )
            )

    for cols in INDEXES.get(spec.table, ()):
        missing = [c for c in cols if c not in spec.columns]
        if missing:
            log.warning("  index skipped on %s: unknown column(s) %s", spec.table, missing)
            continue
        cur.execute(
            sql.SQL("CREATE INDEX {} ON {} ({})").format(
                sql.Identifier(f"{spec.table}_{'_'.join(cols)}_idx"),
                table,
                sql.SQL(", ").join(sql.Identifier(c) for c in cols),
            )
        )


def check_files(data_dir: Path) -> list[Path]:
    """Ensure all 9 expected CSV files are present."""
    missing = [name for name in EXPECTED_FILES if not (data_dir / name).is_file()]
    if missing:
        raise SystemExit(f"Missing CSV files in {data_dir}: {', '.join(missing)}")
    return [data_dir / name for name in EXPECTED_FILES]


def admin_conninfo() -> str:
    """Build a libpq connection string for the admin user from settings."""
    s = get_settings()
    return psycopg.conninfo.make_conninfo(
        host=s.postgres_host,
        port=s.postgres_port,
        dbname=s.postgres_db,
        user=s.postgres_admin_user,
        password=s.postgres_admin_password.get_secret_value(),
    )


def load(data_dir: Path) -> dict[str, int]:
    """Load every CSV in one transaction per table; return row counts per table."""
    paths = check_files(data_dir)
    counts: dict[str, int] = {}
    with psycopg.connect(admin_conninfo()) as conn:
        for path in paths:
            started = time.perf_counter()
            spec = read_table_spec(path)
            log.info("%s -> %s.%s", path.name, SCHEMA, spec.table)
            log.info(
                "  columns: %s",
                ", ".join(f"{c}:{t}" for c, t in zip(spec.columns, spec.types, strict=True)),
            )
            with conn.transaction(), conn.cursor() as cur:
                create_table(cur, spec)
                rows = copy_csv(cur, spec)
                add_keys_and_indexes(cur, spec)
            conn.execute(sql.SQL("ANALYZE {}").format(sql.Identifier(SCHEMA, spec.table)))
            counts[spec.table] = rows
            log.info("  %d rows loaded in %.1fs", rows, time.perf_counter() - started)

        # Default privileges already cover new tables; re-grant explicitly as a safety net.
        conn.execute("GRANT SELECT ON ALL TABLES IN SCHEMA olist TO agent_reader")
        latest = conn.execute(
            "SELECT max(order_purchase_timestamp)::date FROM olist.orders"
        ).fetchone()[0]
        conn.commit()

    log.info("Row counts:")
    for table, rows in counts.items():
        log.info("  %-40s %10d", f"{SCHEMA}.{table}", rows)
    log.info("Latest order_purchase_timestamp (default REFERENCE_DATE): %s", latest)
    return counts


def already_loaded() -> bool:
    """True if every expected olist table exists and is non-empty (Docker restarts skip reload)."""
    tables = [table_name_for(name) for name in EXPECTED_FILES]
    with psycopg.connect(admin_conninfo()) as conn:
        for table in tables:
            exists = conn.execute(
                "SELECT to_regclass(%s) IS NOT NULL", (f"{SCHEMA}.{table}",)
            ).fetchone()[0]
            if not exists:
                return False
            has_rows = conn.execute(
                sql.SQL("SELECT EXISTS (SELECT 1 FROM {})").format(sql.Identifier(SCHEMA, table))
            ).fetchone()[0]
            if not has_rows:
                return False
    return True


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data-dir", type=Path, default=Path("data/raw"))
    parser.add_argument(
        "--skip-if-loaded",
        action="store_true",
        help="do nothing if all olist tables already exist and have rows (used by Docker)",
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if args.skip_if_loaded and already_loaded():
        log.info("olist tables already loaded; skipping (run without --skip-if-loaded to reload)")
        return 0
    load(args.data_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
