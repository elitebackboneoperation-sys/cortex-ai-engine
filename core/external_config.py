"""Pembacaan kill switch aksi eksternal: config/external_actions.json. FAIL-CLOSED.

Aturan:
- Hanya JSON boolean `true` pada `external_actions_enabled` yang mengaktifkan aksi eksternal.
- Semua kondisi lain = NONAKTIF, dengan alasan yang jelas:
    MISSING           file tidak ada
    UNREADABLE        file tidak bisa dibaca
    INVALID_JSON      isi bukan JSON valid
    INVALID_STRUCTURE akar JSON bukan objek
    NOT_BOOLEAN       nilai bukan boolean (mis. "true", 1)
    DISABLED          nilai boolean false
    OK                nilai boolean true (satu-satunya kondisi aktif)
- Dibaca ulang setiap kali dipanggil. Tidak di-cache.
- Modul ini tidak melakukan jaringan dan tidak membuka kunci/token apa pun.
"""

import json
from dataclasses import dataclass
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_EXTERNAL_CONFIG = BASE_DIR / "config" / "external_actions.json"


@dataclass(frozen=True)
class ExternalConfig:
    enabled: bool
    reason: str


def load_external_config(path: Path | None = None) -> ExternalConfig:
    p = path or DEFAULT_EXTERNAL_CONFIG
    if not p.exists():
        return ExternalConfig(False, "MISSING")
    try:
        text = p.read_text(encoding="utf-8-sig")
    except OSError:
        return ExternalConfig(False, "UNREADABLE")
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return ExternalConfig(False, "INVALID_JSON")
    if not isinstance(data, dict):
        return ExternalConfig(False, "INVALID_STRUCTURE")
    value = data.get("external_actions_enabled", False)
    if not isinstance(value, bool):
        return ExternalConfig(False, "NOT_BOOLEAN")
    if value is False:
        return ExternalConfig(False, "DISABLED")
    return ExternalConfig(True, "OK")


DISABLED = ExternalConfig(False, "NOT_LOADED")
