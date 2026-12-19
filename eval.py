"""Evaluation benchmark for OpsLore across 6 held-out synthetic incidents.

Compares three modes on identical held-out incidents:
  1. Memory OFF        -> GENERIC (memory off)
  2. Naive top-recall  -> blindly trusts top recalled service+type incident without condition checks
  3. Condition-aware LORE -> deterministic applicability scoring + failed-fix blocking + abstention

Prints a Markdown summary table and writes `data/eval_results.json`.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from core.config import (
    EVAL_RESULTS_PATH,
    HINDSIGHT_BANK_ID,
    VERDICT_DONT_REPEAT,
    VERDICT_NO_PRECEDENT,
    VERDICT_RECHECK,
    VERDICT_SAFE,
)
from core.decide import evaluate_incident
from core.memory import build_incident_tags, format_retain_content, recall_incidents
from core.store import load_store
from data.incidents_data import SYNTHETIC_INCIDENTS

HELD_OUT_INCIDENTS: list[dict[str, Any]] = [
    {
        "id": "EVAL-01",
        "service": "orders-api",
        "type": "latency",
        "summary": "orders-api checkout latency spike at 2.2x flash traffic, heap steady at 62%",
        "conditions": {"traffic_x": 2.2, "memory_pct": 62, "version": "v2.4", "region": "ap-south"},
        "expected_verdict": VERDICT_SAFE,
    },
    {
        "id": "EVAL-02",
        "service": "orders-api",
        "type": "latency",
        "summary": "orders-api p99 latency degradation at 1.1x traffic with memory at 96%",
        "conditions": {"traffic_x": 1.1, "memory_pct": 96, "version": "v2.4", "region": "ap-south"},
        "expected_verdict": VERDICT_DONT_REPEAT,
    },
    {
        "id": "EVAL-03",
        "service": "payments-api",
        "type": "latency",
        "summary": "payments-api settlement latency surge on new v4.0 release with 91% memory",
        "conditions": {"traffic_x": 2.0, "memory_pct": 91, "version": "v4.0", "region": "us-east"},
        "expected_verdict": VERDICT_RECHECK,
    },
    {
        "id": "EVAL-04",
        "service": "search-indexer",
        "type": "oom",
        "summary": "search-indexer bulk worker memory hit 95% during catalog reindex",
        "conditions": {"traffic_x": 1.3, "memory_pct": 95, "version": "v4.2", "region": "us-east"},
        "expected_verdict": VERDICT_DONT_REPEAT,
    },
    {
        "id": "EVAL-05",
        "service": "payments-api",
        "type": "db-pool",
        "summary": "payments-api postgres QueuePool exhausted at 2.7x traffic and 66% memory",
        "conditions": {"traffic_x": 2.7, "memory_pct": 66, "version": "v3.0", "region": "us-east"},
        "expected_verdict": VERDICT_DONT_REPEAT,
    },
    {
        "id": "EVAL-06",
        "service": "billing-worker",
        "type": "deadlock",
        "summary": "billing-worker invoice finalizer deadlock in eu-central with no prior history",
        "conditions": {"traffic_x": 1.0, "memory_pct": 42, "version": "v1.0", "region": "eu-central"},
        "expected_verdict": VERDICT_NO_PRECEDENT,
    },
]


def _naive_top_recall_verdict(case: dict[str, Any], candidates: list[dict[str, Any]]) -> str:
    """Baseline: picks the first/top recalled incident without condition checks or abstention."""
    if not candidates:
        return VERDICT_NO_PRECEDENT

    # Rank naively only by matching service/type order (first recorded match wins, ignoring numeric conditions)
    ranked = sorted(
        candidates,
        key=lambda c: (
            1 if c.get("service") == case.get("service") and c.get("type") == case.get("type") else 0,
            1 if c.get("service") == case.get("service") or c.get("type") == case.get("type") else 0,
        ),
        reverse=True,
    )
    top = ranked[0]
    outcome = str(top.get("outcome", "unverified")).lower()
    if outcome == "success":
        return VERDICT_SAFE
    if outcome == "failed":
        return VERDICT_DONT_REPEAT
    return VERDICT_RECHECK


def _build_local_store() -> dict[str, dict[str, Any]]:
    store = load_store()
    if store:
        return store
    return {inc["id"]: inc for inc in SYNTHETIC_INCIDENTS}


def run_evaluation(use_hindsight: bool = True) -> dict[str, Any]:
    """Run all 6 held-out cases across the 3 modes and return structured results."""
    store = _build_local_store()
    rows: list[dict[str, Any]] = []
    source_mode = "local_store"

    for case in HELD_OUT_INCIDENTS:
        if use_hindsight:
            bundle = recall_incidents(case, bank_id=HINDSIGHT_BANK_ID, store_override=store)
            if not bundle.get("degraded"):
                source_mode = "hindsight+sidecar"
        else:
            bundle = {
                "candidates": list(store.values()),
                "recalled_facts": [
                    {
                        "text": format_retain_content(rec),
                        "type": "local_sidecar",
                        "tags": build_incident_tags(rec),
                        "incident_ids": [inc_id],
                        "source": "sidecar:eval",
                    }
                    for inc_id, rec in store.items()
                ],
                "degraded": True,
                "degraded_reason": "offline eval",
                "recall_ms": 0,
            }

        mem_off_dec = evaluate_incident(case, recall_bundle=None, memory_enabled=False)
        naive_verdict = _naive_top_recall_verdict(case, bundle.get("candidates") or [])
        lore_dec = evaluate_incident(case, recall_bundle=bundle, memory_enabled=True)

        expected = case["expected_verdict"]
        rows.append(
            {
                "id": case["id"],
                "service": case["service"],
                "type": case["type"],
                "expected": expected,
                "memory_off": mem_off_dec["verdict"],
                "memory_off_correct": mem_off_dec["verdict"] == expected,
                "naive_recall": naive_verdict,
                "naive_recall_correct": naive_verdict == expected,
                "lore": lore_dec["verdict"],
                "lore_score": lore_dec["score"],
                "lore_correct": lore_dec["verdict"] == expected,
            }
        )

    total = len(rows)
    summary = {
        "memory_off_correct": sum(1 for r in rows if r["memory_off_correct"]),
        "naive_recall_correct": sum(1 for r in rows if r["naive_recall_correct"]),
        "lore_correct": sum(1 for r in rows if r["lore_correct"]),
        "total": total,
    }

    return {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source_mode": source_mode,
        "synthetic_data": True,
        "summary": summary,
        "cases": rows,
    }


def format_markdown_table(results: dict[str, Any]) -> str:
    """Format evaluation results as a Markdown comparison table."""
    lines = [
        "| Case | Service / Type | Expected | Memory OFF | Naive Top-Recall | Condition-Aware LORE |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for r in results["cases"]:
        m_mark = "PASS" if r["memory_off_correct"] else "FAIL"
        n_mark = "PASS" if r["naive_recall_correct"] else "FAIL"
        l_mark = "PASS" if r["lore_correct"] else "FAIL"
        lines.append(
            f"| {r['id']} | {r['service']} / {r['type']} | {r['expected']} | "
            f"{r['memory_off']} ({m_mark}) | {r['naive_recall']} ({n_mark}) | "
            f"{r['lore']} [{r['lore_score']}] ({l_mark}) |"
        )
    s = results["summary"]
    total = s["total"]
    lines.append(
        f"| **Total Correct** | **6 held-out synthetic cases** | **{total}/{total}** | "
        f"**{s['memory_off_correct']}/{total}** | **{s['naive_recall_correct']}/{total}** | "
        f"**{s['lore_correct']}/{total}** |"
    )
    return "\n".join(lines)


def main() -> int:
    results = run_evaluation(use_hindsight=True)
    EVAL_RESULTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    EVAL_RESULTS_PATH.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(f"Evaluation source: {results['source_mode']} (synthetic held-out dataset)")
    print()
    print(format_markdown_table(results))
    print()
    print(f"Saved results to {EVAL_RESULTS_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
