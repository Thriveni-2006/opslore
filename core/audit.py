"""Audit log persistence (`data/audit_log.json`) for human-approved outcomes."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.config import AUDIT_LOG_PATH


def load_audit_log(path: Path | None = None) -> list[dict[str, Any]]:
    """Load all recorded audit entries (most recent first)."""
    target = path or AUDIT_LOG_PATH
    if not target.exists():
        return []
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return data
    except (OSError, json.JSONDecodeError):
        return []
    return []


def append_audit_entry(
    user: str,
    role: str,
    incident_id: str,
    service: str,
    inc_type: str,
    outcome: str,
    fix: str,
    note: str = "",
    hindsight_ok: bool = True,
    path: Path | None = None,
) -> dict[str, Any]:
    """Append a human-approved outcome entry to the audit log."""
    target = path or AUDIT_LOG_PATH
    entries = load_audit_log(target)
    entry = {
        "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "user": user,
        "role": role,
        "incident_id": incident_id,
        "service": service,
        "type": inc_type,
        "outcome": outcome,
        "fix": fix,
        "note": note.strip(),
        "hindsight_retained": bool(hindsight_ok),
    }
    entries.insert(0, entry)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(entries, indent=2), encoding="utf-8")
    return entry
