"""Validasi token untuk endpoint ingest.

Sumber token global: environment variable (nama dari config 'token_env',
default CORTEX_INGEST_TOKEN). Token kosong berarti belum dikonfigurasi:
receiver menolak semua request (fail closed).

Token per site: config 'sites' berisi {site_id: {"token_env": "NAMA_ENV"}}.
Bila site punya token sendiri di environment, token itu yang wajib dipakai.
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
    # Token hanya dari environment variable (fail-closed). Field 'token' di config tidak dipakai.
    return os.environ.get(env_name, "").strip()


def is_authorized(expected: str, provided: str | None) -> bool:
    # Fail closed: tipe bukan string (atau kosong) selalu ditolak.
    if not isinstance(expected, str) or not isinstance(provided, str):
        return False
    if not expected or not provided:
        return False
    return hmac.compare_digest(expected.encode("utf-8"), provided.encode("utf-8"))


def load_ingest_config() -> dict:
    """Blok konfigurasi 'ingest' dari endpoints.json (kosong bila tidak ada)."""
    return _read_ingest_cfg()


def require_site_id() -> bool:
    return bool(_read_ingest_cfg().get("require_site_id", False))


def known_sites() -> set:
    """Daftar site_id yang terdaftar di config."""
    sites = _read_ingest_cfg().get("sites")
    if not isinstance(sites, dict):
        return set()
    return {str(k) for k in sites.keys() if str(k).strip()}


def load_site_tokens() -> dict:
    """Peta site_id -> token, hanya untuk site yang env token-nya terisi."""
    sites = _read_ingest_cfg().get("sites")
    out = {}
    if not isinstance(sites, dict):
        return out
    for site_id, site_cfg in sites.items():
        if not isinstance(site_cfg, dict):
            continue
        env_name = site_cfg.get("token_env")
        if not isinstance(env_name, str) or not env_name.strip():
            continue
        token = os.environ.get(env_name.strip(), "").strip()
        if token:
            out[str(site_id)] = token
    return out


def token_for_site(site_id: str, global_token: str) -> str:
    """Token yang harus dipakai untuk site ini; fallback ke token global."""
    return load_site_tokens().get(site_id, global_token)
