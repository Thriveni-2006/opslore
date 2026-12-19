"""Local JSON sidecar store (`data/incident_store.json`) for deterministic comparisons."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from core.config import INCIDENT_STORE_PATH


def load_store(path: Path | None = None) -> dict[str, dict[str, Any]]:
    """Load the incident sidecar mapping `incident_id -> incident_dict`."""
    target = path or INCIDENT_STORE_PATH
    if not target.exists():
        return {}
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except (OSError, json.JSONDecodeError):
        return {}
    return {}


def save_store(store: dict[str, dict[str, Any]], path: Path | None = None) -> None:
    """Persist the incident sidecar mapping cleanly to JSON."""
    target = path or INCIDENT_STORE_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(store, indent=2), encoding="utf-8")


def upsert_incident(incident: dict[str, Any], path: Path | None = None) -> dict[str, Any]:
    """Insert or update an incident record by its `id` in the sidecar store."""
    store = load_store(path)
    inc_id = str(incident["id"]).strip()
    record = dict(incident)
    record.setdefault("synthetic", True)
    store[inc_id] = record
    save_store(store, path)
    return record


def get_incident(incident_id: str, path: Path | None = None) -> dict[str, Any] | None:
    """Retrieve a single incident record by ID, or None if missing."""
    return load_store(path).get(incident_id)


def list_incidents(path: Path | None = None) -> list[dict[str, Any]]:
    """Return all stored incidents ordered by numeric ID suffix."""
    store = load_store(path)

    def _sort_key(item: dict[str, Any]) -> tuple[int, str]:
        inc_id = str(item.get("id", ""))
        m = re.search(r"(\d+)$", inc_id)
        return (int(m.group(1)) if m else 0, inc_id)

    return sorted(store.values(), key=_sort_key)


def get_next_incident_id(path: Path | None = None) -> str:
    """Return the next sequential `INC-XXX` identifier."""
    store = load_store(path)
    max_num = 100
    for inc_id in store:
        m = re.search(r"INC-(\d+)", str(inc_id), re.IGNORECASE)
        if m:
            max_num = max(max_num, int(m.group(1)))
    return f"INC-{max_num + 1}"
