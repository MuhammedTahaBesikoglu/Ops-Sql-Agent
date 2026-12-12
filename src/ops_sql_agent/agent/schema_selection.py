"""Deterministic post-processing of the LLM's table choice.

Small models often pick tables that cannot be joined (reviews + products without order_items)
or the N:M geolocation table for any "state" question. The relationships come from the
semantic layer (`get_business_definitions().relationships`), not from code.
"""

from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

_REL_RE = re.compile(
    r"(?P<lt>\w+\.\w+)\.(?P<lc>\w+)\s*=\s*(?P<rt>\w+\.\w+)\.(?P<rc>\w+)\s*(?:\((?P<card>[^)]*)\))?"
)
GEO_TABLE = "olist.geolocation"
GEO_KEYWORDS = ("koordinat", "enlem", "boylam", "mesafe", "uzaklık", "konum", "harita", "geoloc")
LOCATION_KEYWORDS = ("eyalet", "şehir", "sehir", "bölge", "state", "city")
SELLER_KEYWORDS = ("satıcı", "satici", "seller")


@dataclass(frozen=True)
class Join:
    left_table: str
    left_column: str
    right_table: str
    right_column: str
    cardinality: str

    @property
    def many_to_many(self) -> bool:
        return "N:M" in self.cardinality.upper()

    def sql(self) -> str:
        return (
            f"{self.left_table}.{self.left_column} = {self.right_table}.{self.right_column}"
            f" ({self.cardinality})"
        )


def parse_relationships(lines: list[str]) -> list[Join]:
    """Parse 'olist.a.x = olist.b.y  (N:1)' lines from the semantic layer."""
    joins = []
    for line in lines:
        m = _REL_RE.search(line)
        if m:
            joins.append(
                Join(m["lt"], m["lc"], m["rt"], m["rc"], (m["card"] or "").split(",")[0].strip())
            )
    return joins


def refine_selection(
    question: str, chosen: list[str], available: set[str], joins: list[Join]
) -> list[str]:
    """Fix the LLM's table list: drop unneeded geolocation, add location/bridge tables."""
    q = question.casefold()
    tables = [t for t in dict.fromkeys(chosen) if t in available]
    if GEO_TABLE in tables and not any(k in q for k in GEO_KEYWORDS):
        tables.remove(GEO_TABLE)
    if any(k in q for k in LOCATION_KEYWORDS) and not {"olist.customers", "olist.sellers"} & set(
        tables
    ):
        wanted = "olist.sellers" if any(k in q for k in SELLER_KEYWORDS) else "olist.customers"
        if wanted in available:
            tables.append(wanted)
    return connect_tables(tables, joins)


def connect_tables(tables: list[str], joins: list[Join]) -> list[str]:
    """Add the bridge tables needed to join all selected tables (1:N edges only)."""
    graph: dict[str, set[str]] = {}
    for j in joins:
        if j.many_to_many:
            continue
        graph.setdefault(j.left_table, set()).add(j.right_table)
        graph.setdefault(j.right_table, set()).add(j.left_table)

    result = list(tables)
    in_graph = [t for t in tables if t in graph]
    if len(in_graph) < 2:
        return result
    connected = {in_graph[0]}
    for target in in_graph[1:]:
        if target in connected:
            continue
        path = _shortest_path(graph, connected, target)
        for t in path:
            if t not in result:
                result.append(t)
        connected.update(path)
    return result


def join_keys_text(tables: list[str], joins: list[Join]) -> str:
    """The JOIN conditions among the selected tables, one per line."""
    selected = set(tables)
    lines = [
        f"- {j.sql()}" for j in joins if j.left_table in selected and j.right_table in selected
    ]
    return "\n".join(lines)


def invalid_join_conditions(sql: str, joins: list[Join]) -> list[str]:
    """JOIN ... ON equalities between differently named columns that are not known relationships.

    Catches the classic small-model mistake `p.product_id = r.order_id`. Same-name keys,
    unqualified columns and CTE/subquery aliases are not judged; this is a quality check that
    feeds the fix loop, not a security control (the MCP validator and DB roles are).
    """
    if not joins:
        return []
    try:
        tree = sqlglot.parse_one(sql, read="postgres")
    except ParseError:
        return []  # the MCP validator reports syntax errors
    aliases = {
        t.alias_or_name: f"{t.db}.{t.name}" for t in tree.find_all(exp.Table) if t.db and t.name
    }
    known = {
        frozenset({(j.left_table, j.left_column), (j.right_table, j.right_column)}) for j in joins
    }
    bad = []
    for join in tree.find_all(exp.Join):
        on = join.args.get("on")
        if on is None:
            continue
        for eq in on.find_all(exp.EQ):
            left, right = eq.this, eq.expression
            if not (isinstance(left, exp.Column) and isinstance(right, exp.Column)):
                continue
            if left.name == right.name:
                continue
            lt, rt = aliases.get(left.table), aliases.get(right.table)
            if lt is None or rt is None or lt == rt:
                continue
            if frozenset({(lt, left.name), (rt, right.name)}) not in known:
                bad.append(eq.sql(dialect="postgres"))
    return bad


def _shortest_path(graph: dict[str, set[str]], sources: set[str], target: str) -> list[str]:
    """BFS from any source to target; returns the nodes on the path (incl. target)."""
    previous: dict[str, str | None] = {s: None for s in sources}
    queue = deque(sources)
    while queue:
        node = queue.popleft()
        if node == target:
            path = []
            current: str | None = node
            while current is not None and current not in sources:
                path.append(current)
                current = previous[current]
            return list(reversed(path))
        for nxt in sorted(graph.get(node, ())):
            if nxt not in previous:
                previous[nxt] = node
                queue.append(nxt)
    return []
