"""Hindsight memory integration and graceful sidecar fallback for OpsLore.

All Hindsight API calls are timed and recorded into a call log (without ever
logging credentials). If Hindsight is unreachable or unconfigured, OpsLore
degrades gracefully to the local JSON sidecar store.
"""

from __future__ import annotations

import re
import time
from typing import Any

from core.config import (
    HINDSIGHT_BANK_ID,
    HINDSIGHT_BANK_NAME,
    get_hindsight_api_key,
    get_hindsight_base_url,
)
from core.store import load_store

INCIDENT_ID_RE = re.compile(r"\b(INC-\d+)\b", re.IGNORECASE)


def _now_ms(start: float) -> int:
    return max(1, int(round((time.perf_counter() - start) * 1000)))


def _record_call(
    call_log: list[dict[str, Any]] | None,
    name: str,
    short_args: str,
    result_count: int,
    ms: int,
    status: str = "ok",
) -> None:
    if call_log is None:
        return
    call_log.append(
        {
            "name": name,
            "short_args": short_args,
            "result_count": result_count,
            "ms": ms,
            "status": status,
        }
    )


def create_hindsight_client() -> Any | None:
    """Create a Hindsight client from environment config, or return None if unconfigured."""
    base_url = get_hindsight_base_url()
    api_key = get_hindsight_api_key()
    if not base_url or not api_key:
        return None
    from hindsight_client import Hindsight

    return Hindsight(base_url=base_url, api_key=api_key)


def ensure_bank(
    client: Any,
    bank_id: str = HINDSIGHT_BANK_ID,
    name: str = HINDSIGHT_BANK_NAME,
    call_log: list[dict[str, Any]] | None = None,
) -> bool:
    """Ensure the memory bank exists, wrapping `create_bank` in try/except."""
    start = time.perf_counter()
    try:
        client.create_bank(bank_id=bank_id, name=name)
        _record_call(
            call_log,
            "create_bank",
            f"bank_id={bank_id!r}, name={name!r}",
            1,
            _now_ms(start),
        )
        return True
    except Exception as exc:
        _record_call(
            call_log,
            "create_bank",
            f"bank_id={bank_id!r}",
            0,
            _now_ms(start),
            status=f"error:{type(exc).__name__}",
        )
        return False


def format_retain_content(incident: dict[str, Any]) -> str:
    """Format an incident into 1-2 plain sentences containing ID and outcome word."""
    inc_id = incident["id"]
    service = incident["service"]
    inc_type = incident["type"]
    fix = str(incident.get("fix", "No fix recorded")).strip().rstrip(".")
    outcome = str(incident.get("outcome", "unverified")).strip().lower()
    root_cause = str(incident.get("root_cause", "")).strip().rstrip(".")
    cond = incident.get("conditions") or {}
    traffic_x = cond.get("traffic_x", 1.0)
    memory_pct = cond.get("memory_pct", 0)
    version = cond.get("version", "unknown")
    region = cond.get("region", "unknown")

    outcome_detail = f"{outcome}, {root_cause}" if root_cause else outcome
    return (
        f"Incident {inc_id}, {service} {inc_type}. "
        f"Fix: {fix}. Outcome: {outcome_detail}. "
        f"Conditions: traffic {traffic_x}x, memory {memory_pct}%, version {version}, region {region}."
    )


def build_incident_tags(incident: dict[str, Any]) -> list[str]:
    """Return Hindsight metadata tags for outcome, service, and type."""
    return [
        f"outcome:{incident.get('outcome', 'unverified')}",
        f"service:{incident.get('service', 'unknown')}",
        f"type:{incident.get('type', 'unknown')}",
    ]


def retain_incident(
    incident: dict[str, Any],
    client: Any | None = None,
    bank_id: str = HINDSIGHT_BANK_ID,
    call_log: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Store an incident in Hindsight (`retain`), retrying without tags if tags are rejected."""
    content = format_retain_content(incident)
    tags = build_incident_tags(incident)

    owns_client = False
    if client is None:
        try:
            client = create_hindsight_client()
            owns_client = client is not None
        except Exception:
            client = None

    if client is None:
        _record_call(
            call_log,
            "retain",
            f"bank_id={bank_id!r}, id={incident.get('id')}",
            0,
            1,
            status="degraded:no_client",
        )
        return {"ok": False, "degraded": True, "content": content, "tags": tags}

    try:
        start = time.perf_counter()
        try:
            client.retain(bank_id=bank_id, content=content, tags=tags)
            _record_call(
                call_log,
                "retain",
                f"bank_id={bank_id!r}, id={incident.get('id')}, tags={tags}",
                1,
                _now_ms(start),
            )
            return {"ok": True, "degraded": False, "content": content, "tags": tags}
        except TypeError:
            # Older/strict signature fallback without tags
            client.retain(bank_id=bank_id, content=content)
            _record_call(
                call_log,
                "retain",
                f"bank_id={bank_id!r}, id={incident.get('id')} (no tags)",
                1,
                _now_ms(start),
            )
            return {"ok": True, "degraded": False, "content": content, "tags": []}
        except Exception as exc:
            # Retry once without tags in case server rejects tags payload
            try:
                client.retain(bank_id=bank_id, content=content)
                _record_call(
                    call_log,
                    "retain",
                    f"bank_id={bank_id!r}, id={incident.get('id')} (retry without tags)",
                    1,
                    _now_ms(start),
                )
                return {"ok": True, "degraded": False, "content": content, "tags": []}
            except Exception:
                _record_call(
                    call_log,
                    "retain",
                    f"bank_id={bank_id!r}, id={incident.get('id')}",
                    0,
                    _now_ms(start),
                    status=f"error:{type(exc).__name__}",
                )
                return {
                    "ok": False,
                    "degraded": True,
                    "error": str(exc),
                    "content": content,
                    "tags": tags,
                }
    finally:
        if owns_client and hasattr(client, "close"):
            try:
                client.close()
            except Exception:
                pass


def _extract_incident_ids(text: str) -> list[str]:
    return [m.upper() for m in INCIDENT_ID_RE.findall(text or "")]


def _normalize_recall_items(response: Any, source_label: str) -> list[dict[str, Any]]:
    results = getattr(response, "results", None)
    if results is None and isinstance(response, dict):
        results = response.get("results", [])
    items: list[dict[str, Any]] = []
    for r in results or []:
        text = getattr(r, "text", None) or (r.get("text") if isinstance(r, dict) else "") or ""
        rtype = getattr(r, "type", None) or (r.get("type") if isinstance(r, dict) else "experience") or "experience"
        tags = getattr(r, "tags", None) or (r.get("tags") if isinstance(r, dict) else None) or []
        ids = _extract_incident_ids(text)
        items.append(
            {
                "text": text,
                "type": rtype,
                "tags": list(tags),
                "incident_ids": ids,
                "source": source_label,
            }
        )
    return items


def _build_query(incident: dict[str, Any]) -> str:
    service = incident.get("service", "")
    inc_type = incident.get("type", "")
    cond = incident.get("conditions") or {}
    summary = incident.get("summary") or ""
    return (
        f"Incident on {service} with {inc_type}. "
        f"Conditions: traffic {cond.get('traffic_x', 1.0)}x, "
        f"memory {cond.get('memory_pct', 0)}%, "
        f"version {cond.get('version', '')}, region {cond.get('region', '')}. "
        f"{summary}"
    ).strip()


def recall_incidents(
    incident: dict[str, Any],
    client: Any | None = None,
    bank_id: str = HINDSIGHT_BANK_ID,
    call_log: list[dict[str, Any]] | None = None,
    store_override: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Recall similar incidents plus failed-fix memories from Hindsight.

    Falls back cleanly to the local sidecar store (`degraded=True`) if
    Hindsight is unconfigured or unreachable.
    """
    query = _build_query(incident)
    store = store_override if store_override is not None else load_store()
    recalled_facts: list[dict[str, Any]] = []
    matched_ids: list[str] = []
    degraded = False
    degraded_reason = ""
    total_ms = 0

    owns_client = False
    if client is None:
        try:
            client = create_hindsight_client()
            owns_client = client is not None
        except Exception as exc:
            client = None
            degraded = True
            degraded_reason = str(exc)

    if client is None:
        degraded = True
        if not degraded_reason:
            degraded_reason = "Memory service unconfigured"
        _record_call(
            call_log,
            "recall",
            f"bank_id={bank_id!r}, query={query[:48]!r}",
            0,
            0,
            status="degraded:offline",
        )
    else:
        try:
            # 1) Primary semantic/keyword recall for similar incidents (low budget for speed)
            t0 = time.perf_counter()
            try:
                resp_main = client.recall(
                    bank_id=bank_id,
                    query=query,
                    budget="low",
                    max_tokens=1024,
                )
            except TypeError:
                resp_main = client.recall(bank_id=bank_id, query=query)
            ms_main = _now_ms(t0)
            total_ms += ms_main
            main_items = _normalize_recall_items(resp_main, "recall:similar")
            _record_call(
                call_log,
                "recall",
                f"bank_id={bank_id!r}, budget='low', query={query[:36]!r}",
                len(main_items),
                ms_main,
            )
            recalled_facts.extend(main_items)

            # 2) Tag-filtered recall specifically for failed fixes
            t1 = time.perf_counter()
            fail_query = f"{incident.get('service', '')} {incident.get('type', '')} failed fix"
            try:
                resp_fail = client.recall(
                    bank_id=bank_id,
                    query=fail_query,
                    tags=["outcome:failed"],
                    tags_match="any_strict",
                    budget="low",
                    max_tokens=768,
                )
            except TypeError:
                resp_fail = client.recall(
                    bank_id=bank_id,
                    query=fail_query,
                    tags=["outcome:failed"],
                )
            ms_fail = _now_ms(t1)
            total_ms += ms_fail
            fail_items = _normalize_recall_items(resp_fail, "recall:outcome:failed")
            _record_call(
                call_log,
                "recall",
                f"bank_id={bank_id!r}, tags=['outcome:failed'], budget='low'",
                len(fail_items),
                ms_fail,
            )
            recalled_facts.extend(fail_items)
        except Exception as exc:
            degraded = True
            degraded_reason = f"{type(exc).__name__}: {exc}"
            err_ms = _now_ms(t0) if "t0" in locals() else 0
            total_ms += err_ms
            _record_call(
                call_log,
                "recall",
                f"bank_id={bank_id!r}, query={query[:44]!r}",
                0,
                err_ms,
                status=f"error:{type(exc).__name__}",
            )
        finally:
            if owns_client and hasattr(client, "close"):
                try:
                    client.close()
                except Exception:
                    pass

    # Supplement from local sidecar when degraded
    if degraded:
        for inc_id, rec in store.items():
            recalled_facts.append(
                {
                    "text": format_retain_content(rec),
                    "type": "local_sidecar",
                    "tags": build_incident_tags(rec),
                    "incident_ids": [inc_id],
                    "source": "sidecar:fallback",
                }
            )

    # De-duplicate identical texts and cap to top 12 facts
    deduped_facts: list[dict[str, Any]] = []
    seen_texts: set[str] = set()
    for fact in recalled_facts:
        norm_text = " ".join(str(fact.get("text") or "").split())
        if not norm_text or norm_text in seen_texts:
            continue
        seen_texts.add(norm_text)
        deduped_facts.append(fact)

    similar = [f for f in deduped_facts if f.get("source") != "recall:outcome:failed"]
    failed = [f for f in deduped_facts if f.get("source") == "recall:outcome:failed"]
    recalled_facts = similar[:8] + failed[:4]
    if len(recalled_facts) < 12:
        extra = [f for f in deduped_facts if f not in recalled_facts]
        recalled_facts += extra[: 12 - len(recalled_facts)]

    # Map top 12 recalled facts back to structured sidecar records
    seen_ids: set[str] = set()
    for fact in recalled_facts:
        for inc_id in fact.get("incident_ids", []):
            if inc_id in store and inc_id not in seen_ids:
                seen_ids.add(inc_id)
                matched_ids.append(inc_id)

    if not degraded:
        # Check if consolidated facts match a same service/type record without repeating INC-xxx
        service = incident.get("service")
        inc_type = incident.get("type")
        for inc_id, rec in store.items():
            if inc_id in seen_ids:
                continue
            if rec.get("service") == service and rec.get("type") == inc_type:
                for fact in recalled_facts:
                    txt = fact.get("text", "").lower()
                    if service in txt and (
                        inc_id.lower() in txt
                        or rec.get("outcome", "").lower() in txt
                        or str(rec.get("conditions", {}).get("memory_pct", "")) in txt
                    ):
                        seen_ids.add(inc_id)
                        matched_ids.append(inc_id)
                        break

    candidates = [store[inc_id] for inc_id in matched_ids if inc_id in store]
    return {
        "candidates": candidates,
        "recalled_facts": recalled_facts,
        "degraded": degraded,
        "degraded_reason": degraded_reason,
        "recall_ms": total_ms,
    }


def reflect_service_lessons(
    service: str,
    client: Any | None = None,
    bank_id: str = HINDSIGHT_BANK_ID,
    call_log: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Use Hindsight `reflect` (if available) to synthesize service-level lessons."""
    owns_client = False
    if client is None:
        try:
            client = create_hindsight_client()
            owns_client = client is not None
        except Exception:
            client = None

    if client is None or not hasattr(client, "reflect"):
        return {"ok": False, "text": "", "degraded": True}

    query = (
        f"Summarize the operational lessons for {service}: "
        "under which conditions fixes succeeded, and which fixes failed and must not be repeated."
    )
    start = time.perf_counter()
    try:
        resp = client.reflect(bank_id=bank_id, query=query, budget="low")
        text = getattr(resp, "text", None) or str(resp)
        _record_call(
            call_log,
            "reflect",
            f"bank_id={bank_id!r}, service={service!r}",
            1 if text else 0,
            _now_ms(start),
        )
        return {"ok": True, "text": text.strip(), "degraded": False}
    except Exception as exc:
        _record_call(
            call_log,
            "reflect",
            f"bank_id={bank_id!r}, service={service!r}",
            0,
            _now_ms(start),
            status=f"error:{type(exc).__name__}",
        )
        return {"ok": False, "text": "", "degraded": True, "error": str(exc)}
    finally:
        if owns_client and hasattr(client, "close"):
            try:
                client.close()
            except Exception:
                pass
