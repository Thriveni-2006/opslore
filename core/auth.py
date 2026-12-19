"""Demo authentication using salted PBKDF2-HMAC-SHA256 hashes (`data/users.json`).

Note: This is demo authentication for role separation (oncall vs reviewer),
not production identity security.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
from pathlib import Path
from typing import Any

from core.config import USERS_PATH

PBKDF2_ITERATIONS = 100_000

DEMO_USER_CREDENTIALS: dict[str, tuple[str, str]] = {
    "oncall": ("oncall123", "oncall"),
    "reviewer": ("reviewer123", "reviewer"),
}


def hash_password(password: str, salt_hex: str | None = None, iterations: int = PBKDF2_ITERATIONS) -> tuple[str, str]:
    """Return `(salt_hex, hash_hex)` using salted PBKDF2-HMAC-SHA256."""
    if salt_hex is None:
        salt_bytes = os.urandom(16)
        salt_hex = salt_bytes.hex()
    else:
        salt_bytes = bytes.fromhex(salt_hex)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt_bytes, iterations)
    return salt_hex, digest.hex()


def verify_password(password: str, salt_hex: str, expected_hash_hex: str, iterations: int = PBKDF2_ITERATIONS) -> bool:
    """Verify a password against its salted PBKDF2 hash in constant time."""
    if not salt_hex or not expected_hash_hex:
        return False
    _, computed = hash_password(password, salt_hex=salt_hex, iterations=iterations)
    return hmac.compare_digest(computed, expected_hash_hex)


def ensure_users_file(path: Path | None = None) -> dict[str, Any]:
    """Ensure `data/users.json` exists and contains valid salted PBKDF2 hashes."""
    target = path or USERS_PATH
    existing: dict[str, Any] = {}
    if target.exists():
        try:
            existing = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            existing = {}

    users = existing.get("users") if isinstance(existing, dict) else None
    needs_seed = not isinstance(users, dict) or not users
    if not needs_seed:
        for uname, udata in users.items():
            if not udata.get("salt") or not udata.get("password_hash"):
                needs_seed = True
                break

    if needs_seed:
        seeded_users: dict[str, Any] = {}
        for username, (raw_pw, role) in DEMO_USER_CREDENTIALS.items():
            salt_hex, hash_hex = hash_password(raw_pw)
            seeded_users[username] = {
                "username": username,
                "role": role,
                "algorithm": "pbkdf2_sha256",
                "iterations": PBKDF2_ITERATIONS,
                "salt": salt_hex,
                "password_hash": hash_hex,
            }
        payload = {
            "notice": "Demo authentication only, not production security.",
            "users": seeded_users,
        }
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return payload

    return existing


def load_users(path: Path | None = None) -> dict[str, dict[str, Any]]:
    """Load user records from `data/users.json`."""
    payload = ensure_users_file(path)
    return payload.get("users", {})


def authenticate(username: str, password: str, path: Path | None = None) -> dict[str, str] | None:
    """Authenticate a user and return `{'username': ..., 'role': ...}` or None."""
    clean_user = (username or "").strip().lower()
    if not clean_user or not password:
        return None
    users = load_users(path)
    record = users.get(clean_user)
    if not record:
        return None
    iterations = int(record.get("iterations", PBKDF2_ITERATIONS))
    if verify_password(password, record.get("salt", ""), record.get("password_hash", ""), iterations=iterations):
        return {
            "username": record.get("username", clean_user),
            "role": record.get("role", "oncall"),
        }
    return None
