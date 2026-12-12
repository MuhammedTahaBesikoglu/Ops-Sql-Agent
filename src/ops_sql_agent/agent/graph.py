"""The agent graph (Phase 4, read-only):

route -> explore_schema -> generate_sql -> execute_sql <-> fix_sql -> answer
  \\-> END (write / out_of_scope / clarify)
"""

from __future__ import annotations

from functools import partial

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from ops_sql_agent.agent import nodes
from ops_sql_agent.agent.context import AgentContext
from ops_sql_agent.agent.state import AgentState


def build_graph(
    checkpointer: BaseCheckpointSaver | None = None, max_attempts: int = 3
) -> CompiledStateGraph:
    """Compile the graph. `max_attempts` bounds the execute/fix loop (spec: 3)."""
    graph = StateGraph(AgentState, context_schema=AgentContext)
    graph.add_node("route", nodes.route)
    graph.add_node("explore_schema", nodes.explore_schema)
    graph.add_node("generate_sql", nodes.generate_sql)
    graph.add_node("execute_sql", nodes.execute_sql)
    graph.add_node("fix_sql", nodes.fix_sql)
    graph.add_node("answer", nodes.answer)

    graph.add_edge(START, "route")
    graph.add_conditional_edges(
        "route", nodes.after_route, {"explore_schema": "explore_schema", "end": END}
    )
    graph.add_edge("explore_schema", "generate_sql")
    graph.add_edge("generate_sql", "execute_sql")
    graph.add_conditional_edges(
        "execute_sql",
        partial(nodes.after_execute, max_attempts=max_attempts),
        {"answer": "answer", "fix_sql": "fix_sql"},
    )
    graph.add_edge("fix_sql", "execute_sql")
    graph.add_edge("answer", END)
    return graph.compile(checkpointer=checkpointer)
