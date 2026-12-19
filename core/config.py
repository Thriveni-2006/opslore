"""Configuration and constants for OpsLore.

Loads environment variables from `.env` without ever printing or logging secrets.
"""

from __future__ import annotations

import os
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
UI_DIR = BASE_DIR / "ui"

# Load .env from project root if present
load_dotenv(BASE_DIR / ".env")

APP_NAME = "OpsLore"
TAGLINE = "LORE: Log · Observe · Recall · Evaluate. Fix once. Verify always."

HINDSIGHT_BANK_ID = "opslore-prod"
HINDSIGHT_BANK_NAME = "OpsLore Production Incidents"

GROQ_PRIMARY_MODEL = "openai/gpt-oss-120b"
GROQ_FALLBACK_MODEL = "qwen/qwen3-32b"

INCIDENT_STORE_PATH = DATA_DIR / "incident_store.json"
SEEDED_FLAG_PATH = DATA_DIR / "seeded.flag"
USERS_PATH = DATA_DIR / "users.json"
AUDIT_LOG_PATH = DATA_DIR / "audit_log.json"
EVAL_RESULTS_PATH = DATA_DIR / "eval_results.json"

ALLOWED_SERVICES = [
    "payments-api",
    "orders-api",
    "auth-service",
    "search-indexer",
]

ALLOWED_TYPES = [
    "latency",
    "oom",
    "db-pool",
]

ALLOWED_OUTCOMES = [
    "success",
    "failed",
    "partial",
    "unverified",
]

ALLOWED_REGIONS = [
    "ap-south",
    "us-east",
    "eu-west",
    "us-west",
    "eu-central",
]

# Transparent heuristic applicability weights (sum = 100)
APPLICABILITY_WEIGHTS = {
    "memory": 35,
    "traffic": 25,
    "version": 20,
    "region": 10,
    "service_type": 10,
}

# Exact verdict labels
VERDICT_SAFE = "SAFE TO REUSE"
VERDICT_RECHECK = "RE-CHECK BEFORE REUSE"
VERDICT_DONT_REPEAT = "DON'T REPEAT"
VERDICT_NO_PRECEDENT = "NO PRECEDENT, INVESTIGATE"
VERDICT_GENERIC = "GENERIC (memory off)"


def get_hindsight_base_url() -> str:
    """Return configured Hindsight base URL (empty string if unset)."""
    return (os.getenv("HINDSIGHT_BASE_URL") or "").strip()


def get_hindsight_api_key() -> str:
    """Return configured Hindsight API key (never log or print this value)."""
    return (os.getenv("HINDSIGHT_API_KEY") or "").strip()


def get_groq_api_key() -> str:
    """Return configured Groq API key (never log or print this value)."""
    return (os.getenv("GROQ_API_KEY") or "").strip()
