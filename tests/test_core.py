"""Offline unit tests for OpsLore core logic, mocked Hindsight memory, and LLM fallbacks."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

from core.audit import append_audit_entry, load_audit_log
from core.auth import authenticate, load_users
from core.compare import compare_conditions
from core.config import (
    VERDICT_DONT_REPEAT,
    VERDICT_GENERIC,
    VERDICT_NO_PRECEDENT,
    VERDICT_RECHECK,
    VERDICT_SAFE,
)
from core.decide import evaluate_incident
from core.llm import generate_explanation, parse_alert
from core.memory import format_retain_content, recall_incidents, retain_incident
from core.store import get_next_incident_id, load_store, upsert_incident
from data.incidents_data import SYNTHETIC_INCIDENTS


def _make_incident(
    service: str = "orders-api",
    inc_type: str = "latency",
    traffic_x: float = 2.4,
    memory_pct: int = 60,
    version: str = "v2.4",
    region: str = "ap-south",
) -> dict:
    return {
        "service": service,
        "type": inc_type,
        "summary": f"{service} {inc_type} alert",
        "conditions": {
            "traffic_x": traffic_x,
            "memory_pct": memory_pct,
            "version": version,
            "region": region,
        },
    }


def test_compare_exact_match_and_score_100():
    past = SYNTHETIC_INCIDENTS[0]  # INC-101: orders-api latency 2.4x, 60%, v2.4, ap-south
    today = _make_incident()
    diff = compare_conditions(today, past)

    assert diff["score"] == 100
    assert diff["critical_differs"] == []
    assert all(item["status"] == "match" for item in diff["items"])
    assert diff["by_key"]["memory"]["text"] == "memory 60% vs 60% (match)"


def test_compare_memory_differs_and_near_credits():
    past = SYNTHETIC_INCIDENTS[0]  # 2.4x, 60%, v2.4, ap-south
    today = _make_incident(traffic_x=2.4, memory_pct=98, version="v2.5", region="ap-east")
    diff = compare_conditions(today, past)

    assert diff["by_key"]["memory"]["status"] == "differs"
    assert diff["by_key"]["memory"]["text"] == "memory 98% vs 60% (differs)"
    assert diff["by_key"]["traffic"]["status"] == "match"
    assert diff["by_key"]["version"]["status"] == "near"
    assert diff["by_key"]["region"]["status"] == "near"
    assert diff["by_key"]["service_type"]["status"] == "match"
    # 0 (memory) + 25 (traffic) + 10 (version near) + 5 (region near) + 10 (service+type) = 50
    assert diff["score"] == 50
    assert "memory" in diff["critical_differs"]


def test_verdict_safe_to_reuse():
    inc_101 = SYNTHETIC_INCIDENTS[0]
    inc_102 = SYNTHETIC_INCIDENTS[1]
    today = _make_incident(traffic_x=2.2, memory_pct=62, version="v2.4", region="ap-south")
    bundle = {"candidates": [inc_101, inc_102], "recalled_facts": [], "degraded": False}

    decision = evaluate_incident(today, recall_bundle=bundle, memory_enabled=True)
    assert decision["verdict"] == VERDICT_SAFE
    assert decision["score"] >= 75
    assert decision["primary_precedent"]["id"] == "INC-101"
    assert len(decision["dont_repeat"]) == 1
    assert decision["dont_repeat"][0]["id"] == "INC-102"
    assert decision["what_would_change"]


def test_verdict_dont_repeat():
    inc_101 = SYNTHETIC_INCIDENTS[0]
    inc_102 = SYNTHETIC_INCIDENTS[1]
    today = _make_incident(traffic_x=1.1, memory_pct=96, version="v2.4", region="ap-south")
    bundle = {"candidates": [inc_101, inc_102], "recalled_facts": [], "degraded": False}

    decision = evaluate_incident(today, recall_bundle=bundle, memory_enabled=True)
    assert decision["verdict"] == VERDICT_DONT_REPEAT
    assert decision["primary_precedent"]["id"] == "INC-102"
    assert decision["score"] >= 60
    assert decision["dont_repeat"][0]["id"] == "INC-102"


def test_verdict_recheck_on_critical_version_drift():
    inc_104 = SYNTHETIC_INCIDENTS[3]  # payments-api latency 2.1x, 58%, v3.1, us-east (success)
    today = _make_incident(
        service="payments-api",
        inc_type="latency",
        traffic_x=2.1,
        memory_pct=58,
        version="v4.0",
        region="us-east",
    )
    bundle = {"candidates": [inc_104], "recalled_facts": [], "degraded": False}

    decision = evaluate_incident(today, recall_bundle=bundle, memory_enabled=True)
    # Score is 80 (version differs -> 0/20), yet critical condition `version` differs -> RE-CHECK
    assert decision["score"] == 80
    assert decision["verdict"] == VERDICT_RECHECK
    assert "v4.0" in decision["what_would_change"] or "Version" in decision["what_would_change"]


def test_verdict_recheck_on_partial_or_unverified():
    inc_108 = SYNTHETIC_INCIDENTS[7]  # auth-service latency unverified
    today = _make_incident(
        service="auth-service",
        inc_type="latency",
        traffic_x=1.8,
        memory_pct=54,
        version="v1.9",
        region="eu-west",
    )
    bundle = {"candidates": [inc_108], "recalled_facts": [], "degraded": False}

    decision = evaluate_incident(today, recall_bundle=bundle, memory_enabled=True)
    assert decision["verdict"] == VERDICT_RECHECK


def test_verdict_no_precedent_abstain_unrelated_and_empty():
    unrelated = SYNTHETIC_INCIDENTS[0]  # orders-api latency
    today = _make_incident(
        service="billing-worker",
        inc_type="deadlock",
        traffic_x=1.0,
        memory_pct=40,
        version="v1.0",
        region="eu-central",
    )
    # Unrelated candidate must be ignored and abstained on
    decision_unrelated = evaluate_incident(
        today,
        recall_bundle={"candidates": [unrelated], "recalled_facts": []},
        memory_enabled=True,
    )
    assert decision_unrelated["verdict"] == VERDICT_NO_PRECEDENT
    assert decision_unrelated["score"] == 0

    # Empty recall results must also abstain cleanly
    decision_empty = evaluate_incident(
        today,
        recall_bundle={"candidates": [], "recalled_facts": []},
        memory_enabled=True,
    )
    assert decision_empty["verdict"] == VERDICT_NO_PRECEDENT


def test_verdict_generic_memory_off():
    today = _make_incident()
    decision = evaluate_incident(today, recall_bundle=None, memory_enabled=False)
    assert decision["verdict"] == VERDICT_GENERIC
    assert decision["precedents_used"] == []
    assert decision["score"] == 0


def test_mocked_hindsight_empty_recall_and_tag_fallback():
    store = {inc["id"]: inc for inc in SYNTHETIC_INCIDENTS}
    call_log: list[dict] = []

    mock_client = MagicMock()
    mock_client.recall.return_value = SimpleNamespace(results=[])

    bundle = recall_incidents(
        _make_incident(),
        client=mock_client,
        call_log=call_log,
        store_override=store,
    )
    assert bundle["candidates"] == []
    assert bundle["recalled_facts"] == []
    assert bundle["degraded"] is False
    assert len(call_log) == 2
    assert all(entry["name"] == "recall" for entry in call_log)

    # Test retain fallback if tags argument is rejected
    def _retain_side_effect(*args, **kwargs):
        if "tags" in kwargs and kwargs["tags"] is not None:
            raise TypeError("tags unsupported")
        return SimpleNamespace(success=True)

    mock_client.retain.side_effect = _retain_side_effect
    retain_log: list[dict] = []
    res = retain_incident(SYNTHETIC_INCIDENTS[0], client=mock_client, call_log=retain_log)
    assert res["ok"] is True
    assert res["tags"] == []
    assert "INC-101" in format_retain_content(SYNTHETIC_INCIDENTS[0])
    assert "success" in format_retain_content(SYNTHETIC_INCIDENTS[0])


def test_mocked_hindsight_degraded_fallback():
    store = {inc["id"]: inc for inc in SYNTHETIC_INCIDENTS}
    call_log: list[dict] = []
    mock_client = MagicMock()
    mock_client.recall.side_effect = ConnectionError("network disabled")

    bundle = recall_incidents(
        _make_incident(),
        client=mock_client,
        call_log=call_log,
        store_override=store,
    )
    assert bundle["degraded"] is True
    assert len(bundle["candidates"]) == len(SYNTHETIC_INCIDENTS)
    assert call_log[0]["status"].startswith("error:")


def test_malformed_and_empty_llm_output_fallbacks():
    malformed_client = MagicMock()
    malformed_client.chat.completions.create.return_value = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="<think>hmm</think> not-json!!"))]
    )

    raw_alert = "2026-12-10T10:00:00Z ERROR [orders-api] Timeout p99 latency memory 97% traffic 1.2x v2.4 ap-south"
    parsed, method = parse_alert(raw_alert, client=malformed_client)
    assert method == "regex"
    assert parsed["service"] == "orders-api"
    assert parsed["type"] == "latency"
    assert parsed["memory_pct"] == 97
    assert parsed["traffic_x"] == 1.2
    assert parsed["version"] == "v2.4"
    assert parsed["region"] == "ap-south"

    empty_client = MagicMock()
    empty_client.chat.completions.create.return_value = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=""))]
    )
    decision = evaluate_incident(_make_incident(), recall_bundle={"candidates": [SYNTHETIC_INCIDENTS[0]]})
    explanation, used_fallback = generate_explanation(
        _make_incident(),
        decision,
        memory_enabled=True,
        client=empty_client,
    )
    assert used_fallback is True
    assert "INC-101" in explanation
    assert VERDICT_SAFE in explanation


def test_auth_store_audit_offline(tmp_path):
    users_file = tmp_path / "users.json"
    users = load_users(users_file)
    assert "oncall" in users and "reviewer" in users
    assert authenticate("oncall", "oncall123", path=users_file)["role"] == "oncall"
    assert authenticate("reviewer", "reviewer123", path=users_file)["role"] == "reviewer"
    assert authenticate("reviewer", "wrongpass", path=users_file) is None

    store_file = tmp_path / "incident_store.json"
    upsert_incident(SYNTHETIC_INCIDENTS[0], path=store_file)
    assert get_next_incident_id(path=store_file) == "INC-102"
    assert len(load_store(path=store_file)) == 1

    audit_file = tmp_path / "audit_log.json"
    append_audit_entry(
        user="reviewer",
        role="reviewer",
        incident_id="INC-111",
        service="orders-api",
        inc_type="latency",
        outcome="success",
        fix="Rolled back promo index config",
        note="Verified p99 < 250ms",
        hindsight_ok=True,
        path=audit_file,
    )
    entries = load_audit_log(path=audit_file)
    assert len(entries) == 1
    assert entries[0]["user"] == "reviewer"
    assert entries[0]["incident_id"] == "INC-111"


def test_synthetic_dataset_invariants():
    assert len(SYNTHETIC_INCIDENTS) == 10
    outcomes = [inc["outcome"] for inc in SYNTHETIC_INCIDENTS]
    assert "partial" in outcomes
    assert "unverified" in outcomes
    types = [inc["type"] for inc in SYNTHETIC_INCIDENTS]
    assert types.count("db-pool") == 1
    orders_latency = [
        inc for inc in SYNTHETIC_INCIDENTS if inc["service"] == "orders-api" and inc["type"] == "latency"
    ]
    assert len(orders_latency) == 2
    assert {inc["outcome"] for inc in orders_latency} == {"success", "failed"}
    assert {inc["conditions"]["memory_pct"] for inc in orders_latency} == {60, 98}
