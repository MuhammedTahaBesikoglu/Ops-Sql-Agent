"""Load and query the semantic layer (`semantic/schema.yaml`)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field


class TableSemantics(BaseModel):
    """Human descriptions for one table."""

    description: str = ""
    grain: str | None = None
    columns: dict[str, str] = Field(default_factory=dict)
    notes: list[str] = Field(default_factory=list)


class BusinessDefinition(BaseModel):
    """A named business concept and the SQL that implements it."""

    description: str
    sql: str


class SemanticLayer(BaseModel):
    """The parsed semantic layer plus its raw YAML text (served as an MCP resource)."""

    version: int = 1
    tables: dict[str, TableSemantics] = Field(default_factory=dict)
    relationships: list[str] = Field(default_factory=list)
    business_definitions: dict[str, BusinessDefinition] = Field(default_factory=dict)
    synonyms: dict[str, str] = Field(default_factory=dict)
    data_notes: list[str] = Field(default_factory=list)
    raw_yaml: str = Field(default="", exclude=True)

    def table(self, name: str) -> TableSemantics:
        """Semantics for `schema.table`; empty if the YAML does not describe it."""
        return self.tables.get(name, TableSemantics())


def load_semantic_layer(path: Path) -> SemanticLayer:
    """Parse the YAML file. A missing file yields an empty layer (tools still work)."""
    if not path.is_file():
        return SemanticLayer()
    text = path.read_text(encoding="utf-8")
    data: dict[str, Any] = yaml.safe_load(text) or {}
    return SemanticLayer.model_validate({**data, "raw_yaml": text})
