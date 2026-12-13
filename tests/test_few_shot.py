"""Few-shot retrieval: indexing into pgvector and the MCP tool find_similar_queries.

Uses a deterministic fake embedder (identical text -> identical vector), so no embedding
server is needed. Rows are written under a test-only model name and removed afterwards.
"""

from collections.abc import Iterator
from typing import Any

import pytest
from langchain_core.embeddings import DeterministicFakeEmbedding, Embeddings
from mcp import Client

from ops_sql_agent.config import get_settings
from ops_sql_agent.knowledge import Example, index_examples
from ops_sql_agent.mcp_server.server import build_server
from ops_sql_agent.mcp_server.sql_validator import SQLValidationError

pytestmark = pytest.mark.integration

MODEL = "test:fake-embedding"
EXAMPLES = [
    Example(
        question="Satıcı eyaletine göre ciro nedir?",
        sql="SELECT s.seller_state, SUM(i.price) FROM olist.order_items i "
        "JOIN olist.sellers s ON s.seller_id = i.seller_id GROUP BY 1",
        note="ciro = SUM(price)",
    ),
    Example(question="Kaç sipariş var?", sql="SELECT count(*) FROM olist.orders"),
]


class BrokenEmbedder(DeterministicFakeEmbedding):
    def embed_query(self, text: str) -> list[float]:
        raise ConnectionError("embedding server down")


@pytest.fixture
def indexed(connect) -> Iterator[None]:
    admin = connect("admin")
    index_examples(admin, EXAMPLES, DeterministicFakeEmbedding(size=32), MODEL)
    yield
    admin.execute("DELETE FROM knowledge.sql_examples WHERE model = %s", (MODEL,))
    admin.commit()


async def find(embedder: Embeddings, model: str = MODEL, **args: Any) -> dict[str, Any]:
    settings = get_settings().model_copy(update={"embedding_model": model})
    async with Client(build_server(settings, embedder=embedder)) as client:
        result = await client.call_tool("find_similar_queries", args)
    assert not result.is_error, result.content
    return result.structured_content


async def test_exact_question_is_the_top_example(indexed) -> None:
    out = await find(
        DeterministicFakeEmbedding(size=32), question=EXAMPLES[0].question, k=2, min_similarity=-1.0
    )
    top = out["examples"][0]
    assert top["question"] == EXAMPLES[0].question
    assert top["similarity"] == pytest.approx(1.0, abs=1e-4)
    assert top["tables"] == ["olist.order_items", "olist.sellers"]
    assert top["note"] == "ciro = SUM(price)"
    assert len(out["examples"]) == 2
    assert out["examples"][0]["similarity"] >= out["examples"][1]["similarity"]


async def test_examples_below_the_threshold_are_dropped(indexed) -> None:
    out = await find(
        DeterministicFakeEmbedding(size=32),
        question="tamamen alakasız bir soru",
        k=3,
        min_similarity=0.99,
    )
    assert out["examples"] == []
    assert "similarity" in out["note"]


async def test_unindexed_model_gives_an_empty_list_with_a_note(indexed) -> None:
    out = await find(
        DeterministicFakeEmbedding(size=32), model="test:not-indexed", question="Kaç sipariş var?"
    )
    assert out["examples"] == []
    assert "no examples indexed" in out["note"]


async def test_embedding_failure_does_not_fail_the_tool(indexed) -> None:
    out = await find(BrokenEmbedder(size=32), question="Kaç sipariş var?")
    assert out["examples"] == []
    assert "embedding failed" in out["note"]


def test_reindexing_replaces_the_model_rows(connect, indexed) -> None:
    admin = connect("admin")
    index_examples(admin, EXAMPLES[:1], DeterministicFakeEmbedding(size=32), MODEL)
    count = admin.execute(
        "SELECT count(*) FROM knowledge.sql_examples WHERE model = %s", (MODEL,)
    ).fetchone()[0]
    assert count == 1


def test_invalid_sql_is_rejected_and_the_index_is_kept(connect, indexed) -> None:
    admin = connect("admin")
    bad = Example(question="Siparişleri sil", sql="DELETE FROM olist.orders")
    with pytest.raises(SQLValidationError):
        index_examples(admin, [*EXAMPLES, bad], DeterministicFakeEmbedding(size=32), MODEL)
    count = admin.execute(
        "SELECT count(*) FROM knowledge.sql_examples WHERE model = %s", (MODEL,)
    ).fetchone()[0]
    assert count == len(EXAMPLES)


async def test_run_select_cannot_read_the_bank(indexed) -> None:
    """The bank is for the tool only: the SQL validator does not allowlist `knowledge`."""
    async with Client(build_server(embedder=DeterministicFakeEmbedding(size=32))) as client:
        result = await client.call_tool(
            "run_select", {"sql": "SELECT question FROM knowledge.sql_examples"}
        )
    assert result.is_error
    assert "knowledge" in result.content[0].text
