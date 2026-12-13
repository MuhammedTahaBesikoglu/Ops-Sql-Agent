"""Few-shot bank: verified question -> SQL pairs, embedded into `knowledge.sql_examples`.

* `scripts/index_examples.py` (admin) validates `semantic/examples.yaml` and writes the rows.
* The MCP tool `find_similar_queries` (agent_reader) embeds a question and returns the most
  similar pairs (pgvector cosine distance), which the agent shows the model as examples.

Rows carry the embedding model's name, so changing EMBEDDING_MODEL never mixes vector spaces:
search only reads rows of the configured model (re-index after changing it).
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import psycopg
import yaml
from langchain.embeddings import init_embeddings
from langchain_core.embeddings import Embeddings
from pydantic import BaseModel, ConfigDict, Field

from ops_sql_agent.config import Settings
from ops_sql_agent.mcp_server.sql_validator import validate_select

log = logging.getLogger(__name__)

# `<=>` is pgvector's cosine distance; the extension lives in the `knowledge` schema, so the
# operator and type are schema-qualified (the app roles have no search_path into it).
SEARCH_SQL = """
SELECT question, sql, note, tables,
       1 - (embedding OPERATOR(knowledge.<=>) %(vec)s::knowledge.vector) AS similarity
FROM knowledge.sql_examples
WHERE model = %(model)s
ORDER BY embedding OPERATOR(knowledge.<=>) %(vec)s::knowledge.vector
LIMIT %(k)s
"""


class Example(BaseModel):
    """One verified pair from semantic/examples.yaml."""

    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=5)
    sql: str = Field(min_length=10)
    note: str | None = None


def load_examples(path: Path) -> list[Example]:
    """Read the bank; a missing file is an empty bank."""
    if not path.is_file():
        return []
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return [Example.model_validate(item) for item in data.get("examples", [])]


def build_embedder(settings: Settings) -> Embeddings:
    """The embedding model from EMBEDDING_MODEL ("provider:model", like LLM_MODEL)."""
    kwargs: dict[str, Any] = {}
    if settings.embedding_model.startswith("ollama:"):
        kwargs["base_url"] = settings.ollama_base_url
    return init_embeddings(settings.embedding_model, **kwargs)


def vector_literal(values: list[float]) -> str:
    """pgvector text input format: '[0.1,0.2,...]' (cast with ::knowledge.vector)."""
    return "[" + ",".join(repr(float(v)) for v in values) + "]"


def index_examples(
    conn: psycopg.Connection, examples: list[Example], embedder: Embeddings, model: str
) -> int:
    """Replace this model's rows with `examples`. Every SQL must pass the agent's validator.

    Runs in one transaction: on any error the previous index stays as it was.
    """
    if len({e.question for e in examples}) != len(examples):
        raise ValueError("duplicate questions in the examples file")
    tables = [list(validate_select(e.sql, 200).tables) for e in examples]  # raises if invalid
    vectors = embedder.embed_documents([e.question for e in examples]) if examples else []
    with conn.transaction():
        conn.execute("DELETE FROM knowledge.sql_examples WHERE model = %s", (model,))
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO knowledge.sql_examples (model, question, sql, note, tables, embedding)"
                " VALUES (%s, %s, %s, %s, %s, %s::knowledge.vector)",
                [
                    (model, e.question, e.sql.strip(), e.note, t, vector_literal(v))
                    for e, t, v in zip(examples, tables, vectors, strict=True)
                ],
            )
    return len(examples)
