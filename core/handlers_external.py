"""Rancangan handler eksternal: notify_owner (WhatsApp MCP).

STATUS: RANCANGAN UNTUK REVIEW. TIDAK didaftarkan ke action_worker.HANDLERS.
Aktivasi memerlukan persetujuan eksplisit user (docs/EXTERNAL_ACTIONS_SPEC.md bagian 5).

Sifat handler:
- Eksternal: membangun pesan dari template internal, memvalidasi payload & penerima,
  memeriksa kill switch & batas laju, membangun amplop, dan mengantrekan dispatch
  lewat QueuedTransport (TIDAK mengirim apa pun; status jujur QUEUED_FOR_MCP_DISPATCH).
- Tidak membuka jaringan. QueuedTransport tidak mengirim.
- Idempoten: event_id yang sudah tercatat terkirim mengembalikan "ALREADY_DONE".
- Mengembalikan None (-> EXECUTED) jika berhasil, "ALREADY_DONE" jika duplikat,
  atau melempar exception (-> FAILED) jika gagal.
- Antrean tidak diubah. Hasil dicatat lewat write_log.

Integrasi ke HANDLERS dilakukan HANYA setelah:
1. User menyetujui aktivasi secara eksplisit.
2. Handler diuji di folder sementara dengan jaringan diblokir.
3. Kill switch external_actions_enabled diubah menjadi true oleh user.
"""

import json
from datetime import datetime
from pathlib import Path
from typing import Optional

from core.external_config import load_external_config
from core.logging_utils import write_log
from core.notify_limits import NotifyLedger, parse_rate_config, plan_notify_owner_limited
from core.notify_message import (
    QueuedTransport,
    audit_entry,
    build_envelope,
    build_message,
    redact_for_audit,
)
from core.recipient_allowlist import check_recipient_for_action

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = BASE_DIR / "config" / "external_actions.json"
AUDIT_LOG = "notify_audit"

# Ledger in-memory (tidak persisten antar run). Pencatatan persisten = tugas pengirim sungguhan kelak.
_LEDGER = NotifyLedger()


def _load_config() -> dict:
    if not DEFAULT_CONFIG.exists():
        raise FileNotFoundError("config/external_actions.json tidak ada")
    return json.loads(DEFAULT_CONFIG.read_text(encoding="utf-8-sig"))


def _find_recipient_alias(config: dict, camera_id: str) -> str:
    """Cari alias penerima pertama yang mengizinkan camera_id ini."""
    for entry in config.get("recipients", []):
        if isinstance(entry, dict):
            alias = entry.get("alias")
            cams = entry.get("allowed_cameras", [])
            if isinstance(alias, str) and isinstance(cams, list) and camera_id in cams:
                return alias
    raise ValueError("RECIPIENT_NOT_FOUND")


def notify_owner(entry: dict) -> Optional[str]:
    """Handler aksi eksternal notify_owner.

    RANCANGAN untuk review. TIDAK didaftarkan ke HANDLERS.

    Args:
        entry: entri antrean dengan field event_id, camera_id, event, action, status.

    Returns:
        "ALREADY_DONE" jika event_id sudah tercatat terkirim.
        None jika berhasil (action_worker mencatat EXECUTED).

    Raises:
        ValueError: jika validasi gagal, penerima tidak ditemukan, atau batas laju terlampaui.
        FileNotFoundError: jika config tidak ada.
    """
    event_id = entry.get("event_id")
    camera_id = entry.get("camera_id")
    if not event_id or not camera_id:
        raise ValueError("event_id atau camera_id kosong")

    now = datetime.now()
    config = _load_config()
    cfg = load_external_config()

    # Kill switch (defensive; action_worker juga memeriksa sebelum memanggil handler)
    if not cfg.enabled:
        raise ValueError(f"KILL_SWITCH_{cfg.reason}")

    # Cari penerima yang mengizinkan kamera ini
    alias = _find_recipient_alias(config, camera_id)

    # Bangun pesan dari template internal (maks 280 karakter)
    message = build_message(camera_id, now)

    payload = {
        "event_id": event_id,
        "camera_id": camera_id,
        "recipient": alias,
        "message": message,
    }

    # Rencana lengkap: payload -> penerima -> kill switch -> laju & idempotensi
    plan, env = build_envelope(payload, config, cfg, _LEDGER, now)
    if env is None:
        if plan.status == "ALREADY_SENT":
            return "ALREADY_DONE"
        raise ValueError(plan.status)

    # Dispatch via QueuedTransport (tidak mengirim, status jujur)
    transport = QueuedTransport()
    status = transport.dispatch(env)

    # Catat ke ledger setelah dispatch
    rate = parse_rate_config(config)
    if rate is not None:
        _LEDGER.record(event_id, camera_id, now)

    # Audit (tanpa pesan, alias, atau nomor)
    audit = audit_entry(payload, plan)
    audit["status"] = status
    write_log(AUDIT_LOG, redact_for_audit(audit))

    if status == "QUEUED_FOR_MCP_DISPATCH":
        return None  # EXECUTED
    return status