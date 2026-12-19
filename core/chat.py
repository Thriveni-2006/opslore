"""Grounded Ask LORE chat pipeline and reviewer `remember:` note retention."""

from __future__ import annotations

import re
import time
from typing import Any

from core.audit import append_audit_entry
from core.config import ALLOWED_SERVICES, ALLOWED_TYPES, HINDSIGHT_BANK_ID
from core.llm import _chat_completion_with_retries
from core.memory import (
    _normalize_recall_items,
    _record_call,
    build_incident_tags,
    create_hindsight_client,
    format_retain_content,
)
from core.store import load_store

NO_PRECEDENT_MSG = "No verified precedent in memory."
_TOKEN_RE = re.compile(r"[a-z0-9\-]{3,}")
_STOPWORDS = {
    "what", "when", "where", "which", "who", "whom", "whose", "why", "how",
    "did", "does", "done", "ever", "for", "the", "and", "that", "this",
    "with", "from", "about", "into", "know", "fixed", "fix", "fail",
    "failed", "work", "worked", "any", "are", "was", "were", "have", "has",
    "had", "can", "could", "there", "their", "incident", "incidents",
}


def is_remember_command(text: str) -> bool:
    """Return True if the message begins with `remember:` (case-insensitive)."""
    return bool(re.match(r"^\s*remember\s*:", text or "", re.IGNORECASE))


def extract_remember_note(text: str) -> str:
    """Extract the note body after `remember:`."""
    return re.sub(r"^\s*remember\s*:\s*", "", text or "", count=1, flags=re.IGNORECASE).strip()


def _infer_service_and_type(question: str) -> tuple[str, str]:
    low = (question or "").lower()
    service = next((s for s in ALLOWED_SERVICES if s in low), "")
    inc_type = next((t for t in ALLOWED_TYPES if t in low), "")
    return service, inc_type


def _question_keywords(question: str) -> list[str]:
    tokens = _TOKEN_RE.findall((question or "").lower())
    return [t for t in tokens if t not in _STOPWORDS]


def _filter_relevant_facts(question: str, facts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep only recalled facts that actually relate to entities/keywords in the question."""
    if not facts:
        return []
    low_q = (question or "").lower()
    inferred_svc, inferred_type = _infer_service_and_type(low_q)

    # Check if the question names an unseen service-like identifier (e.g., billing-worker)
    hyphenated = re.findall(r"\b[a-z]+-[a-z0-9\-]+\b", low_q)
    unknown_entities = [h for h in hyphenated if h not in ALLOWED_SERVICES and h not in ALLOWED_TYPES]

    keywords = _question_keywords(low_q)
    relevant: list[dict[str, Any]] = []
    for fact in facts:
        txt = (fact.get("text") or "").lower()
        tags_txt = " ".join(fact.get("tags") or []).lower()
        combined = f"{txt} {tags_txt}"

        if unknown_entities and not any(ent in combined for ent in unknown_entities):
            continue
        if inferred_svc and inferred_svc not in combined:
            continue
        if inferred_type and inferred_type not in combined:
            # Allow matching if service matched and type wasn't explicitly excluded
            if not inferred_svc:
                continue

        if keywords:
            matches = sum(1 for kw in keywords if kw in combined)
            if matches == 0:
                continue
        relevant.append(fact)
    return relevant


def _template_chat_answer(question: str, facts: list[dict[str, Any]]) -> str:
    if not facts:
        return NO_PRECEDENT_MSG
    top = facts[0].get("text", "").strip()
    if len(facts) == 1:
        return f"Based on memory: {top}"
    second = facts[1].get("text", "").strip()
    return f"Based on {len(facts)} recalled facts: {top} Also: {second}"


def answer_question(
    question: str,
    client: Any | None = None,
    groq_client: Any | None = None,
    bank_id: str = HINDSIGHT_BANK_ID,
    call_log: list[dict[str, Any]] | None = None,
    store_override: dict[str, dict[str, Any]] | None = None,
    memory_enabled: bool = True,
) -> dict[str, Any]:
    """Answer an on-call question grounded ONLY in Hindsight recalled facts."""
    clean_q = (question or "").strip()
    if not clean_q:
        return {
            "answer": "Ask a question about past incidents or type 'remember: <note>'.",
            "facts": [],
            "facts_count": 0,
            "recall_ms": 0,
            "degraded": False,
            "used_fallback": True,
        }

    if not memory_enabled:
        return {
            "answer": "Memory is currently OFF. Turn Hindsight Memory ON to query incident precedents.",
            "facts": [],
            "facts_count": 0,
            "recall_ms": 0,
            "degraded": False,
            "used_fallback": True,
        }

    store = store_override if store_override is not None else load_store()
    recalled_facts: list[dict[str, Any]] = []
    degraded = False
    recall_ms = 0

    owns_client = False
    if client is None:
        try:
            client = create_hindsight_client()
            owns_client = client is not None
        except Exception:
            client = None

    if client is None:
        degraded = True
        _record_call(
            call_log,
            "recall",
            f"bank_id={bank_id!r}, chat_query={clean_q[:40]!r}",
            0,
            1,
            status="degraded:offline",
        )
    else:
        try:
            t0 = time.perf_counter()
            resp = client.recall(bank_id=bank_id, query=clean_q)
            recall_ms = max(1, int(round((time.perf_counter() - t0) * 1000)))
            recalled_facts = _normalize_recall_items(resp, "recall:chat")
            _record_call(
                call_log,
                "recall",
                f"bank_id={bank_id!r}, chat_query={clean_q[:40]!r}",
                len(recalled_facts),
                recall_ms,
            )
        except Exception as exc:
            degraded = True
            _record_call(
                call_log,
                "recall",
                f"bank_id={bank_id!r}, chat_query={clean_q[:40]!r}",
                0,
                1,
                status=f"error:{type(exc).__name__}",
            )
        finally:
            if owns_client and hasattr(client, "close"):
                try:
                    client.close()
                except Exception:
                    pass

    if degraded:
        recalled_facts = [
            {
                "text": format_retain_content(rec),
                "type": "local_sidecar",
                "tags": build_incident_tags(rec),
                "incident_ids": [inc_id],
                "source": "sidecar:fallback",
            }
            for inc_id, rec in store.items()
        ]

    relevant_facts = _filter_relevant_facts(clean_q, recalled_facts)
    if not relevant_facts:
        return {
            "answer": NO_PRECEDENT_MSG,
            "facts": [],
            "facts_count": 0,
            "recall_ms": recall_ms,
            "degraded": degraded,
            "used_fallback": False,
        }

    facts_block = "\n".join(f"- [{f.get('type', 'fact')}] {f.get('text', '')}" for f in relevant_facts[:6])
    prompt = (
        f"Question: {clean_q}\n\n"
        f"Recalled facts:\n{facts_block}\n\n"
        "Answer in at most 2 concise sentences using ONLY the recalled facts above. "
        "Include incident IDs and conditions when present. "
        f"If the recalled facts do not answer the question, reply exactly: {NO_PRECEDENT_MSG}"
    )

    llm_answer = _chat_completion_with_retries(
        messages=[
            {
                "role": "system",
                "content": (
                    "You are OpsLore. Answer strictly from the provided recalled facts. "
                    "Never invent fixes, metrics, or incident IDs."
                ),
            },
            {"role": "user", "content": prompt},
        ],
        client=groq_client,
        max_tokens=180,
        temperature=0.1,
    )

    if llm_answer and len(llm_answer.strip()) >= 8:
        return {
            "answer": llm_answer.strip(),
            "facts": relevant_facts,
            "facts_count": len(relevant_facts),
            "recall_ms": recall_ms,
            "degraded": degraded,
            "used_fallback": False,
        }

    return {
        "answer": _template_chat_answer(clean_q, relevant_facts),
        "facts": relevant_facts,
        "facts_count": len(relevant_facts),
        "recall_ms": recall_ms,
        "degraded": degraded,
        "used_fallback": True,
    }


def retain_chat_note(
    note_text: str,
    user: dict[str, str],
    client: Any | None = None,
    bank_id: str = HINDSIGHT_BANK_ID,
    call_log: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Retain a confirmed `remember:` note with tags `source:chat` and `outcome:unverified`."""
    if (user or {}).get("role") != "reviewer":
        return {"ok": False, "error": "Only a reviewer can record notes."}

    clean_note = (note_text or "").strip()
    if not clean_note:
        return {"ok": False, "error": "Note text cannot be empty."}

    tags = ["source:chat", "outcome:unverified"]
    owns_client = False
    if client is None:
        try:
            client = create_hindsight_client()
            owns_client = client is not None
        except Exception:
            client = None

    ok = False
    degraded = False
    if client is None:
        degraded = True
        _record_call(
            call_log,
            "retain",
            f"bank_id={bank_id!r}, tags={tags}",
            0,
            1,
            status="degraded:no_client",
        )
    else:
        start = time.perf_counter()
        try:
            try:
                client.retain(bank_id=bank_id, content=clean_note, tags=tags)
                _record_call(
                    call_log,
                    "retain",
                    f"bank_id={bank_id!r}, tags={tags}",
                    1,
                    max(1, int(round((time.perf_counter() - start) * 1000))),
                )
                ok = True
            except TypeError:
                client.retain(bank_id=bank_id, content=clean_note)
                _record_call(
                    call_log,
                    "retain",
                    f"bank_id={bank_id!r} (no tags)",
                    1,
                    max(1, int(round((time.perf_counter() - start) * 1000))),
                )
                ok = True
            except Exception as exc:
                try:
                    client.retain(bank_id=bank_id, content=clean_note)
                    _record_call(
                        call_log,
                        "retain",
                        f"bank_id={bank_id!r} (retry no tags)",
                        1,
                        max(1, int(round((time.perf_counter() - start) * 1000))),
                    )
                    ok = True
                except Exception:
                    degraded = True
                    _record_call(
                        call_log,
                        "retain",
                        f"bank_id={bank_id!r}, tags={tags}",
                        0,
                        max(1, int(round((time.perf_counter() - start) * 1000))),
                        status=f"error:{type(exc).__name__}",
                    )
        finally:
            if owns_client and hasattr(client, "close"):
                try:
                    client.close()
                except Exception:
                    pass

    append_audit_entry(
        user=user.get("username", "reviewer"),
        role=user.get("role", "reviewer"),
        incident_id="CHAT-NOTE",
        service="chat-note",
        inc_type="note",
        outcome="unverified",
        fix=clean_note[:160],
        note="Retained via Ask LORE with tags source:chat, outcome:unverified",
        hindsight_ok=ok,
    )
    return {"ok": ok, "degraded": degraded, "tags": tags, "note": clean_note}
