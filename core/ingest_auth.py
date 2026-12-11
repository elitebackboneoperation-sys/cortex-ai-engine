"""Validasi token sederhana untuk endpoint ingest.

Sumber token (prioritas): environment variable (nama dari config 'token_env',
default CORTEX_INGEST_TOKEN), lalu field 'token' di config/endpoints.json.
Token kosong berarti belum dikonfigurasi: receiver menolak semua request (fail closed).
"""

from __future__ import annotations

import hmac
import json
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
ENDPOINTS_PATH = BASE_DIR / "config" / "endpoints.json"
TOKEN_HEADER = "X-Ingest-Token"
DEFAULT_TOKEN_ENV = "CORTEX_INGEST_TOKEN"


def _read_ingest_cfg() -> dict:
    try:
        return json.loads(ENDPOINTS_PATH.read_text(encoding="utf-8-sig"))["ingest"]
    except (OSError, ValueError, KeyError):
        return {}


def load_ingest_token() -> str:
    cfg = _read_ingest_cfg()
    # Config rusak/tidak ada -> fail-closed, tanpa fallback ke env default.
    if not cfg:
        return ""
    env_name = cfg.get("token_env", DEFAULT_TOKEN_ENV)
    # Token hanya dari environment variable (fail-closed). Field 'token' di config tidak dipakai lagi.
    return os.environ.get(env_name, "").strip()


def is_authorized(expected: str, provided: str | None) -> bool:
    # Fail closed: tipe bukan string (atau kosong) selalu ditolak. Receiver hanya mengirim str atau None.
    if not isinstance(expected, str) or not isinstance(provided, str):
        return False
    if not expected or not provided:
        return False
    return hmac.compare_digest(expected.encode("utf-8"), provided.encode("utf-8"))
