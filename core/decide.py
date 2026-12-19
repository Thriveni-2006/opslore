"""Deterministic case-based reasoning engine for OpsLore (E = Evaluate)."""

from __future__ import annotations

from typing import Any

from core.compare import compare_conditions
from core.config import (
    VERDICT_DONT_REPEAT,
    VERDICT_GENERIC,
    VERDICT_NO_PRECEDENT,
    VERDICT_RECHECK,
    VERDICT_SAFE,
)


def _rank_key(entry: dict[str, Any]) -> tuple[int, int]:
    """Sort candidates preferring exact service+type match, then higher score."""
    st_status = entry["diff"]["by_key"]["service_type"]["status"]
    exact_st = 1 if st_status == "match" else 0
    return (exact_st, entry["diff"]["score"])


def _build_what_would_change(
    verdict: str,
    primary: dict[str, Any] | None,
    diff: dict[str, Any] | None,
) -> str:
    if verdict == VERDICT_GENERIC:
        return "Turning Hindsight memory ON would evaluate past incident precedents and their conditions."
    if verdict == VERDICT_NO_PRECEDENT or not primary or not diff:
        return (
            "Logging a verified incident for this service and failure type would establish "
            "a precedent to evaluate against future alerts."
        )

    differing = [
        item for item in diff["items"] if item["status"] in ("differs", "near") and item["key"] != "service_type"
    ]
    diff_names = [f"{item['label'].lower()} ({item['today']} vs {item['past']})" for item in differing]
    inc_id = primary["id"]

    if verdict == VERDICT_DONT_REPEAT:
        mem_item = diff["by_key"]["memory"]
        if mem_item["status"] in ("match", "near"):
            return (
                f"If memory and traffic moved outside the failure window of {inc_id} "
                f"(currently {mem_item['today']} vs failed precedent {mem_item['past']}), "
                "this failure block would no longer apply."
            )
        return (
            f"If today's conditions diverged from failed precedent {inc_id} "
            "(below score 60), this failure would no longer block other options."
        )

    if verdict == VERDICT_RECHECK:
        if diff_names:
            joined = " and ".join(diff_names[:2])
            return (
                f"Bringing {joined} within tolerance of {inc_id} would raise the applicability "
                "score to >=75 with no critical drift and flip this verdict to SAFE TO REUSE."
            )
        return (
            f"Confirming a verified successful outcome under today's exact conditions would "
            f"promote this from {VERDICT_RECHECK} to {VERDICT_SAFE}."
        )

    # VERDICT_SAFE
    return (
        f"If memory drifted more than 15 points from {diff['by_key']['memory']['past']} "
        f"or the major version changed from {diff['by_key']['version']['past']}, "
        f"the verdict would drop to {VERDICT_RECHECK}."
    )


def _build_checklist(verdict: str, incident: dict[str, Any], primary: dict[str, Any] | None) -> list[str]:
    service = incident.get("service", "target service")
    inc_type = incident.get("type", "incident")
    fix = primary.get("fix", "") if primary else ""

    if verdict == VERDICT_SAFE and primary:
        return [
            f"Confirm {service} metrics match {primary['id']} baseline (no unbounded memory leak).",
            f"Human approval: review and apply precedent fix — {fix}.",
            f"Verify p99 latency and error rate stabilize for 10 minutes after change.",
            "Record verified outcome in OpsLore to reinforce precedent confidence.",
        ]
    if verdict == VERDICT_RECHECK and primary:
        return [
            f"Inspect differing conditions before reusing {primary['id']} ({fix}).",
            f"Check {service} heap profile, GC pause times, and release changelog for version drift.",
            "Run a canary or read-only diagnostic before applying any production change.",
            "Record the verified outcome so future on-call shifts have exact condition coverage.",
        ]
    if verdict == VERDICT_DONT_REPEAT and primary:
        return [
            f"Do NOT repeat failed fix from {primary['id']}: {fix}.",
            f"Inspect {service} for the recorded root cause: {primary.get('root_cause', 'resource exhaustion')}.",
            "Capture heap dump / connection pool state before rolling or restarting pods.",
            "Escalate or apply an alternate root-cause remediation with human approval.",
        ]
    if verdict == VERDICT_GENERIC:
        return [
            f"Check recent deployments and resource saturation on {service} ({inc_type}).",
            "Inspect application error logs, upstream dependencies, and pod health.",
            "Enable OpsLore memory to check verified precedents and known failed fixes.",
            "Obtain human approval before executing any mitigation in production.",
        ]
    # VERDICT_NO_PRECEDENT
    return [
        f"Abstaining from fix reuse: no matching precedent found for {service} ({inc_type}).",
        f"Verify {service} dashboards (CPU, heap/RSS memory, DB pool, downstream RPC latency).",
        "Check recent config/version rollouts and compare against healthy regions.",
        "After human-approved mitigation, log the verified outcome in OpsLore.",
    ]


def evaluate_incident(
    incident: dict[str, Any],
    recall_bundle: dict[str, Any] | None = None,
    memory_enabled: bool = True,
) -> dict[str, Any]:
    """Evaluate today's incident against recalled precedents using plain Python rules.

    Exact verdicts:
      - GENERIC (memory off)
      - DON'T REPEAT
      - SAFE TO REUSE
      - RE-CHECK BEFORE REUSE
      - NO PRECEDENT, INVESTIGATE
    """
    if not memory_enabled:
        return {
            "verdict": VERDICT_GENERIC,
            "score": 0,
            "one_sentence_answer": (
                "Memory is turned off; providing a generic unverified checklist without incident precedents."
            ),
            "primary_precedent": None,
            "condition_diff": None,
            "what_would_change": _build_what_would_change(VERDICT_GENERIC, None, None),
            "dont_repeat": [],
            "precedents_used": [],
            "evidence_trail": [],
            "why_bullets": [
                {
                    "incident_id": "NONE",
                    "outcome": "unverified",
                    "text": "Memory toggle is OFF; Hindsight recall and condition matching were skipped.",
                }
            ],
            "checklist": _build_checklist(VERDICT_GENERIC, incident, None),
            "degraded": False,
            "degraded_reason": "",
        }

    bundle = recall_bundle or {}
    candidates = bundle.get("candidates") or []
    recalled_facts = bundle.get("recalled_facts") or []
    degraded = bool(bundle.get("degraded", False))
    degraded_reason = str(bundle.get("degraded_reason") or "")

    evaluated: list[dict[str, Any]] = []
    for cand in candidates:
        diff = compare_conditions(incident, cand)
        st_status = diff["by_key"]["service_type"]["status"]
        # Filter out completely unrelated incidents (both service and type differ)
        if st_status == "differs":
            continue
        evaluated.append({"incident": cand, "diff": diff})

    evaluated.sort(key=_rank_key, reverse=True)

    # Separate by outcome buckets
    failed_entries = [
        e for e in evaluated if str(e["incident"].get("outcome", "")).lower() == "failed"
    ]
    success_entries = [
        e for e in evaluated if str(e["incident"].get("outcome", "")).lower() == "success"
    ]
    caution_entries = [
        e
        for e in evaluated
        if str(e["incident"].get("outcome", "")).lower() in ("partial", "unverified")
    ]

    # Don't-repeat warnings include failed precedents for the same service or type
    dont_repeat = [
        {
            "id": e["incident"]["id"],
            "service": e["incident"]["service"],
            "type": e["incident"]["type"],
            "fix": e["incident"].get("fix", ""),
            "root_cause": e["incident"].get("root_cause", ""),
            "conditions": e["incident"].get("conditions", {}),
            "score": e["diff"]["score"],
            "condition_diff": e["diff"],
        }
        for e in failed_entries
    ]

    best_failed = failed_entries[0] if failed_entries else None
    best_success = success_entries[0] if success_entries else None
    best_caution = caution_entries[0] if caution_entries else None

    best_failed_score = best_failed["diff"]["score"] if best_failed else -1
    best_success_score = best_success["diff"]["score"] if best_success else -1

    verdict = VERDICT_NO_PRECEDENT
    primary_entry: dict[str, Any] | None = None

    # 1. Check DON'T REPEAT: failed precedent matches today's conditions at score >= 60
    #    and is at least as close as (or blocks) any successful precedent.
    if best_failed and best_failed_score >= 60:
        if not best_success or best_failed_score >= best_success_score or best_success_score < 75:
            verdict = VERDICT_DONT_REPEAT
            primary_entry = best_failed

    # 2. Check SAFE TO REUSE / RE-CHECK BEFORE REUSE from successful precedent
    if primary_entry is None and best_success and best_success_score >= 40:
        primary_entry = best_success
        has_critical_diff = bool(best_success["diff"]["critical_differs"])
        if best_success_score >= 75 and not has_critical_diff:
            verdict = VERDICT_SAFE
        else:
            verdict = VERDICT_RECHECK

    # 3. Check partial/unverified precedent if no success/blocking failure applies
    if primary_entry is None and best_caution and best_caution["diff"]["score"] >= 40:
        primary_entry = best_caution
        verdict = VERDICT_RECHECK

    if primary_entry is None:
        # Abstain: no relevant precedent at score >= 40
        why_bullets = [
            {
                "incident_id": "ABSTAIN",
                "outcome": "unverified",
                "text": (
                    f"No recalled precedent for {incident.get('service')} ({incident.get('type')}) "
                    "met the minimum applicability threshold (>= 40)."
                ),
            }
        ]
        return {
            "verdict": VERDICT_NO_PRECEDENT,
            "score": 0,
            "one_sentence_answer": (
                f"No relevant precedent found for {incident.get('service')} {incident.get('type')}; "
                "abstain from automated fix reuse and investigate safely."
            ),
            "primary_precedent": None,
            "condition_diff": None,
            "what_would_change": _build_what_would_change(VERDICT_NO_PRECEDENT, None, None),
            "dont_repeat": dont_repeat,
            "precedents_used": [],
            "evidence_trail": recalled_facts,
            "why_bullets": why_bullets,
            "checklist": _build_checklist(VERDICT_NO_PRECEDENT, incident, None),
            "degraded": degraded,
            "degraded_reason": degraded_reason,
        }

    primary_inc = primary_entry["incident"]
    primary_diff = primary_entry["diff"]
    score = primary_diff["score"]

    if verdict == VERDICT_DONT_REPEAT:
        one_sentence = (
            f"Do not repeat {primary_inc['id']}'s fix ({primary_inc.get('fix')}); "
            f"it failed under {score}/100 matching conditions."
        )
    elif verdict == VERDICT_SAFE:
        one_sentence = (
            f"Precedent {primary_inc['id']} succeeded under matching conditions ({score}/100); "
            "safe to reuse with human approval."
        )
    else:
        drift_desc = ", ".join(primary_diff["critical_differs"]) or "conditions"
        one_sentence = (
            f"Precedent {primary_inc['id']} ({primary_inc.get('outcome')}) scored {score}/100 "
            f"with drift in {drift_desc}; re-check before reusing."
        )

    precedents_used = [
        {
            "id": e["incident"]["id"],
            "service": e["incident"]["service"],
            "type": e["incident"]["type"],
            "outcome": e["incident"].get("outcome", "unverified"),
            "score": e["diff"]["score"],
            "fix": e["incident"].get("fix", ""),
            "root_cause": e["incident"].get("root_cause", ""),
            "conditions": e["incident"].get("conditions", {}),
            "condition_diff": e["diff"],
        }
        for e in evaluated[:5]
    ]

    why_bullets: list[dict[str, str]] = []
    for e in evaluated[:4]:
        inc = e["incident"]
        d = e["diff"]
        diff_summary = "; ".join(item["text"] for item in d["items"][:3])
        why_bullets.append(
            {
                "incident_id": inc["id"],
                "outcome": str(inc.get("outcome", "unverified")).lower(),
                "text": f"Score {d['score']}/100 — {inc.get('fix', '')} ({diff_summary}).",
            }
        )

    return {
        "verdict": verdict,
        "score": score,
        "one_sentence_answer": one_sentence,
        "primary_precedent": primary_inc,
        "condition_diff": primary_diff,
        "what_would_change": _build_what_would_change(verdict, primary_inc, primary_diff),
        "dont_repeat": dont_repeat,
        "precedents_used": precedents_used,
        "evidence_trail": recalled_facts,
        "why_bullets": why_bullets,
        "checklist": _build_checklist(verdict, incident, primary_inc),
        "degraded": degraded,
        "degraded_reason": degraded_reason,
    }
