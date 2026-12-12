"""The agent graph.

route -> explore_schema -> generate_sql -> execute_sql <-> fix_sql -> answer            (read)
                                              \\-> propose_action -> human_approval      (write)
                                                   -> create_escalations | reject_action
route -> END (out_of_scope / clarify / unsupported write)

Writes need a checkpointer: `human_approval` pauses with `interrupt()` and the run is resumed
later with `Command(resume={...})` on the same thread_id.
"""

from __future__ import annotations

from functools import partial

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from ops_sql_agent.agent import actions, nodes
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
    graph.add_node("propose_action", actions.propose_action)
    graph.add_node("human_approval", actions.human_approval)
    graph.add_node("create_escalations", actions.create_escalations)
    graph.add_node("reject_action", actions.reject_action)

    graph.add_edge(START, "route")
    graph.add_conditional_edges(
        "route", nodes.after_route, {"explore_schema": "explore_schema", "end": END}
    )
    graph.add_edge("explore_schema", "generate_sql")
    graph.add_edge("generate_sql", "execute_sql")
    graph.add_conditional_edges(
        "execute_sql",
        partial(nodes.after_execute, max_attempts=max_attempts),
        {"answer": "answer", "fix_sql": "fix_sql", "propose_action": "propose_action"},
    )
    graph.add_edge("fix_sql", "execute_sql")
    graph.add_edge("answer", END)

    graph.add_conditional_edges(
        "propose_action", actions.after_propose, {"human_approval": "human_approval", "end": END}
    )
    graph.add_conditional_edges(
        "human_approval",
        actions.after_approval,
        {"create_escalations": "create_escalations", "reject_action": "reject_action"},
    )
    graph.add_edge("create_escalations", END)
    graph.add_edge("reject_action", END)
    return graph.compile(checkpointer=checkpointer)
