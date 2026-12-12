"""Synchronous HTTP client for the API (used by the Streamlit UI and the eval runner)."""

from __future__ import annotations

from typing import Any, Literal

import httpx

DEFAULT_TIMEOUT = httpx.Timeout(600.0, connect=5.0)
"""Local models can take minutes per question."""


class ApiError(Exception):
    """The API answered with an error (or could not be reached)."""

    def __init__(self, status: int | None, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


class ApiClient:
    """Thin wrapper over the ops-sql-agent HTTP API."""

    def __init__(self, http: httpx.Client) -> None:
        self._http = http

    @classmethod
    def connect(cls, base_url: str, timeout: httpx.Timeout = DEFAULT_TIMEOUT) -> ApiClient:
        return cls(httpx.Client(base_url=base_url, timeout=timeout))

    def chat(self, message: str, thread_id: str | None = None) -> dict[str, Any]:
        return self._request("POST", "/chat", json={"message": message, "thread_id": thread_id})

    def decide(
        self,
        thread_id: str,
        decision: Literal["approve", "reject"],
        reviewer: str,
        comment: str | None = None,
    ) -> dict[str, Any]:
        body = {"decision": decision, "reviewer": reviewer, "comment": comment or None}
        return self._request("POST", f"/chat/{thread_id}/decision", json=body)

    def history(self, thread_id: str) -> dict[str, Any] | None:
        try:
            return self._request("GET", f"/threads/{thread_id}")
        except ApiError as exc:
            if exc.status == 404:
                return None
            raise

    def health(self) -> dict[str, Any]:
        """Health report; a 503 'degraded' answer is returned, not raised."""
        return self._request("GET", "/health", accept=(200, 503))

    def _request(
        self, method: str, path: str, accept: tuple[int, ...] = (200,), **kwargs: Any
    ) -> dict[str, Any]:
        try:
            response = self._http.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            raise ApiError(None, f"API'ye ulaşılamadı: {exc}") from exc
        if response.status_code not in accept:
            raise ApiError(response.status_code, _detail(response))
        return response.json()


def _detail(response: httpx.Response) -> str:
    try:
        detail = response.json().get("detail")
    except ValueError:
        detail = None
    return str(detail or response.text or response.reason_phrase)
