"""Groq LLM helper for alert parsing and short grounded explanations.

Uses plain chat completions ONLY (no tool/function calling), primary model
`openai/gpt-oss-120b` with fallback `qwen/qwen3-32b`, 3 retries, and deterministic
regex/template fallbacks when output is empty, malformed, or offline.
"""

from __future__ import annotations

import json
import re
from typing import Any

from core.config import (
    ALLOWED_REGIONS,
    ALLOWED_SERVICES,
    ALLOWED_TYPES,
    GROQ_FALLBACK_MODEL,
    GROQ_PRIMARY_MODEL,
    get_groq_api_key,
)

_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL | re.IGNORECASE)


def _strip_model_artifacts(text: str) -> str:
    cleaned = _THINK_RE.sub("", text or "").strip()
    fence = _FENCE_RE.search(cleaned)
    if fence:
        cleaned = fence.group(1).strip()
    return cleaned


def _create_groq_client() -> Any | None:
    api_key = get_groq_api_key()
    if not api_key:
        return None
    from groq import Groq

    return Groq(api_key=api_key)


def _chat_completion_with_retries(
    messages: list[dict[str, str]],
    client: Any | None = None,
    max_tokens: int = 350,
    temperature: float = 0.1,
) -> str | None:
    """Call Groq plain chat completions up to 3 attempts with fallback model."""
    if client is None:
        try:
            client = _create_groq_client()
        except Exception:
            client = None
    if client is None:
        return None

    models_to_try = [
        GROQ_PRIMARY_MODEL,
        GROQ_PRIMARY_MODEL,
        GROQ_FALLBACK_MODEL,
    ]
    for model_name in models_to_try:
        try:
            resp = client.chat.completions.create(
                model=model_name,
                messages=messages,
                temperature=temperature,
                max_tokens=max_tokens,
            )
            choices = getattr(resp, "choices", None) or []
            if not choices:
                continue
            msg = getattr(choices[0], "message", None)
            content = getattr(msg, "content", None) or ""
            cleaned = _strip_model_artifacts(content)
            if cleaned:
                return cleaned
        except Exception:
            continue
    return None


def parse_alert_regex(raw_text: str) -> dict[str, Any]:
    """Deterministic regex fallback parser for raw pasted alerts or logs."""
    text = raw_text or ""
    low = text.lower()

    service = ALLOWED_SERVICES[1]  # default orders-api
    for svc in ALLOWED_SERVICES:
        if svc in low:
            service = svc
            break
    else:
        if "payment" in low or "stripe" in low or "ledger" in low:
            service = "payments-api"
        elif "auth" in low or "jwks" in low or "token" in low or "login" in low:
            service = "auth-service"
        elif "search" in low or "index" in low or "lucene" in low:
            service = "search-indexer"
        elif "order" in low or "checkout" in low or "cart" in low:
            service = "orders-api"

    inc_type = "latency"
    if "db-pool" in low or "pool" in low or "max_connections" in low or "pgbouncer" in low:
        inc_type = "db-pool"
    elif "oom" in low or "outofmemory" in low or "memoryerror" in low or "exit code 137" in low:
        inc_type = "oom"
    elif "latency" in low or "timeout" in low or "p99" in low or "slow" in low:
        inc_type = "latency"

    traffic_match = re.search(r"(?:traffic|rps|load)\s*[:=]?\s*(\d+(?:\.\d+)?)\s*x?", low)
    if not traffic_match:
        traffic_match = re.search(r"(\d+(?:\.\d+)?)\s*x\b", low)
    traffic_x = float(traffic_match.group(1)) if traffic_match else 1.0

    mem_match = re.search(r"(?:mem(?:ory)?|heap|rss)\s*[:=]?\s*(\d{1,3}(?:\.\d+)?)\s*%", low)
    if not mem_match:
        mem_match = re.search(r"(\d{1,3})\s*%", low)
    memory_pct = int(round(float(mem_match.group(1)))) if mem_match else 65
    memory_pct = max(0, min(100, memory_pct))

    ver_match = re.search(r"\b(v\d+\.\d+(?:\.\d+)?)\b", low)
    version = ver_match.group(1) if ver_match else "v2.4"

    region = "ap-south"
    for reg in ALLOWED_REGIONS:
        if reg in low:
            region = reg
            break

    lines = [ln.strip() for ln in text.strip().splitlines() if ln.strip()]
    summary = lines[0][:180] if lines else f"{service} {inc_type} alert"

    return {
        "service": service,
        "type": inc_type,
        "traffic_x": traffic_x,
        "memory_pct": memory_pct,
        "version": version,
        "region": region,
        "summary": summary,
        "error_log": "\n".join(lines[:3]),
    }


def _validate_parsed_fields(data: Any, raw_text: str) -> dict[str, Any] | None:
    if not isinstance(data, dict):
        return None
    fallback = parse_alert_regex(raw_text)

    service = str(data.get("service") or fallback["service"]).strip().lower()
    if not service:
        service = fallback["service"]

    inc_type = str(data.get("type") or fallback["type"]).strip().lower()
    if not inc_type:
        inc_type = fallback["type"]

    try:
        traffic_x = float(data.get("traffic_x", fallback["traffic_x"]))
        if traffic_x <= 0:
            traffic_x = fallback["traffic_x"]
    except (TypeError, ValueError):
        traffic_x = fallback["traffic_x"]

    try:
        memory_pct = int(round(float(data.get("memory_pct", fallback["memory_pct"]))))
        memory_pct = max(0, min(100, memory_pct))
    except (TypeError, ValueError):
        memory_pct = fallback["memory_pct"]

    version = str(data.get("version") or fallback["version"]).strip()
    if not version.startswith("v") and re.match(r"^\d+\.\d+", version):
        version = f"v{version}"

    region = str(data.get("region") or fallback["region"]).strip().lower()
    summary = str(data.get("summary") or fallback["summary"]).strip()[:200]

    return {
        "service": service,
        "type": inc_type,
        "traffic_x": round(traffic_x, 2),
        "memory_pct": memory_pct,
        "version": version,
        "region": region,
        "summary": summary,
        "error_log": fallback["error_log"],
    }


def parse_alert(raw_text: str, client: Any | None = None) -> tuple[dict[str, Any], str]:
    """Parse a raw alert/log into structured fields using Groq JSON with regex fallback."""
    if not (raw_text or "").strip():
        return parse_alert_regex(""), "regex"

    prompt = (
        "Extract structured incident fields from the alert below. "
        "Return ONLY valid JSON with keys: service, type, traffic_x (number), "
        "memory_pct (integer 0-100), version (string like v2.4), region (string like ap-south), "
        "summary (short 1-line description).\n"
        f"Known services: {', '.join(ALLOWED_SERVICES)}. "
        f"Known types: {', '.join(ALLOWED_TYPES)}.\n\n"
        f"Alert:\n{raw_text[:2000]}"
    )
    raw_resp = _chat_completion_with_retries(
        messages=[
            {"role": "system", "content": "You output strict JSON only, with no prose."},
            {"role": "user", "content": prompt},
        ],
        client=client,
        max_tokens=220,
        temperature=0.0,
    )
    if raw_resp:
        try:
            parsed_json = json.loads(raw_resp)
            validated = _validate_parsed_fields(parsed_json, raw_text)
            if validated is not None:
                return validated, "llm"
        except json.JSONDecodeError:
            # Try finding embedded JSON object
            m = re.search(r"\{.*\}", raw_resp, re.DOTALL)
            if m:
                try:
                    parsed_json = json.loads(m.group(0))
                    validated = _validate_parsed_fields(parsed_json, raw_text)
                    if validated is not None:
                        return validated, "llm"
                except json.JSONDecodeError:
                    pass

    return parse_alert_regex(raw_text), "regex"


def template_explanation(
    incident: dict[str, Any],
    decision: dict[str, Any],
    memory_enabled: bool = True,
) -> str:
    """Deterministic template explanation used when Groq is unavailable or malformed."""
    verdict = decision.get("verdict", "")
    score = decision.get("score", 0)
    primary = decision.get("primary_precedent")
    service = incident.get("service", "service")
    inc_type = incident.get("type", "incident")

    if not memory_enabled:
        return (
            f"Memory is disabled, so no past {service} {inc_type} incidents were consulted. "
            "Follow standard triage diagnostics and get human approval before making production changes."
        )
    if not primary:
        return (
            f"OpsLore abstained on {service} {inc_type} because no recalled precedent met the "
            "applicability threshold. Investigate metrics and logs safely before applying any fix."
        )
    diff_summary = ""
    if decision.get("condition_diff"):
        diff_summary = "; ".join(decision["condition_diff"].get("summary_lines", [])[:3])
    return (
        f"Verdict {verdict} (score {score}/100) based on {primary['id']} "
        f"(outcome: {primary.get('outcome')}). "
        f"Condition comparison: {diff_summary}. "
        f"Human approval is required before executing: {primary.get('fix', 'any remediation')}."
    )


def generate_explanation(
    incident: dict[str, Any],
    decision: dict[str, Any],
    memory_enabled: bool = True,
    client: Any | None = None,
) -> tuple[str, bool]:
    """Generate a concise 2-3 sentence explanation grounded in deterministic decision output.

    Returns `(text, used_fallback)`.
    """
    verdict = decision.get("verdict", "")
    score = decision.get("score", 0)
    primary = decision.get("primary_precedent")
    cond = incident.get("conditions") or incident

    if not memory_enabled:
        prompt = (
            f"An on-call engineer sees a {incident.get('service')} {incident.get('type')} alert "
            f"(traffic {cond.get('traffic_x')}x, memory {cond.get('memory_pct')}%, "
            f"version {cond.get('version')}, region {cond.get('region')}). "
            "Memory is disabled. Write 2 concise sentences giving safe, read-only triage advice "
            "without executing anything."
        )
    else:
        primary_info = (
            f"Primary precedent: {primary['id']} (outcome={primary.get('outcome')}, fix={primary.get('fix')})."
            if primary
            else "No relevant precedent found."
        )
        diff_lines = (
            ", ".join(decision["condition_diff"]["summary_lines"])
            if decision.get("condition_diff")
            else "N/A"
        )
        prompt = (
            f"Incident: {incident.get('service')} {incident.get('type')}, "
            f"traffic {cond.get('traffic_x')}x, memory {cond.get('memory_pct')}%, "
            f"version {cond.get('version')}, region {cond.get('region')}.\n"
            f"Deterministic verdict: {verdict} (applicability score {score}/100).\n"
            f"{primary_info}\n"
            f"Condition diff: {diff_lines}\n"
            f"What would flip verdict: {decision.get('what_would_change')}\n"
            "Write 2-3 crisp sentences explaining this verdict to an on-call engineer. "
            "Do not contradict the verdict or invent incident IDs."
        )

    raw_resp = _chat_completion_with_retries(
        messages=[
            {
                "role": "system",
                "content": (
                    "You are OpsLore, an applicability-aware on-call incident assistant. "
                    "Be concise, factual, and remind that human approval is required."
                ),
            },
            {"role": "user", "content": prompt},
        ],
        client=client,
        max_tokens=220,
        temperature=0.2,
    )
    if raw_resp and len(raw_resp.strip()) >= 15:
        return raw_resp.strip(), False
    return template_explanation(incident, decision, memory_enabled=memory_enabled), True
