"""Run-once seeding script for OpsLore.

Creates the Hindsight bank `opslore-prod`, retains the 10 synthetic incidents
from `data/incidents_data.py`, writes the deterministic sidecar `data/incident_store.json`,
and creates `data/seeded.flag` so repeated runs do not duplicate memories.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone

from core.config import HINDSIGHT_BANK_ID, HINDSIGHT_BANK_NAME, SEEDED_FLAG_PATH
from core.memory import create_hindsight_client, ensure_bank, retain_incident
from core.store import save_store
from data.incidents_data import SYNTHETIC_INCIDENTS


def main() -> int:
    if SEEDED_FLAG_PATH.exists():
        print(f"Already seeded ({SEEDED_FLAG_PATH} exists). Skipping Hindsight retain.")
        return 0

    # Always write local deterministic sidecar first
    sidecar = {inc["id"]: inc for inc in SYNTHETIC_INCIDENTS}
    save_store(sidecar)
    print(f"Wrote {len(sidecar)} synthetic incidents to local sidecar store.")

    client = None
    try:
        client = create_hindsight_client()
    except Exception as exc:
        print(f"Hindsight client initialization failed: {type(exc).__name__}")
        return 1

    if client is None:
        print("HINDSIGHT_BASE_URL or HINDSIGHT_API_KEY is missing in .env; cannot seed remote bank.")
        return 1

    try:
        bank_ok = ensure_bank(client, bank_id=HINDSIGHT_BANK_ID, name=HINDSIGHT_BANK_NAME)
        print(f"Bank '{HINDSIGHT_BANK_ID}' check/create status: {'ok' if bank_ok else 'continued'}")

        retained = 0
        for inc in SYNTHETIC_INCIDENTS:
            res = retain_incident(inc, client=client, bank_id=HINDSIGHT_BANK_ID)
            status = "ok" if res.get("ok") else "failed"
            print(f"  {inc['id']} ({inc['service']} {inc['type']} -> {inc['outcome']}): {status}")
            if res.get("ok"):
                retained += 1

        if retained == len(SYNTHETIC_INCIDENTS):
            SEEDED_FLAG_PATH.parent.mkdir(parents=True, exist_ok=True)
            SEEDED_FLAG_PATH.write_text(
                json.dumps(
                    {
                        "seeded_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                        "bank_id": HINDSIGHT_BANK_ID,
                        "count": retained,
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            print(f"Seeding complete: {retained}/{len(SYNTHETIC_INCIDENTS)} incidents retained. Flag written.")
            return 0

        print(f"Partial/failed seed ({retained}/{len(SYNTHETIC_INCIDENTS)} retained); flag not written.")
        return 1
    finally:
        if hasattr(client, "close"):
            try:
                client.close()
            except Exception:
                pass


if __name__ == "__main__":
    sys.exit(main())
