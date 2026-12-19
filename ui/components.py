"""Reusable HTML/CSS war-room UI components for OpsLore."""

from __future__ import annotations

import html
import math
from typing import Any

import streamlit as st

from core.config import (
    APPLICABILITY_WEIGHTS,
    TAGLINE,
    UI_DIR,
    VERDICT_DONT_REPEAT,
    VERDICT_NO_PRECEDENT,
    VERDICT_RECHECK,
    VERDICT_SAFE,
)


def load_theme_css() -> str:
    """Load `ui/theme.css` as a `<style>` tag."""
    css_path = UI_DIR / "theme.css"
    css = css_path.read_text(encoding="utf-8") if css_path.exists() else ""
    return f"<style>{css}</style>"


def get_animated_logo_svg() -> str:
    """Return the OpsLore SVG mark with the rotating L-O-R-E node ring."""
    return """
<svg viewBox="0 0 64 64" xmlns="http://www.w3.org/2000/svg" width="36" height="36" aria-label="OpsLore logo">
  <defs>
    <linearGradient id="g" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0" stop-color="#22d3ee"/><stop offset="1" stop-color="#a78bfa"/>
    </linearGradient>
  </defs>
  <g class="ops-logo-ring">
    <circle cx="32" cy="32" r="22" fill="none" stroke="url(#g)" stroke-width="3"
            stroke-dasharray="28 6.55" stroke-linecap="round" transform="rotate(-80 32 32)"/>
    <circle cx="32" cy="10" r="4" fill="#22d3ee"/>
    <circle cx="54" cy="32" r="4" fill="#67e8f9"/>
    <circle cx="32" cy="54" r="4" fill="#c4b5fd"/>
    <circle cx="10" cy="32" r="4" fill="#a78bfa"/>
  </g>
  <path d="M23 32.5 l6.5 6.5 L42 25" fill="none" stroke="url(#g)" stroke-width="4"
        stroke-linecap="round" stroke-linejoin="round"/>
</svg>
""".strip()


def render_header(
    incidents_retained: int = 0,
    failed_known: int = 0,
    recalls_session: int = 0,
    last_recall_ms: int | None = None,
    memory_on: bool = True,
) -> None:
    """Render compact 56px header with logo, wordmark, tagline, and Memory proof strip."""
    logo_svg = get_animated_logo_svg()
    tagline_esc = html.escape(TAGLINE)
    mem_cls = "ops-proof-mem-on" if memory_on else "ops-proof-mem-off"
    dot_cls = "ops-dot-on" if memory_on else "ops-dot-off"
    mem_lbl = "ON" if memory_on else "OFF"
    recall_disp = f"{int(last_recall_ms)} ms" if last_recall_ms is not None else "—"

    st.markdown(
        f"""
<div class="ops-header">
  <div class="ops-brand">
    <div class="ops-logo-wrap">{logo_svg}</div>
    <div style="min-width:0;">
      <div class="ops-wordmark">OpsLore</div>
      <div class="ops-tagline">{tagline_esc}</div>
    </div>
  </div>
  <div class="ops-proof-strip" aria-label="Memory proof strip">
    <span class="ops-proof-chip">Retained <strong>{int(incidents_retained)}</strong></span>
    <span class="ops-proof-chip">Failed known <strong>{int(failed_known)}</strong></span>
    <span class="ops-proof-chip">Session recalls <strong>{int(recalls_session)}</strong></span>
    <span class="ops-proof-chip">Last recall <strong>{html.escape(recall_disp)}</strong></span>
    <span class="ops-proof-chip {mem_cls}">
      <span class="{dot_cls}" style="width:7px;height:7px;"></span>
      Memory <strong>{mem_lbl}</strong>
    </span>
  </div>
</div>
""",
        unsafe_allow_html=True,
    )


def render_login_header() -> None:
    """Render centered logo header for the single-screen sign-in view."""
    logo_svg = get_animated_logo_svg()
    tagline_esc = html.escape(TAGLINE)
    st.markdown(
        f"""
<div class="ops-card" style="text-align:center;">
  <div style="display:inline-block; margin-bottom:6px;">{logo_svg}</div>
  <div class="ops-wordmark" style="font-size:1.55rem;">OpsLore</div>
  <div class="ops-tagline" style="margin-top:4px; white-space:normal;">{tagline_esc}</div>
</div>
""",
        unsafe_allow_html=True,
    )


def render_lore_stepper(steps: list[dict[str, str]]) -> str:
    """Build HTML for the 4-chip LORE loop stepper (Log, Observe, Recall, Evaluate)."""
    chips: list[str] = []
    for step in steps:
        state = step.get("state", "pending")
        cls = "ops-step-chip"
        if state == "active":
            cls += " is-active"
            badge = '<span style="color:#22d3ee;">●</span>'
        elif state == "done":
            cls += " is-done"
            badge = '<span style="color:#34d399;">✓</span>'
        else:
            badge = '<span style="color:#64748b;">○</span>'

        letter = html.escape(step["letter"])
        title = html.escape(step["title"])
        caption = html.escape(step.get("caption", "Ready"))
        chips.append(
            f"""
<div class="{cls}">
  <div class="ops-step-top">
    <div><span class="ops-step-letter">{letter}</span>{title}</div>
    <div>{badge}</div>
  </div>
  <div class="ops-step-caption">{caption}</div>
</div>
"""
        )
    return f'<div class="ops-stepper">{"".join(chips)}</div>'


def _verdict_style(verdict: str) -> tuple[str, str, str]:
    if verdict == VERDICT_SAFE:
        return "ops-verdict-safe", "#34d399", "✓"
    if verdict == VERDICT_RECHECK:
        return "ops-verdict-recheck", "#fbbf24", "!"
    if verdict == VERDICT_DONT_REPEAT:
        return "ops-verdict-danger", "#f87171", "✕"
    if verdict == VERDICT_NO_PRECEDENT:
        return "ops-verdict-abstain", "#22d3ee", "?"
    return "ops-verdict-generic", "#94a3b8", "○"


def _gauge_label(verdict: str) -> str:
    if verdict == VERDICT_DONT_REPEAT:
        return "Match to failed fix"
    if verdict in (VERDICT_RECHECK, VERDICT_SAFE):
        return "Fit of old fix"
    return "Applicability"


def render_decision_skeleton() -> None:
    """Render skeleton shimmer placeholder before any analysis is triggered."""
    st.markdown(
        """
<div class="ops-skeleton-panel">
  <div class="ops-section-title" style="color:#67e8f9;margin-bottom:10px;">
    Pick a scenario and press Analyze
  </div>
  <div class="ops-skeleton" style="width:55%;min-height:20px;"></div>
  <div class="ops-skeleton" style="width:92%;"></div>
  <div class="ops-skeleton" style="width:78%;margin-bottom:16px;"></div>
  <div style="display:grid;grid-template-columns:1fr 1fr;gap:12px;">
    <div>
      <div class="ops-skeleton" style="width:100%;min-height:80px;border-radius:10px;"></div>
      <div class="ops-skeleton" style="width:88%;"></div>
      <div class="ops-skeleton" style="width:70%;"></div>
    </div>
    <div>
      <div class="ops-skeleton" style="width:100%;min-height:80px;border-radius:10px;"></div>
      <div class="ops-skeleton" style="width:94%;"></div>
      <div class="ops-skeleton" style="width:65%;"></div>
    </div>
  </div>
</div>
""",
        unsafe_allow_html=True,
    )


def render_verdict_ribbon(verdict: str, one_sentence: str) -> None:
    """Render the standalone verdict ribbon (used in Compare view)."""
    cls, color, icon = _verdict_style(verdict)
    v_esc = html.escape(verdict)
    s_esc = html.escape(one_sentence)
    st.markdown(
        f"""
<div class="ops-verdict-ribbon {cls}">
  <div class="ops-verdict-label" style="color:{color};">{icon} {v_esc}</div>
  <div class="ops-verdict-sub">{s_esc}</div>
</div>
""",
        unsafe_allow_html=True,
    )


def render_verdict_card_content(verdict: str, one_sentence: str) -> None:
    """Render verdict header + marker inside the bordered Console verdict card."""
    cls, color, icon = _verdict_style(verdict)
    v_esc = html.escape(verdict)
    s_esc = html.escape(one_sentence)
    st.markdown(
        f"""
<div class="ops-verdict-marker {cls}" style="display:none;"></div>
<div>
  <div class="ops-verdict-label" style="color:{color};">{icon} {v_esc}</div>
  <div class="ops-verdict-sub">{s_esc}</div>
</div>
""",
        unsafe_allow_html=True,
    )


def render_applicability_gauge(score: int, verdict: str) -> None:
    """Render a compact animated SVG semicircle gauge with verdict-aware label and unclipped tooltip."""
    clamped = max(0, min(100, int(score)))
    arc_len = math.pi * 80.0
    offset = arc_len * (1.0 - clamped / 100.0)
    _, color, _ = _verdict_style(verdict)
    gauge_title = _gauge_label(verdict)

    w = APPLICABILITY_WEIGHTS
    tooltip_body = (
        f"Transparent heuristic (not statistically calibrated): "
        f"Memory {w['memory']} pts (±15 pts), Traffic {w['traffic']} pts (±50%), "
        f"Version {w['version']} pts (same minor), Region {w['region']} pts, "
        f"Service+Type {w['service_type']} pts. Match = 100%, Near = 50%, Differs = 0%."
    )

    st.markdown(
        f"""
<div class="ops-gauge-marker" style="display:none;"></div>
<div class="ops-gauge-inner">
  <div class="ops-section-title" style="margin-bottom:2px;color:{color};">{html.escape(gauge_title)}</div>
  <svg viewBox="0 0 200 110" width="150" height="82" aria-label="{html.escape(gauge_title)} gauge">
    <path d="M 20 96 A 80 80 0 0 1 180 96" fill="none" stroke="rgba(255,255,255,0.08)"
          stroke-width="14" stroke-linecap="round"/>
    <path class="ops-gauge-arc" d="M 20 96 A 80 80 0 0 1 180 96" fill="none"
          stroke="{color}" stroke-width="14" stroke-linecap="round"
          stroke-dasharray="{arc_len:.1f}" stroke-dashoffset="{offset:.1f}"/>
    <text x="100" y="82" text-anchor="middle" fill="#f8fafc" font-size="28"
          font-weight="700" font-family="JetBrains Mono, monospace">{clamped}</text>
    <text x="100" y="102" text-anchor="middle" fill="#94a3b8" font-size="11"
          font-family="Inter, sans-serif">out of 100</text>
  </svg>
  <details class="ops-score-details">
    <summary class="ops-tooltip" title="{html.escape(tooltip_body)}">How this score works</summary>
    <div class="ops-score-note">{html.escape(tooltip_body)}</div>
  </details>
</div>
""",
        unsafe_allow_html=True,
    )


def render_condition_diff_ribbon(condition_diff: dict[str, Any] | None) -> None:
    """Render equal-height Condition Diff card comparing today's value vs precedent's value."""
    if not condition_diff or not condition_diff.get("items"):
        st.markdown(
            '<div class="ops-card-eq"><div class="ops-section-title">Condition diff</div>'
            '<div style="color:#94a3b8;font-size:0.82rem;">No matching precedent conditions to compare.</div></div>',
            unsafe_allow_html=True,
        )
        return

    rows: list[str] = []
    for item in condition_diff["items"]:
        status = item["status"]
        badge_cls = f"ops-status-{status}"
        raw_label = "Service/Type" if item.get("key") == "service_type" else item["label"]
        label = html.escape(raw_label)
        today_v = html.escape(str(item["today"]))
        past_v = html.escape(str(item["past"]))
        rows.append(
            f"""
<div class="ops-diff-row">
  <div class="ops-diff-label"><strong>{label}</strong></div>
  <div class="ops-diff-vals" title="{today_v} -> {past_v}">{today_v} <span style="color:#64748b;">→</span> {past_v}</div>
  <span class="ops-diff-badge {badge_cls}">{html.escape(status)}</span>
</div>
"""
        )

    st.markdown(
        f"""
<div class="ops-card-eq">
  <div class="ops-section-title">Condition diff (Today → Precedent)</div>
  <div class="ops-diff-list">{"".join(rows)}</div>
</div>
""",
        unsafe_allow_html=True,
    )


def _outcome_icon(outcome: str) -> tuple[str, str]:
    o = (outcome or "").lower()
    if o == "success":
        return "✓", "#34d399"
    if o == "failed":
        return "✕", "#f87171"
    if o == "partial":
        return "◐", "#fbbf24"
    return "?", "#94a3b8"


def render_why_bullets(why_bullets: list[dict[str, str]]) -> None:
    """Render Why bullets with monospace precedent ID pills and outcome icons."""
    if not why_bullets:
        return
    items_html: list[str] = []
    for b in why_bullets:
        icon, color = _outcome_icon(b.get("outcome", ""))
        inc_id = html.escape(str(b.get("incident_id", "")))
        text = html.escape(str(b.get("text", "")))
        items_html.append(
            f"""
<div style="display:flex;align-items:flex-start;gap:6px;margin-bottom:5px;font-size:0.78rem;line-height:1.35;">
  <span style="color:{color};font-weight:700;min-width:13px;">{icon}</span>
  <div><span class="ops-pill-id">{inc_id}</span>{text}</div>
</div>
"""
        )
    st.markdown(
        f'<div class="ops-card"><div class="ops-section-title">Why</div>{"".join(items_html)}</div>',
        unsafe_allow_html=True,
    )


def render_what_would_change(text: str) -> None:
    """Render the one-sentence counterfactual flip explanation."""
    st.markdown(
        f"""
<div class="ops-info-box">
  <strong>What would change:</strong> {html.escape(text)}
</div>
""",
        unsafe_allow_html=True,
    )


def render_dont_repeat(dont_repeat: list[dict[str, Any]]) -> None:
    """Render the red Don't Repeat warning panel for failed precedents."""
    if not dont_repeat:
        return
    entries: list[str] = []
    for item in dont_repeat:
        cond = item.get("conditions") or {}
        cond_str = (
            f"{cond.get('traffic_x', '?')}x · {cond.get('memory_pct', '?')}% mem · "
            f"{cond.get('version', '?')} · {cond.get('region', '?')}"
        )
        entries.append(
            f"""
<div style="margin-top:5px;padding-top:5px;border-top:1px solid rgba(248,113,113,0.22);font-size:0.77rem;">
  <span class="ops-pill-id">{html.escape(item['id'])}</span>
  <strong style="color:#fecaca;">{html.escape(item.get('fix', ''))}</strong>
  <div style="color:#fca5a5;font-size:0.73rem;margin-top:2px;">
    {html.escape(cond_str)} · match {item.get('score', 0)}/100
  </div>
</div>
"""
        )
    st.markdown(
        f"""
<div class="ops-dont-repeat">
  <div style="color:#f87171;font-weight:700;font-size:0.8rem;">✕ Don't repeat — Failed fixes</div>
  {"".join(entries)}
</div>
""",
        unsafe_allow_html=True,
    )


def render_compact_why_change_dont_repeat(decision: dict[str, Any]) -> None:
    """Render Why, What would change, and Don't repeat in an equal-height scrollable card."""
    why_bullets = decision.get("why_bullets") or []
    what_change = decision.get("what_would_change", "")
    dont_repeat = decision.get("dont_repeat") or []

    why_html = ""
    for b in why_bullets[:3]:
        icon, color = _outcome_icon(b.get("outcome", ""))
        inc_id = html.escape(str(b.get("incident_id", "")))
        text = html.escape(str(b.get("text", "")))
        why_html += (
            f'<div style="display:flex;align-items:flex-start;gap:6px;margin-bottom:5px;font-size:0.77rem;line-height:1.35;">'
            f'<span style="color:{color};font-weight:700;min-width:12px;">{icon}</span>'
            f'<div><span class="ops-pill-id">{inc_id}</span>{text}</div></div>'
        )

    dr_html = ""
    if dont_repeat:
        dr_entries = ""
        for item in dont_repeat[:2]:
            cond = item.get("conditions") or {}
            cond_str = f"{cond.get('traffic_x', '?')}x · {cond.get('memory_pct', '?')}% · {cond.get('version', '?')}"
            dr_entries += (
                f'<div style="margin-top:4px;font-size:0.75rem;">'
                f'<span class="ops-pill-id">{html.escape(item["id"])}</span>'
                f'<strong style="color:#fecaca;">{html.escape(item.get("fix", ""))}</strong> '
                f'<span style="color:#fca5a5;">({html.escape(cond_str)})</span></div>'
            )
        dr_html = (
            '<div class="ops-dont-repeat">'
            '<div style="color:#f87171;font-weight:700;font-size:0.78rem;">✕ Don\'t repeat</div>'
            f'{dr_entries}</div>'
        )

    st.markdown(
        f"""
<div class="ops-card-eq">
  <div class="ops-section-title">Why / what would change / don't repeat</div>
  {why_html}
  <div class="ops-info-box"><strong>What would change:</strong> {html.escape(what_change)}</div>
  {dr_html}
</div>
""",
        unsafe_allow_html=True,
    )


def render_evidence_list(facts: list[dict[str, Any]], max_items: int = 8) -> None:
    """Render at most `max_items` recalled facts inside a max-height 320px scrollable box."""
    total = len(facts)
    if total == 0:
        st.info("No recalled facts in this run.")
        return

    shown = facts[:max_items]
    st.caption(f"Showing {len(shown)} of {total} recalled facts")

    items_html: list[str] = []
    for item in shown:
        ftype = html.escape(str(item.get("type", "fact")))
        source = html.escape(str(item.get("source", "recall")))
        tags_str = html.escape(", ".join(item.get("tags") or []) or "none")
        text = html.escape(str(item.get("text", "")))
        items_html.append(
            f"""
<div class="ops-evidence-item">
  <div>
    <span class="ops-pill-id">{ftype}</span>
    <span class="ops-mono" style="font-size:0.72rem;color:#94a3b8;">{source} · tags: {tags_str}</span>
  </div>
  <div style="margin-top:4px;color:#e2e8f0;">{text}</div>
</div>
"""
        )
    st.markdown(
        f'<div class="ops-evidence-scroll">{"".join(items_html)}</div>',
        unsafe_allow_html=True,
    )


def render_incident_timeline(incidents: list[dict[str, Any]]) -> None:
    """Render outcome-colored incident timeline nodes without absolute positioning."""
    if not incidents:
        st.info("No incidents stored yet. Run `python seed.py` once to populate the bank and sidecar.")
        return

    nodes: list[str] = []
    for inc in incidents:
        outcome = str(inc.get("outcome", "unverified")).lower()
        dot_cls = f"ops-tl-{outcome if outcome in ('success', 'failed', 'partial') else 'unverified'}"
        cond = inc.get("conditions") or {}
        tooltip_txt = (
            f"{inc['id']} | {inc.get('service', '')} / {inc.get('type', '')} | "
            f"Outcome: {outcome} | Fix: {inc.get('fix', '')} | "
            f"{cond.get('traffic_x')}x, {cond.get('memory_pct')}% mem, "
            f"{cond.get('version')}, {cond.get('region')}"
        )
        nodes.append(
            f"""
<div class="ops-tl-node" title="{html.escape(tooltip_txt)}">
  <div class="ops-tl-head">
    <span class="ops-tl-dot {dot_cls}"></span>
    <span class="ops-mono" style="font-size:0.76rem;font-weight:600;">{html.escape(inc['id'])}</span>
    <span style="font-size:0.7rem;color:#94a3b8;">({html.escape(outcome)})</span>
  </div>
  <div style="font-size:0.74rem;color:#cbd5e1;">{html.escape(inc.get('service', ''))} · {html.escape(inc.get('type', ''))}</div>
  <div style="font-size:0.7rem;color:#94a3b8;" class="ops-mono">
    {cond.get('traffic_x')}x · {cond.get('memory_pct')}% · {html.escape(str(cond.get('version')))}
  </div>
</div>
"""
        )

    st.markdown(
        f"""
<div class="ops-card">
  <div class="ops-section-title">Incident Outcome Timeline (hover any card for full fix details)</div>
  <div class="ops-timeline">{"".join(nodes)}</div>
</div>
""",
        unsafe_allow_html=True,
    )
