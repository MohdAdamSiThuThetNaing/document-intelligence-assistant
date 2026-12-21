"""Conversations: follow-up questions are understood in the context of the earlier turns.

"And in the upside case?" cannot be searched on its own. When a question looks like a
follow-up, the model rewrites it into a standalone question using the last turns ("What is
the operating surplus in the upside scenario for each year?"). Retrieval searches both the
standalone and the original wording, documents the previous answer relied on get a small
reranking boost, and the last turns are given to the answering model as context (never as
evidence: answers still cite only sources).
"""

from __future__ import annotations

import re
import uuid

from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from app.config import get_settings
from app.db import connection
from app.llm import get_provider

_FOLLOW_UP = re.compile(
    r"^(and|also|then|so|but|what about|how about|compare|same|what if|why|which one|and the)\b|"
    r"\b(it|its|that|those|this|these|they|them|their|there|the same|previous|above|earlier|instead)\b", re.I)


class Rewrite(BaseModel):
    standalone_question: str = Field(description="The question rewritten so it can be understood on its own")


REWRITE_SYSTEM = """Rewrite the user's latest question so it can be understood without the conversation.
Resolve words like "it", "that", "the same" and "what about" from the earlier turns. Keep the
user's intent, numbers and names; do not answer the question and do not add new requirements.
If the question already stands on its own, return it unchanged."""


def looks_like_follow_up(question: str) -> bool:
    return len(question.split()) <= 6 or bool(_FOLLOW_UP.search(question))


class ConversationNotFound(Exception):
    pass


def load(conversation_id: str, workspace_id: str, user_id: str | None) -> list[dict]:
    with connection() as conn:
        found = conn.execute(
            "SELECT id FROM conversations WHERE id = %s AND workspace_id = %s AND user_id IS NOT DISTINCT FROM %s",
            (conversation_id, workspace_id, user_id),
        ).fetchone()
        if not found:
            raise ConversationNotFound(conversation_id)
        return conn.execute(
            "SELECT question, standalone_question, answer, created_at FROM conversation_turns "
            "WHERE conversation_id = %s ORDER BY id", (conversation_id,),
        ).fetchall()


def history_text(turns: list[dict]) -> str:
    recent = turns[-get_settings().conversation_turns:]
    return "\n".join(
        f"Q: {t['standalone_question'] or t['question']}\nA: {t['answer'].get('answer', '')[:600]}" for t in recent)


def standalone(question: str, turns: list[dict]) -> str:
    if not turns or not looks_like_follow_up(question):
        return question
    prompt = f"CONVERSATION:\n{history_text(turns)}\n\nLATEST QUESTION: {question}"
    try:
        rewritten = get_provider().generate_json("rewrite", REWRITE_SYSTEM, prompt, Rewrite)["standalone_question"].strip()
    except Exception:  # noqa: BLE001 - fall back to plain concatenation
        last = turns[-1]["standalone_question"] or turns[-1]["question"]
        rewritten = f"{last} {question}"
    return rewritten or question


def focus_documents(turns: list[dict]) -> set[str]:
    if not turns:
        return set()
    return {c["document_id"] for c in turns[-1]["answer"].get("citations", []) if c.get("verified")}


def save_turn(workspace_id: str, user_id: str | None, conversation_id: str | None, question: str,
              standalone_question: str, answer: dict) -> str:
    with connection() as conn, conn.transaction():
        if conversation_id is None:
            conversation_id = str(uuid.uuid4())
            conn.execute(
                "INSERT INTO conversations (id, workspace_id, user_id, title) VALUES (%s,%s,%s,%s)",
                (conversation_id, workspace_id, user_id, question[:120]),
            )
        else:
            conn.execute("UPDATE conversations SET updated_at = now() WHERE id = %s", (conversation_id,))
        conn.execute(
            "INSERT INTO conversation_turns (conversation_id, question, standalone_question, answer) VALUES (%s,%s,%s,%s)",
            (conversation_id, question, standalone_question if standalone_question != question else None,
             Jsonb(_json_safe(answer))),
        )
    return conversation_id


def _json_safe(value):
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_json_safe(v) for v in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def list_conversations(workspace_id: str, user_id: str | None) -> list[dict]:
    with connection() as conn:
        rows = conn.execute(
            "SELECT c.id, c.title, c.updated_at, count(t.id) AS turns FROM conversations c "
            "LEFT JOIN conversation_turns t ON t.conversation_id = c.id "
            "WHERE c.workspace_id = %s AND c.user_id IS NOT DISTINCT FROM %s "
            "GROUP BY c.id ORDER BY c.updated_at DESC LIMIT 30",
            (workspace_id, user_id),
        ).fetchall()
    return [{**r, "id": str(r["id"])} for r in rows]
