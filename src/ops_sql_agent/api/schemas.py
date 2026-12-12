"""Request/response models of the HTTP API (spec §10)."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, StringConstraints


class ChatRequest(BaseModel):
    """A user message. Omit `thread_id` to start a new conversation."""

    thread_id: Annotated[str, StringConstraints(max_length=200)] | None = None
    message: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]


class DecisionRequest(BaseModel):
    """The human's answer to a pending approval."""

    decision: Literal["approve", "reject"]
    reviewer: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    comment: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None = None


class QueryResult(BaseModel):
    columns: list[str]
    rows: list[list[Any]]
    row_count: int
    truncated: bool


class ApprovalRequest(BaseModel):
    """What the approver sees: a Turkish summary plus the exact plan."""

    message: str
    action: dict[str, Any]


class ChatResponse(BaseModel):
    thread_id: str
    status: Literal["answered", "pending_approval"]
    answer: str | None = None
    intent: str | None = None
    sql: str | None = Field(default=None, description="The validated SQL that ran (if any)")
    result: QueryResult | None = None
    attempts: int = 0
    seconds: float = 0.0
    answer_grounded: bool | None = None
    sql_error: str | None = None
    pending_approval: ApprovalRequest | None = None
    write_result: dict[str, Any] | None = None


class HistoryMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str


class ThreadHistory(BaseModel):
    thread_id: str
    messages: list[HistoryMessage]
    pending_approval: ApprovalRequest | None = None


class Check(BaseModel):
    ok: bool
    detail: str = ""


class HealthResponse(BaseModel):
    status: Literal["ok", "degraded"]
    checks: dict[str, Check]
