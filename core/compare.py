"""Deterministic condition comparison and Applicability Score calculation."""

from __future__ import annotations

import re
from typing import Any

from core.config import APPLICABILITY_WEIGHTS

_VERSION_RE = re.compile(r"v?(\d+)(?:\.(\d+))?(?:\.(\d+))?", re.IGNORECASE)


def _normalize_incident(data: dict[str, Any]) -> dict[str, Any]:
    """Accept either a full incident dict or a flat conditions dict."""
    cond = data.get("conditions") if isinstance(data.get("conditions"), dict) else data
    return {
        "service": str(data.get("service") or cond.get("service") or "").strip().lower(),
        "type": str(data.get("type") or cond.get("type") or "").strip().lower(),
        "traffic_x": float(cond.get("traffic_x", 1.0) or 1.0),
        "memory_pct": float(cond.get("memory_pct", 0.0) or 0.0),
        "version": str(cond.get("version") or "v0.0").strip(),
        "region": str(cond.get("region") or "unknown").strip().lower(),
    }


def _parse_version(version_str: str) -> tuple[int, int] | None:
    m = _VERSION_RE.search(version_str or "")
    if not m:
        return None
    major = int(m.group(1))
    minor = int(m.group(2) or 0)
    return (major, minor)


def _credit(status: str, weight: int) -> float:
    if status == "match":
        return float(weight)
    if status == "near":
        return weight * 0.5
    return 0.0


def compare_conditions(today: dict[str, Any], past: dict[str, Any]) -> dict[str, Any]:
    """Compare today's incident conditions against a past precedent.

    Tolerances:
      - memory: within 15 percentage points -> match; 16-25 -> near; >25 -> differs
      - traffic: within 50% of past traffic -> match; 51-85% -> near; >85% -> differs
      - version: same major.minor -> match; same major -> near; different major -> differs
      - region: exact match -> match; same macro region prefix -> near; else -> differs
      - service+type: both match -> match; one matches -> near; neither -> differs

    Applicability Score (0-100) uses transparent heuristic weights:
      memory 35, traffic 25, version 20, region 10, service+type 10.
    """
    t = _normalize_incident(today)
    p = _normalize_incident(past)

    # 1. Memory (weight 35, tolerance +-15 points)
    mem_diff = abs(t["memory_pct"] - p["memory_pct"])
    if mem_diff <= 15:
        mem_status = "match"
    elif mem_diff <= 25:
        mem_status = "near"
    else:
        mem_status = "differs"
    t_mem_disp = f"{int(round(t['memory_pct']))}%"
    p_mem_disp = f"{int(round(p['memory_pct']))}%"
    mem_item = {
        "key": "memory",
        "label": "Memory",
        "today": t_mem_disp,
        "past": p_mem_disp,
        "status": mem_status,
        "weight": APPLICABILITY_WEIGHTS["memory"],
        "points": _credit(mem_status, APPLICABILITY_WEIGHTS["memory"]),
        "text": f"memory {t_mem_disp} vs {p_mem_disp} ({mem_status})",
    }

    # 2. Traffic (weight 25, tolerance within 50%)
    base_traffic = max(p["traffic_x"], 0.1)
    traffic_rel = abs(t["traffic_x"] - p["traffic_x"]) / base_traffic
    if traffic_rel <= 0.50:
        traf_status = "match"
    elif traffic_rel <= 0.85:
        traf_status = "near"
    else:
        traf_status = "differs"
    t_traf_disp = f"{t['traffic_x']:.1f}x"
    p_traf_disp = f"{p['traffic_x']:.1f}x"
    traf_item = {
        "key": "traffic",
        "label": "Traffic",
        "today": t_traf_disp,
        "past": p_traf_disp,
        "status": traf_status,
        "weight": APPLICABILITY_WEIGHTS["traffic"],
        "points": _credit(traf_status, APPLICABILITY_WEIGHTS["traffic"]),
        "text": f"traffic {t_traf_disp} vs {p_traf_disp} ({traf_status})",
    }

    # 3. Version (weight 20, tolerance same minor version)
    tv = _parse_version(t["version"])
    pv = _parse_version(p["version"])
    if tv is not None and pv is not None:
        if tv == pv:
            ver_status = "match"
        elif tv[0] == pv[0]:
            ver_status = "near"
        else:
            ver_status = "differs"
    else:
        ver_status = "match" if t["version"].lower() == p["version"].lower() else "differs"
    ver_item = {
        "key": "version",
        "label": "Version",
        "today": t["version"],
        "past": p["version"],
        "status": ver_status,
        "weight": APPLICABILITY_WEIGHTS["version"],
        "points": _credit(ver_status, APPLICABILITY_WEIGHTS["version"]),
        "text": f"version {t['version']} vs {p['version']} ({ver_status})",
    }

    # 4. Region (weight 10, tolerance same region)
    if t["region"] == p["region"]:
        reg_status = "match"
    elif t["region"].split("-")[0] == p["region"].split("-")[0]:
        reg_status = "near"
    else:
        reg_status = "differs"
    reg_item = {
        "key": "region",
        "label": "Region",
        "today": t["region"],
        "past": p["region"],
        "status": reg_status,
        "weight": APPLICABILITY_WEIGHTS["region"],
        "points": _credit(reg_status, APPLICABILITY_WEIGHTS["region"]),
        "text": f"region {t['region']} vs {p['region']} ({reg_status})",
    }

    # 5. Service + Type (weight 10)
    same_service = bool(t["service"] and t["service"] == p["service"])
    same_type = bool(t["type"] and t["type"] == p["type"])
    if same_service and same_type:
        st_status = "match"
    elif same_service or same_type:
        st_status = "near"
    else:
        st_status = "differs"
    t_st = f"{t['service']}/{t['type']}"
    p_st = f"{p['service']}/{p['type']}"
    st_item = {
        "key": "service_type",
        "label": "Service + Type",
        "today": t_st,
        "past": p_st,
        "status": st_status,
        "weight": APPLICABILITY_WEIGHTS["service_type"],
        "points": _credit(st_status, APPLICABILITY_WEIGHTS["service_type"]),
        "text": f"service+type {t_st} vs {p_st} ({st_status})",
    }

    items = [mem_item, traf_item, ver_item, reg_item, st_item]
    by_key = {item["key"]: item for item in items}
    raw_score = sum(item["points"] for item in items)
    score = int(round(raw_score))
    critical_differs = [
        k for k in ("memory", "version") if by_key[k]["status"] == "differs"
    ]

    return {
        "items": items,
        "by_key": by_key,
        "score": score,
        "raw_score": raw_score,
        "critical_differs": critical_differs,
        "summary_lines": [item["text"] for item in items],
    }
