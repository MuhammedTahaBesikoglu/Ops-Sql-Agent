"""Streamlit UI (spec §10): chat, SQL + result panel, approve/reject for pending actions.

    uv run streamlit run ui/app.py        # API_URL defaults to http://127.0.0.1:8000

Talks only to the HTTP API; it has no database or LLM access of its own.
"""

from __future__ import annotations

import os
import uuid
from typing import Any

import pandas as pd
import streamlit as st

from ops_sql_agent.api.client import ApiClient, ApiError

API_URL = os.environ.get("API_URL", "http://127.0.0.1:8000")
EXAMPLES = [
    "Toplam kaç sipariş var?",
    "2018'de en çok sipariş alan 5 eyalet hangileri?",
    "Tahmini teslim tarihini aşan siparişlerin oranı eyalete göre nedir?",
    "Ödeme yöntemlerine göre toplam ödeme tutarı nedir?",
    "2017 yılında aylık sipariş sayıları nasıl?",
    "Geçen ay kaç sipariş teslim edildi?",
    "Ağustos 2018'de 7 günden fazla geciken siparişler için eskalasyon kaydı aç.",
]
PREVIEW_IDS = 20


def api() -> ApiClient:
    """The API client (tests put their own in session_state before the first run)."""
    if "api" not in st.session_state:
        st.session_state.api = ApiClient.connect(API_URL)
    return st.session_state.api


def init_state() -> None:
    st.session_state.setdefault("thread_id", str(uuid.uuid4()))
    st.session_state.setdefault("turns", [])  # [{"role", "content", "details"}]
    st.session_state.setdefault("pending", None)  # approval request of the current thread
    st.session_state.setdefault("reviewer", os.environ.get("UI_REVIEWER", "operasyon"))


def new_conversation() -> None:
    st.session_state.thread_id = str(uuid.uuid4())
    st.session_state.turns = []
    st.session_state.pending = None


def add_turn(role: str, content: str, details: dict[str, Any] | None = None) -> None:
    st.session_state.turns.append({"role": role, "content": content, "details": details})


def handle_response(body: dict[str, Any]) -> None:
    """Store an API answer as an assistant turn (and the approval request, if any)."""
    if body["status"] == "pending_approval":
        st.session_state.pending = body["pending_approval"]
        text = body.get("answer") or "Bu işlem için onayın gerekiyor (aşağıda)."
    else:
        st.session_state.pending = None
        text = body.get("answer") or "-"
    add_turn("assistant", text, body)


# --- rendering -------------------------------------------------------------------------------


def render_sidebar() -> None:
    with st.sidebar:
        st.header("ops-sql-agent")
        st.caption("Olist siparişleri hakkında Türkçe soru sor; yazma işlemleri onayınla yapılır.")
        st.subheader("Örnek sorular")
        for i, example in enumerate(EXAMPLES):
            if st.button(example, key=f"example-{i}", width="stretch"):
                st.session_state.queued = example
        st.divider()
        st.text_input("Onaylayan (reviewer)", key="reviewer")
        if st.button("Yeni konuşma", width="stretch"):
            new_conversation()
            st.rerun()
        st.caption(f"Thread: `{st.session_state.thread_id}`")
        with st.expander("Sistem durumu"):
            if st.button("Kontrol et", key="health"):
                try:
                    report = api().health()
                except ApiError as exc:
                    st.error(exc.detail)
                else:
                    for name, check in report["checks"].items():
                        icon = "✅" if check["ok"] else "❌"
                        st.write(f"{icon} **{name}**: {check['detail']}")


def render_details(details: dict[str, Any]) -> None:
    """The panel under each answer: SQL, result table, attempts, latency."""
    if not (details.get("sql") or details.get("result")):
        return
    with st.expander("SQL ve sonuç"):
        if details.get("sql"):
            st.code(details["sql"], language="sql")
        result = details.get("result")
        if result:
            frame = pd.DataFrame(result["rows"], columns=result["columns"])
            st.dataframe(frame, hide_index=True)
            if result.get("truncated"):
                st.caption("Sonuç satır limiti nedeniyle kısaltıldı.")
        grounded = details.get("answer_grounded")
        st.caption(
            f"Deneme: {details.get('attempts', 0)} · Süre: {details.get('seconds', 0):.1f} sn · "
            f"Cevap doğrulandı: {'-' if grounded is None else ('evet' if grounded else 'hayır')}"
        )
        if details.get("sql_error"):
            st.caption(f"Son hata: {details['sql_error']}")


def render_turns() -> None:
    for turn in st.session_state.turns:
        with st.chat_message(turn["role"]):
            st.markdown(turn["content"])
            if turn.get("details"):
                render_details(turn["details"])


def render_pending() -> None:
    """Approval card with Onayla / Reddet."""
    request = st.session_state.pending
    if not request:
        return
    action = request["action"]
    with st.container(border=True):
        st.warning(f"**Onay bekliyor:** {action['count']} sipariş için eskalasyon kaydı açılacak.")
        st.markdown(f"**Öncelik:** `{action['priority']}`  \n**Sebep:** {action['reason']}")
        if action.get("skipped_existing"):
            st.caption(
                f"{len(action['skipped_existing'])} sipariş zaten eskalasyonda olduğu için plana "
                "alınmadı."
            )
        with st.expander(f"Siparişler ({action['count']}) ve sorgu"):
            ids = action["order_ids"]
            st.write(", ".join(ids[:PREVIEW_IDS]) + (" ..." if len(ids) > PREVIEW_IDS else ""))
            st.code(action.get("sql") or "", language="sql")
        comment = st.text_input("Not (opsiyonel, ör. red sebebi)", key="decision_comment")
        approve, reject = st.columns(2)
        if approve.button("Onayla", type="primary", width="stretch"):
            decide("approve", comment)
        if reject.button("Reddet", width="stretch"):
            decide("reject", comment)


def decide(decision: str, comment: str) -> None:
    reviewer = (st.session_state.get("reviewer") or "").strip()
    if not reviewer:
        st.error("Onaylayan adını kenar çubuğuna yaz.")
        return
    try:
        with st.spinner("Karar uygulanıyor..."):
            body = api().decide(st.session_state.thread_id, decision, reviewer, comment)
    except ApiError as exc:
        st.error(f"Karar uygulanamadı: {exc.detail}")
        if exc.status == 404:
            st.session_state.pending = None
        return
    handle_response(body)
    st.rerun()


def ask(question: str) -> None:
    add_turn("user", question)
    try:
        with st.spinner("Düşünüyorum... (yerel modelde bir dakikayı bulabilir)"):
            body = api().chat(question, thread_id=st.session_state.thread_id)
    except ApiError as exc:
        add_turn("assistant", f"⚠️ {exc.detail}")
    else:
        handle_response(body)
    st.rerun()


def main() -> None:
    st.set_page_config(page_title="ops-sql-agent", page_icon="📦", layout="wide")
    init_state()
    render_sidebar()
    st.title("📦 Operasyon veri asistanı")
    render_turns()
    render_pending()
    waiting = st.session_state.pending is not None
    if waiting:
        st.info("Yeni soru sormadan önce bekleyen işlemi onayla veya reddet.")
    prompt = st.chat_input("Sorunu yaz...", disabled=waiting)
    question = prompt or (None if waiting else st.session_state.pop("queued", None))
    if question:
        ask(question)


main()
