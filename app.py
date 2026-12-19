"""OpsLore — Applicability-aware on-call incident console & voice/chat assistant."""

from __future__ import annotations

import hashlib
import html
import json
import time
from typing import Any

import streamlit as st

from core.audit import append_audit_entry, load_audit_log
from core.auth import authenticate
from core.chat import (
    answer_question,
    extract_remember_note,
    is_remember_command,
    retain_chat_note,
)
from core.config import (
    ALLOWED_OUTCOMES,
    ALLOWED_REGIONS,
    ALLOWED_SERVICES,
    ALLOWED_TYPES,
    EVAL_RESULTS_PATH,
    HINDSIGHT_BANK_ID,
)
from core.decide import evaluate_incident
from core.llm import generate_explanation, parse_alert
from core.memory import recall_incidents, reflect_service_lessons, retain_incident
from core.store import get_next_incident_id, list_incidents, load_store, upsert_incident
from core.voice import render_speak_button, transcribe_audio
from data.incidents_data import SYNTHETIC_INCIDENTS
from ui.components import (
    load_theme_css,
    render_applicability_gauge,
    render_compact_why_change_dont_repeat,
    render_condition_diff_ribbon,
    render_decision_skeleton,
    render_evidence_list,
    render_header,
    render_incident_timeline,
    render_login_header,
    render_lore_stepper,
    render_verdict_card_content,
    render_verdict_ribbon,
)

NAV_VIEWS = ["Console", "Compare", "Memory", "Learning", "Evidence", "Ask LORE", "Audit"]

EXAMPLE_CHIPS = [
    "Did scaling replicas ever fail for orders-api?",
    "What fixed payments-api latency?",
    "What do we know about billing-worker?",
]

PRESET_SCENARIOS: dict[str, dict[str, Any]] = {
    "A": {
        "label": "A: Cold start",
        "help": "Cold start (no memory)",
        "raw": (
            "2026-12-18T11:05:14Z CRITICAL [billing-worker] TransactionDeadlockError: "
            "invoice_finalizer deadlock on shard-04\n"
            "  traffic 1.0x | memory 44% | version v1.0 | region eu-central"
        ),
        "service": "billing-worker",
        "type": "deadlock",
        "traffic_x": 1.0,
        "memory_pct": 44,
        "version": "v1.0",
        "region": "eu-central",
        "summary": "billing-worker invoice finalizer deadlock with no prior history",
    },
    "B": {
        "label": "B: Success+Fail",
        "help": "Learned from a success and a failure",
        "raw": (
            "2026-12-18T14:22:09Z ERROR [orders-api] EventLoopBlockedError: "
            "p99 checkout latency 5.4s, GC pause 1700ms\n"
            "  traffic 1.1x | memory 96% | version v2.4 | region ap-south"
        ),
        "service": "orders-api",
        "type": "latency",
        "traffic_x": 1.1,
        "memory_pct": 96,
        "version": "v2.4",
        "region": "ap-south",
        "summary": "orders-api p99 latency spike at 96% memory",
    },
    "C": {
        "label": "C: Fix drifted",
        "help": "Old fix no longer applies",
        "raw": (
            "2026-12-18T16:40:51Z ERROR [payments-api] QueueBacklogException: "
            "settlement webhook latency 3.9s\n"
            "  traffic 2.1x | memory 90% | version v4.0 | region us-east"
        ),
        "service": "payments-api",
        "type": "latency",
        "traffic_x": 2.1,
        "memory_pct": 90,
        "version": "v4.0",
        "region": "us-east",
        "summary": "payments-api latency on v4.0 at 90% memory",
    },
}


def _init_session_state() -> None:
    defaults: dict[str, Any] = {
        "user": None,
        "active_view": "Console",
        "hindsight_call_log": [],
        "analysis_cache": {},
        "reflect_cache": {},
        "store_version": 0,
        "last_recall_ms": None,
        "last_analysis_key": None,
        "memory_enabled": True,
        "raw_alert_text": PRESET_SCENARIOS["B"]["raw"],
        "form_service": PRESET_SCENARIOS["B"]["service"],
        "form_type": PRESET_SCENARIOS["B"]["type"],
        "form_traffic_x": PRESET_SCENARIOS["B"]["traffic_x"],
        "form_memory_pct": PRESET_SCENARIOS["B"]["memory_pct"],
        "form_version": PRESET_SCENARIOS["B"]["version"],
        "form_region": PRESET_SCENARIOS["B"]["region"],
        "form_summary": PRESET_SCENARIOS["B"]["summary"],
        "parse_notice": "",
        "chat_messages": [],
        "pending_remember_note": None,
        "last_audio_hash": "",
        "voice_error": "",
        "last_transcript": "",
        "lore_steps": [
            {"letter": "L", "title": "Log", "state": "pending", "caption": "Outcome store ready"},
            {"letter": "O", "title": "Observe", "state": "pending", "caption": "Awaiting conditions"},
            {"letter": "R", "title": "Recall", "state": "pending", "caption": "Hindsight standby"},
            {"letter": "E", "title": "Evaluate", "state": "pending", "caption": "Fit check standby"},
        ],
    }
    for k, v in defaults.items():
        if k not in st.session_state:
            st.session_state[k] = v


def _apply_preset(key: str) -> None:
    p = PRESET_SCENARIOS[key]
    st.session_state["raw_alert_text"] = p["raw"]
    st.session_state["form_service"] = p["service"]
    st.session_state["form_type"] = p["type"]
    st.session_state["form_traffic_x"] = float(p["traffic_x"])
    st.session_state["form_memory_pct"] = int(p["memory_pct"])
    st.session_state["form_version"] = p["version"]
    st.session_state["form_region"] = p["region"]
    st.session_state["form_summary"] = p["summary"]
    st.session_state["parse_notice"] = f"Loaded preset: {p['help']}."


def _parse_alert_callback() -> None:
    parsed, method = parse_alert(st.session_state["raw_alert_text"])
    st.session_state["form_service"] = parsed["service"]
    st.session_state["form_type"] = parsed["type"]
    st.session_state["form_traffic_x"] = float(parsed["traffic_x"])
    st.session_state["form_memory_pct"] = int(parsed["memory_pct"])
    st.session_state["form_version"] = parsed["version"]
    st.session_state["form_region"] = parsed["region"]
    st.session_state["form_summary"] = parsed["summary"]
    st.session_state["parse_notice"] = (
        "Parsed with Groq LLM." if method == "llm" else "Parsed with regex fallback."
    )


def _current_incident_payload() -> dict[str, Any]:
    return {
        "service": st.session_state["form_service"].strip().lower(),
        "type": st.session_state["form_type"].strip().lower(),
        "summary": st.session_state["form_summary"].strip(),
        "error_log": st.session_state["raw_alert_text"].strip(),
        "conditions": {
            "traffic_x": float(st.session_state["form_traffic_x"]),
            "memory_pct": int(st.session_state["form_memory_pct"]),
            "version": st.session_state["form_version"].strip(),
            "region": st.session_state["form_region"].strip().lower(),
        },
    }


def _cache_key(incident: dict[str, Any], memory_enabled: bool) -> tuple:
    cond = incident["conditions"]
    return (
        incident["service"],
        incident["type"],
        round(float(cond["traffic_x"]), 2),
        int(cond["memory_pct"]),
        cond["version"],
        cond["region"],
        bool(memory_enabled),
        int(st.session_state["store_version"]),
    )


def _run_analysis(
    incident: dict[str, Any],
    memory_enabled: bool,
    stepper_placeholder: Any,
    animate: bool = True,
) -> dict[str, Any]:
    """Run or fetch cached LORE analysis for the current incident."""
    key = _cache_key(incident, memory_enabled)
    cache: dict = st.session_state["analysis_cache"]
    if key in cache:
        cached = cache[key]
        cached_steps = cached.get("steps") or st.session_state["lore_steps"]
        st.session_state["lore_steps"] = cached_steps
        stepper_placeholder.markdown(render_lore_stepper(cached_steps), unsafe_allow_html=True)
        return cached

    store = load_store()
    cond = incident["conditions"]
    steps = [
        {"letter": "L", "title": "Log", "state": "active", "caption": f"Checking {len(store)} logged outcomes"},
        {"letter": "O", "title": "Observe", "state": "pending", "caption": "Waiting..."},
        {"letter": "R", "title": "Recall", "state": "pending", "caption": "Waiting..."},
        {"letter": "E", "title": "Evaluate", "state": "pending", "caption": "Waiting..."},
    ]
    if animate:
        stepper_placeholder.markdown(render_lore_stepper(steps), unsafe_allow_html=True)
        time.sleep(0.35)

    steps[0] = {"letter": "L", "title": "Log", "state": "done", "caption": f"{len(store)} outcomes in store"}
    steps[1] = {
        "letter": "O",
        "title": "Observe",
        "state": "active",
        "caption": f"{cond['traffic_x']}x · {cond['memory_pct']}% · {cond['version']} · {cond['region']}",
    }
    if animate:
        stepper_placeholder.markdown(render_lore_stepper(steps), unsafe_allow_html=True)
        time.sleep(0.35)

    steps[1]["state"] = "done"
    steps[2] = {
        "letter": "R",
        "title": "Recall",
        "state": "active",
        "caption": "Querying Hindsight..." if memory_enabled else "Skipped (memory off)",
    }
    if animate:
        stepper_placeholder.markdown(render_lore_stepper(steps), unsafe_allow_html=True)

    recall_bundle: dict[str, Any] | None = None
    if memory_enabled:
        recall_bundle = recall_incidents(
            incident,
            bank_id=HINDSIGHT_BANK_ID,
            call_log=st.session_state["hindsight_call_log"],
        )
        ms = int(recall_bundle.get("recall_ms", 0))
        st.session_state["last_recall_ms"] = ms
        n_facts = len(recall_bundle.get("recalled_facts") or [])
        r_caption = (
            f"{len(recall_bundle.get('candidates') or [])} local fallback ({ms} ms)"
            if recall_bundle.get("degraded")
            else f"{n_facts} facts from Hindsight in {ms} ms"
        )
    else:
        r_caption = "Memory OFF: recall bypassed"

    if animate:
        time.sleep(0.35)

    steps[2] = {"letter": "R", "title": "Recall", "state": "done", "caption": r_caption}
    steps[3] = {"letter": "E", "title": "Evaluate", "state": "active", "caption": "Scoring condition fit..."}
    if animate:
        stepper_placeholder.markdown(render_lore_stepper(steps), unsafe_allow_html=True)
        time.sleep(0.35)

    decision = evaluate_incident(
        incident,
        recall_bundle=recall_bundle,
        memory_enabled=memory_enabled,
    )
    explanation, used_fallback = generate_explanation(
        incident,
        decision,
        memory_enabled=memory_enabled,
    )

    steps[3] = {
        "letter": "E",
        "title": "Evaluate",
        "state": "done",
        "caption": f"{decision['verdict']} ({decision['score']}/100)",
    }
    stepper_placeholder.markdown(render_lore_stepper(steps), unsafe_allow_html=True)
    st.session_state["lore_steps"] = steps

    result = {
        "incident": incident,
        "decision": decision,
        "explanation": explanation,
        "used_fallback": used_fallback,
        "steps": steps,
    }
    cache[key] = result
    return result


def _render_login_screen() -> None:
    st.markdown("<div style='height:8vh;'></div>", unsafe_allow_html=True)
    _, center, _ = st.columns([1.2, 1.2, 1.2])
    with center:
        render_login_header()

        b1, b2 = st.columns(2, gap="small")
        if b1.button("Enter as On-call engineer", type="primary", use_container_width=True):
            user = authenticate("oncall", "oncall123")
            if user:
                st.session_state["user"] = user
                st.rerun()
        if b2.button("Enter as Reviewer", type="primary", use_container_width=True):
            user = authenticate("reviewer", "reviewer123")
            if user:
                st.session_state["user"] = user
                st.rerun()

        with st.expander("Sign in with credentials", expanded=False):
            with st.form("login_form"):
                username = st.text_input("Username")
                password = st.text_input("Password", type="password")
                submitted = st.form_submit_button("Sign in", use_container_width=True)
                if submitted:
                    user = authenticate(username, password)
                    if user:
                        st.session_state["user"] = user
                        st.rerun()
                    else:
                        st.error("Invalid username or password.")

        st.markdown(
            "<div style='text-align:center;color:#94a3b8;font-size:0.76rem;'>"
            "Demo access, not production security"
            "</div>",
            unsafe_allow_html=True,
        )


def _render_sidebar(user: dict[str, str]) -> bool:
    with st.sidebar:
        role_color = "#22d3ee" if user["role"] == "reviewer" else "#a78bfa"
        st.markdown(
            f"""
<div class="ops-card" style="padding:12px;">
  <div style="font-size:0.7rem;color:#94a3b8;text-transform:uppercase;letter-spacing:0.06em;">Signed in</div>
  <div style="display:flex;align-items:center;justify-content:space-between;margin-top:4px;">
    <strong style="font-size:0.95rem;">{html.escape(user['username'])}</strong>
    <span class="ops-diff-badge" style="color:{role_color};border-color:{role_color};">{html.escape(user['role'])}</span>
  </div>
</div>
""",
            unsafe_allow_html=True,
        )

        memory_on = st.toggle(
            "Hindsight Memory",
            value=st.session_state["memory_enabled"],
            help="Toggle Hindsight precedent recall ON/OFF.",
        )
        st.session_state["memory_enabled"] = memory_on

        dot_cls = "ops-dot-on" if memory_on else "ops-dot-off"
        status_lbl = "Memory: ON" if memory_on else "Memory: OFF"
        st.markdown(
            f'<div class="ops-status-indicator">'
            f'<span class="{dot_cls}"></span><span>{status_lbl}</span></div>',
            unsafe_allow_html=True,
        )

        with st.expander("Hindsight call log", expanded=False):
            logs = st.session_state["hindsight_call_log"]
            if not logs:
                st.caption("No Hindsight API calls yet.")
            else:
                st.markdown('<div class="ops-scroll-box">', unsafe_allow_html=True)
                for entry in reversed(logs[-15:]):
                    st.markdown(
                        f"`{entry['name']}` · {entry['ms']} ms · {entry['result_count']} res · `{entry['status']}`\n"
                        f"<div style='font-size:0.7rem;color:#94a3b8;margin-bottom:5px;'>{html.escape(entry['short_args'])}</div>",
                        unsafe_allow_html=True,
                    )
                st.markdown("</div>", unsafe_allow_html=True)

        st.caption("All incident data is synthetic. Human approval required.")

        st.markdown('<div class="ops-sidebar-spacer"></div>', unsafe_allow_html=True)
        if st.button("Sign out", use_container_width=True):
            st.session_state["user"] = None
            st.rerun()

    return memory_on


def _render_top_nav() -> str:
    if hasattr(st, "segmented_control"):
        selected = st.segmented_control(
            "Navigation",
            options=NAV_VIEWS,
            default=st.session_state["active_view"],
            label_visibility="collapsed",
        )
        if selected and selected in NAV_VIEWS:
            st.session_state["active_view"] = selected
    else:
        selected = st.radio(
            "Navigation",
            options=NAV_VIEWS,
            index=NAV_VIEWS.index(st.session_state["active_view"]),
            horizontal=True,
            label_visibility="collapsed",
        )
        st.session_state["active_view"] = selected
    return st.session_state["active_view"]


def _render_decision_panel(analysis: dict[str, Any] | None) -> None:
    if analysis is None:
        render_decision_skeleton()
        return

    decision = analysis["decision"]
    if decision.get("degraded"):
        st.markdown(
            '<div class="ops-degraded-banner">Degraded mode: memory service unreachable, using local store</div>',
            unsafe_allow_html=True,
        )

    # Top strip: Verdict (~2/3) + Gauge (1/3) at equal height; Brief me button inside Verdict card
    top_left, top_right = st.columns([2, 1], gap="small")
    with top_left:
        with st.container(border=True):
            render_verdict_card_content(decision["verdict"], decision["one_sentence_answer"])
            brief_text = f"{decision['verdict']}. {decision['one_sentence_answer']}"
            render_speak_button(brief_text, label="Brief me", key="console_brief_btn")
    with top_right:
        with st.container(border=True):
            render_applicability_gauge(decision["score"], decision["verdict"])

    # Middle strip: two cards of equal width and height
    bot_left, bot_right = st.columns(2, gap="small")
    with bot_left:
        render_condition_diff_ribbon(decision.get("condition_diff"))
    with bot_right:
        render_compact_why_change_dont_repeat(decision)

    # Bottom strip: two collapsed expanders
    exp1, exp2 = st.columns(2, gap="small")
    with exp1:
        with st.expander("Recommended steps and explanation", expanded=False):
            st.markdown(
                f"<div class='ops-evidence-scroll'><p style='font-size:0.84rem;color:#cbd5e1;'>"
                f"{html.escape(analysis['explanation'])}</p></div>",
                unsafe_allow_html=True,
            )
            if analysis.get("used_fallback"):
                st.caption("Template fallback used (LLM unavailable).")
            for idx, step_text in enumerate(decision.get("checklist") or []):
                st.checkbox(step_text, key=f"chk_{decision['verdict']}_{idx}")
    with exp2:
        with st.expander("Evidence trail", expanded=False):
            render_evidence_list(decision.get("evidence_trail") or [], max_items=8)


def _render_console_view(user: dict[str, str], memory_on: bool, stepper_placeholder: Any) -> None:
    col_left, col_right = st.columns([0.35, 0.65], gap="small")

    with col_left:
        p1, p2, p3 = st.columns(3, gap="small")
        if p1.button(PRESET_SCENARIOS["A"]["label"], help=PRESET_SCENARIOS["A"]["help"], use_container_width=True):
            _apply_preset("A")
            st.rerun()
        if p2.button(PRESET_SCENARIOS["B"]["label"], help=PRESET_SCENARIOS["B"]["help"], use_container_width=True):
            _apply_preset("B")
            st.rerun()
        if p3.button(PRESET_SCENARIOS["C"]["label"], help=PRESET_SCENARIOS["C"]["help"], use_container_width=True):
            _apply_preset("C")
            st.rerun()

        # Compact fields grid (3 columns x 2 rows)
        g1, g2, g3 = st.columns(3, gap="small")
        g1.text_input("Service", key="form_service", help=f"Common: {', '.join(ALLOWED_SERVICES)}")
        g2.text_input("Type", key="form_type", help=f"Common: {', '.join(ALLOWED_TYPES)}")
        g3.text_input("Version", key="form_version")

        g4, g5, g6 = st.columns(3, gap="small")
        g4.number_input("Traffic (x)", min_value=0.1, max_value=50.0, step=0.1, key="form_traffic_x")
        g5.number_input("Memory (%)", min_value=0, max_value=100, step=1, key="form_memory_pct")
        g6.text_input("Region", key="form_region", help=f"Common: {', '.join(ALLOWED_REGIONS)}")

        with st.expander("Paste a raw alert", expanded=False):
            st.text_area(
                "Raw alert or log",
                key="raw_alert_text",
                height=72,
                label_visibility="collapsed",
                placeholder="Paste raw alert, stack trace, or metric snippet...",
            )
            st.text_input("Short summary", key="form_summary")
            st.button("Parse alert", use_container_width=True, on_click=_parse_alert_callback)
            if st.session_state["parse_notice"]:
                st.caption(st.session_state["parse_notice"])

        analyze_clicked = st.button("Analyze incident", type="primary", use_container_width=True)

        current_incident = _current_incident_payload()
        if user.get("role") == "reviewer":
            with st.expander("Approve & record outcome (Reviewer)", expanded=False):
                with st.form("record_outcome_form"):
                    r1, r2 = st.columns(2, gap="small")
                    outcome = r1.selectbox("Outcome", ALLOWED_OUTCOMES, index=0)
                    fix_text = r2.text_input("Fix applied", placeholder="Fix description")
                    note = st.text_input("Verification note", placeholder="Root cause / verification note")
                    if st.form_submit_button("Approve & record", type="primary", use_container_width=True):
                        if not fix_text.strip():
                            st.warning("Enter the fix applied before recording.")
                        else:
                            inc_id = get_next_incident_id()
                            new_record = {
                                "id": inc_id,
                                "service": current_incident["service"],
                                "type": current_incident["type"],
                                "summary": current_incident.get("summary") or f"{current_incident['service']} {current_incident['type']}",
                                "error_log": current_incident.get("error_log", ""),
                                "fix": fix_text.strip(),
                                "root_cause": note.strip() or "Recorded by reviewer",
                                "outcome": outcome,
                                "conditions": dict(current_incident["conditions"]),
                                "synthetic": True,
                            }
                            upsert_incident(new_record)
                            ret = retain_incident(
                                new_record,
                                bank_id=HINDSIGHT_BANK_ID,
                                call_log=st.session_state["hindsight_call_log"],
                            )
                            append_audit_entry(
                                user=user["username"],
                                role=user["role"],
                                incident_id=inc_id,
                                service=new_record["service"],
                                inc_type=new_record["type"],
                                outcome=outcome,
                                fix=new_record["fix"],
                                note=note,
                                hindsight_ok=bool(ret.get("ok")),
                            )
                            st.session_state["store_version"] += 1
                            st.session_state["analysis_cache"] = {}
                            st.toast(f"Recorded {inc_id} ({outcome}).", icon="✓")
                            st.rerun()

    current_incident = _current_incident_payload()
    if analyze_clicked:
        st.session_state["last_analysis_key"] = _cache_key(current_incident, memory_on)
        active_analysis = _run_analysis(current_incident, memory_on, stepper_placeholder, animate=True)
    else:
        key = _cache_key(current_incident, memory_on)
        active_analysis = st.session_state["analysis_cache"].get(key)
        if active_analysis is None and st.session_state["last_analysis_key"] in st.session_state["analysis_cache"]:
            if st.session_state["last_analysis_key"][:6] == key[:6]:
                active_analysis = _run_analysis(current_incident, memory_on, stepper_placeholder, animate=False)

    with col_right:
        _render_decision_panel(active_analysis)


def _render_compare_view(memory_on: bool) -> None:
    current_incident = _current_incident_payload()
    cache = st.session_state["analysis_cache"]
    on_key = _cache_key(current_incident, True)
    off_key = _cache_key(current_incident, False)

    if off_key not in cache:
        off_dec = evaluate_incident(current_incident, recall_bundle=None, memory_enabled=False)
        off_exp, off_fb = generate_explanation(current_incident, off_dec, memory_enabled=False)
        cache[off_key] = {"decision": off_dec, "explanation": off_exp, "used_fallback": off_fb}
    off_res = cache[off_key]

    if on_key not in cache:
        bundle = recall_incidents(
            current_incident,
            bank_id=HINDSIGHT_BANK_ID,
            call_log=st.session_state["hindsight_call_log"],
        )
        st.session_state["last_recall_ms"] = int(bundle.get("recall_ms", 0))
        on_dec = evaluate_incident(current_incident, recall_bundle=bundle, memory_enabled=True)
        on_exp, on_fb = generate_explanation(current_incident, on_dec, memory_enabled=True)
        cache[on_key] = {"decision": on_dec, "explanation": on_exp, "used_fallback": on_fb}
    lore_res = cache[on_key]

    left_cmp, right_cmp = st.columns(2, gap="small")
    with left_cmp:
        st.markdown("<div class='ops-section-title'>Without Memory (Generic)</div>", unsafe_allow_html=True)
        render_verdict_ribbon(off_res["decision"]["verdict"], off_res["decision"]["one_sentence_answer"])
        st.markdown(
            f"<div class='ops-card-eq'>{html.escape(off_res['explanation'])}</div>",
            unsafe_allow_html=True,
        )
    with right_cmp:
        st.markdown("<div class='ops-section-title'>With LORE (Applicability-Aware)</div>", unsafe_allow_html=True)
        render_verdict_ribbon(lore_res["decision"]["verdict"], lore_res["decision"]["one_sentence_answer"])
        st.markdown(
            f"<div class='ops-card-eq'>{html.escape(lore_res['explanation'])}</div>",
            unsafe_allow_html=True,
        )

    lore_v = lore_res["decision"]["verdict"]
    lore_s = lore_res["decision"]["score"]
    st.markdown(
        f"<div class='ops-info-box'><strong>Difference summary:</strong> Without memory, output is generic; "
        f"with LORE, condition checks yield <strong>{html.escape(lore_v)}</strong> (score {lore_s}/100).</div>",
        unsafe_allow_html=True,
    )


def _render_memory_view() -> None:
    incidents = list_incidents() or list(SYNTHETIC_INCIDENTS)
    render_incident_timeline(incidents)

    c1, c2 = st.columns([0.5, 0.5], gap="small")
    with c1:
        with st.container(border=True):
            st.markdown("<div class='ops-section-title'>Service lessons (Hindsight Reflect)</div>", unsafe_allow_html=True)
            r_col1, r_col2 = st.columns([0.65, 0.35], gap="small")
            svc_choice = r_col1.selectbox("Service", ALLOWED_SERVICES, key="reflect_service", label_visibility="collapsed")
            if r_col2.button("Fetch lessons", use_container_width=True):
                r_key = (svc_choice, st.session_state["store_version"])
                if r_key not in st.session_state["reflect_cache"]:
                    st.session_state["reflect_cache"][r_key] = reflect_service_lessons(
                        svc_choice,
                        bank_id=HINDSIGHT_BANK_ID,
                        call_log=st.session_state["hindsight_call_log"],
                    )
            r_key = (svc_choice, st.session_state["store_version"])
            if r_key in st.session_state["reflect_cache"]:
                r_res = st.session_state["reflect_cache"][r_key]
                if r_res.get("ok") and r_res.get("text"):
                    st.markdown(
                        f"<div class='ops-scroll-box'>{html.escape(r_res['text'])}</div>",
                        unsafe_allow_html=True,
                    )
                else:
                    st.warning("Reflect unavailable; inspect timeline above.")
            else:
                st.caption("Select a service and click Fetch lessons to query Hindsight Reflect.")

    with c2:
        with st.container(border=True):
            st.markdown("<div class='ops-section-title'>Last recalled facts</div>", unsafe_allow_html=True)
            last_key = st.session_state.get("last_analysis_key")
            last_res = st.session_state["analysis_cache"].get(last_key) if last_key else None
            facts = (last_res["decision"].get("evidence_trail") if last_res else None) or []
            if not facts:
                st.caption("Analyze an incident on Console with Memory ON to inspect recalled facts.")
            else:
                render_evidence_list(facts, max_items=8)


def _render_learning_view() -> None:
    st.caption(
        "Replaying evaluation on high-memory orders-api latency (96% mem, 1.1x traffic, v2.4) as memory grows."
    )
    probe = {
        "service": "orders-api",
        "type": "latency",
        "conditions": {"traffic_x": 1.1, "memory_pct": 96, "version": "v2.4", "region": "ap-south"},
    }
    stages = [
        ("Interaction 1 (0 incidents)", []),
        ("Interaction 5 (INC-101 success only)", [SYNTHETIC_INCIDENTS[0]]),
        ("Interaction 10 (INC-101 + INC-102 failure)", [SYNTHETIC_INCIDENTS[0], SYNTHETIC_INCIDENTS[1]]),
    ]
    curve_rows: list[dict[str, Any]] = []
    for label, cands in stages:
        dec = evaluate_incident(probe, recall_bundle={"candidates": cands}, memory_enabled=True)
        curve_rows.append(
            {
                "Stage": label,
                "Precedents": len(dec["precedents_used"]),
                "Warnings": len(dec["dont_repeat"]),
                "Score": dec["score"],
                "Verdict": dec["verdict"],
            }
        )
    c1, c2 = st.columns([1.15, 0.85], gap="small")
    with c1:
        with st.container(border=True):
            st.markdown("<div class='ops-section-title'>Learning progression</div>", unsafe_allow_html=True)
            st.dataframe(curve_rows, use_container_width=True, height=230)
    with c2:
        with st.container(border=True):
            st.markdown("<div class='ops-section-title'>Precedents vs failure warnings</div>", unsafe_allow_html=True)
            st.bar_chart(
                {
                    "Precedents": [r["Precedents"] for r in curve_rows],
                    "Warnings": [r["Warnings"] for r in curve_rows],
                },
                height=230,
            )


def _render_evidence_view() -> None:
    st.caption("Evaluation on 6 held-out synthetic incidents (Memory OFF vs Naive Top-Recall vs LORE).")
    if not EVAL_RESULTS_PATH.exists():
        st.info("No `data/eval_results.json` found yet. Run `python eval.py` to generate results.")
        return
    try:
        ev = json.loads(EVAL_RESULTS_PATH.read_text(encoding="utf-8"))
        s = ev.get("summary", {})
        total = s.get("total", 6)
        m1, m2, m3 = st.columns(3, gap="small")
        m1.metric("Memory OFF", f"{s.get('memory_off_correct', 0)}/{total}")
        m2.metric("Naive Top-Recall", f"{s.get('naive_recall_correct', 0)}/{total}")
        m3.metric("Condition-Aware LORE", f"{s.get('lore_correct', 0)}/{total}")
        st.dataframe(ev.get("cases", []), use_container_width=True, height=300)
    except (OSError, json.JSONDecodeError):
        st.error("Failed to read `data/eval_results.json`.")


def _process_ask_lore_prompt(prompt_text: str, user: dict[str, str], memory_on: bool, via_voice: bool = False) -> None:
    clean = (prompt_text or "").strip()
    if not clean:
        return

    st.session_state["chat_messages"].append(
        {"role": "user", "content": clean, "via_voice": via_voice}
    )

    if is_remember_command(clean):
        note_body = extract_remember_note(clean)
        if user.get("role") != "reviewer":
            st.session_state["chat_messages"].append(
                {
                    "role": "assistant",
                    "content": "Only a reviewer can record notes.",
                    "facts": [],
                    "facts_count": 0,
                    "recall_ms": 0,
                    "show_badge": False,
                }
            )
        elif not note_body:
            st.session_state["chat_messages"].append(
                {
                    "role": "assistant",
                    "content": "Provide a note after 'remember:', e.g. 'remember: promo cache leak triggers GC pauses'.",
                    "facts": [],
                    "facts_count": 0,
                    "recall_ms": 0,
                    "show_badge": False,
                }
            )
        else:
            st.session_state["pending_remember_note"] = note_body
            st.session_state["chat_messages"].append(
                {
                    "role": "assistant",
                    "content": "Confirm below to retain this unverified chat note into Hindsight memory.",
                    "facts": [],
                    "facts_count": 0,
                    "recall_ms": 0,
                    "show_badge": False,
                }
            )
        return

    res = answer_question(
        clean,
        bank_id=HINDSIGHT_BANK_ID,
        call_log=st.session_state["hindsight_call_log"],
        memory_enabled=memory_on,
    )
    if memory_on:
        st.session_state["last_recall_ms"] = int(res.get("recall_ms", 0))

    st.session_state["chat_messages"].append(
        {
            "role": "assistant",
            "content": res["answer"],
            "facts": res.get("facts") or [],
            "facts_count": res.get("facts_count", 0),
            "recall_ms": res.get("recall_ms", 0),
            "show_badge": True,
            "degraded": res.get("degraded", False),
        }
    )


def _render_ask_lore_view(user: dict[str, str], memory_on: bool) -> None:
    # 3 example chips
    c1, c2, c3 = st.columns(3, gap="small")
    for col, chip_text in zip((c1, c2, c3), EXAMPLE_CHIPS):
        if col.button(chip_text, use_container_width=True):
            _process_ask_lore_prompt(chip_text, user, memory_on, via_voice=False)
            st.rerun()

    # Pending remember: confirmation banner (reviewer only)
    pending_note = st.session_state.get("pending_remember_note")
    if pending_note and user.get("role") == "reviewer":
        st.markdown(
            f"<div class='ops-info-box'><strong>Pending Hindsight retain</strong> "
            f"(tags: <code>source:chat</code>, <code>outcome:unverified</code>):<br>"
            f"\"{html.escape(pending_note)}\"</div>",
            unsafe_allow_html=True,
        )
        b_conf, b_canc, _ = st.columns([0.22, 0.18, 0.6], gap="small")
        if b_conf.button("Confirm", type="primary", use_container_width=True):
            ret = retain_chat_note(
                pending_note,
                user=user,
                bank_id=HINDSIGHT_BANK_ID,
                call_log=st.session_state["hindsight_call_log"],
            )
            st.session_state["pending_remember_note"] = None
            status_msg = (
                f"Retained note to Hindsight ({', '.join(ret['tags'])}): \"{pending_note}\""
                if ret.get("ok")
                else f"Saved note to audit log (Hindsight unreachable): \"{pending_note}\""
            )
            st.session_state["chat_messages"].append(
                {
                    "role": "assistant",
                    "content": status_msg,
                    "facts": [],
                    "facts_count": 0,
                    "recall_ms": 0,
                    "show_badge": False,
                }
            )
            st.rerun()
        if b_canc.button("Cancel", use_container_width=True):
            st.session_state["pending_remember_note"] = None
            st.rerun()

    # Scrollable chat feed so view fits one 1080p screen
    with st.container(height=340):
        if not st.session_state["chat_messages"]:
            st.caption("Ask about past incidents, click an example chip above, or use the mic / text box below.")
        for idx, msg in enumerate(st.session_state["chat_messages"]):
            with st.chat_message(msg["role"]):
                if msg.get("via_voice"):
                    st.caption("Voice transcript")
                st.write(msg["content"])
                if msg["role"] == "assistant" and msg.get("show_badge"):
                    fc = msg.get("facts_count", 0)
                    ms = msg.get("recall_ms", 0)
                    b_col, s_col = st.columns([0.55, 0.45], gap="small")
                    b_col.markdown(
                        f"<span class='ops-chat-badge'>Hindsight recall: {fc} facts, {ms} ms</span>",
                        unsafe_allow_html=True,
                    )
                    with s_col:
                        render_speak_button(msg["content"], label="Speak", key=f"chat_speak_{idx}")
                    with st.expander("Recalled facts", expanded=False):
                        render_evidence_list(msg.get("facts") or [], max_items=8)

    if st.session_state.get("voice_error"):
        st.warning(st.session_state["voice_error"])
    elif st.session_state.get("last_transcript"):
        st.caption(f"Last voice transcript: \"{st.session_state['last_transcript']}\"")

    in_col, mic_col = st.columns([0.72, 0.28], gap="small")
    with in_col:
        typed = st.chat_input("Ask LORE or type 'remember: <note>'...")
        if typed:
            st.session_state["voice_error"] = ""
            _process_ask_lore_prompt(typed, user, memory_on, via_voice=False)
            st.rerun()
    with mic_col:
        if hasattr(st, "audio_input"):
            audio_val = st.audio_input("Voice question", label_visibility="collapsed")
            if audio_val is not None:
                audio_bytes = audio_val.getvalue()
                audio_hash = hashlib.sha256(audio_bytes).hexdigest()
                if audio_hash != st.session_state["last_audio_hash"]:
                    st.session_state["last_audio_hash"] = audio_hash
                    stt = transcribe_audio(audio_bytes, filename=getattr(audio_val, "name", "voice.wav"))
                    if stt["ok"]:
                        st.session_state["voice_error"] = ""
                        st.session_state["last_transcript"] = stt["text"]
                        _process_ask_lore_prompt(stt["text"], user, memory_on, via_voice=True)
                        st.rerun()
                    else:
                        st.session_state["voice_error"] = stt["error"]
                        st.rerun()
        else:
            st.caption("Microphone input requires Streamlit >= 1.39; text chat ready.")


def _render_audit_view() -> None:
    entries = load_audit_log()
    if not entries:
        st.info("No outcomes or confirmed notes recorded yet.")
    else:
        with st.container(border=True):
            st.markdown("<div class='ops-section-title'>Approval & outcome audit trail</div>", unsafe_allow_html=True)
            st.dataframe(entries, use_container_width=True, height=380)


def _render_header_into(placeholder: Any, incidents: list[dict[str, Any]], memory_on: bool) -> None:
    failed_known = sum(1 for i in incidents if str(i.get("outcome", "")).lower() == "failed")
    recalls_session = sum(
        1 for entry in st.session_state["hindsight_call_log"] if entry.get("name") == "recall"
    )
    with placeholder.container():
        render_header(
            incidents_retained=len(incidents),
            failed_known=failed_known,
            recalls_session=recalls_session,
            last_recall_ms=st.session_state["last_recall_ms"],
            memory_on=memory_on,
        )


def main() -> None:
    st.set_page_config(
        page_title="OpsLore · Incident Console",
        layout="wide",
        initial_sidebar_state="expanded",
    )
    st.markdown(load_theme_css(), unsafe_allow_html=True)
    _init_session_state()

    if st.session_state["user"] is None:
        _render_login_screen()
        return

    user = st.session_state["user"]
    memory_on = _render_sidebar(user)
    incidents = list_incidents()

    header_placeholder = st.empty()
    _render_header_into(header_placeholder, incidents, memory_on)

    view = _render_top_nav()
    if view == "Console":
        stepper_placeholder = st.empty()
        stepper_placeholder.markdown(render_lore_stepper(st.session_state["lore_steps"]), unsafe_allow_html=True)
        _render_console_view(user, memory_on, stepper_placeholder)
    elif view == "Compare":
        _render_compare_view(memory_on)
    elif view == "Memory":
        _render_memory_view()
    elif view == "Learning":
        _render_learning_view()
    elif view == "Evidence":
        _render_evidence_view()
    elif view == "Ask LORE":
        _render_ask_lore_view(user, memory_on)
    elif view == "Audit":
        _render_audit_view()

    # Refresh header proof strip so live recall count and real recall ms update on the same run
    _render_header_into(header_placeholder, list_incidents(), memory_on)


if __name__ == "__main__":
    main()
