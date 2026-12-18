"""Format pesan, kontrak transport, dan penyamaran audit untuk notify_owner. TANPA pengiriman.

- build_message: pesan HANYA dari templat internal (bukan teks bebas). Maks 280 karakter.
- Envelope: amplop rencana. repr() menyembunyikan pesan dan alias penerima.
- NotifyTransport: kontrak antarmuka. QueuedTransport TIDAK mengirim; ia hanya mengembalikan
  QUEUED_FOR_MCP_DISPATCH (sampai integrasi MCP benar-benar aktif dan disetujui user).
- Audit: hanya kunci yang diizinkan yang boleh masuk log umum. Isi pesan dan alias penerima
  diganti hash pendek. Nomor telepon tidak pernah ada di sini.

Tidak ada jaringan, tidak ada pembacaan env, tidak ada penulisan berkas. Tidak didaftarkan ke HANDLERS.
"""

import hashlib
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

from core.external_config import ExternalConfig
from core.notify_limits import NotifyLedger, plan_notify_owner_limited
from core.notify_payload import CAMERA_RE, MAX_MESSAGE_CHARS, NotifyPlan

TEMPLATE = "Gerakan terdeteksi di kamera {camera_id} pukul {hhmm}."
CHANNEL = "agent_kerja"  # satu-satunya jalur notifikasi otomatis (spec 11.1)
PLAN_READY = "PLAN_READY_NO_HANDLER"

AUDIT_KEYS = ("event_id", "camera_id", "status", "reasons", "kill_switch_reason",
              "message_sha256", "recipient_ref")


def build_message(camera_id: str, when: datetime) -> str:
    if not isinstance(camera_id, str) or not CAMERA_RE.match(camera_id):
        raise ValueError("BAD_CAMERA_ID")
    msg = TEMPLATE.format(camera_id=camera_id, hhmm=when.strftime("%H:%M"))
    if len(msg) > MAX_MESSAGE_CHARS:
        raise ValueError("MESSAGE_TOO_LONG")
    return msg


@dataclass(frozen=True)
class Envelope:
    event_id: str
    channel: str
    recipient_alias: str = field(repr=False)  # tidak tampil di repr/log
    camera_id: str
    message: str = field(repr=False)          # tidak tampil di repr/log


class NotifyTransport(Protocol):
    def dispatch(self, envelope: Envelope) -> str:
        """Mengembalikan status jujur. Implementasi tidak boleh mengklaim 'terkirim' bila belum."""
        ...


class QueuedTransport:
    """Placeholder. Tidak mengirim apa pun. Status sampai MCP aktif."""

    def dispatch(self, envelope: Envelope) -> str:
        return "QUEUED_FOR_MCP_DISPATCH"


def build_envelope(payload: object, config: dict, cfg: ExternalConfig,
                   ledger: NotifyLedger, now: datetime) -> tuple[NotifyPlan, Envelope | None]:
    """Rencana + amplop bila lolos semua. Tidak mencatat ke ledger dan tidak memanggil transport."""
    plan = plan_notify_owner_limited(payload, config, cfg, ledger, now)
    if plan.status != PLAN_READY:
        return plan, None
    channel = next((r.get("channel") for r in config.get("recipients", [])
                    if isinstance(r, dict) and r.get("alias") == payload["recipient"]), None)
    if channel != CHANNEL:
        return NotifyPlan("RECIPIENT_DENIED", ("CHANNEL_NOT_ALLOWED",)), None
    env = Envelope(payload["event_id"], channel, payload["recipient"], payload["camera_id"], payload["message"])
    return plan, env


def _short_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def audit_entry(payload: object, plan: NotifyPlan) -> dict:
    """Entri audit untuk log umum. Pesan dan alias penerima hanya tampil sebagai hash."""
    data = payload if isinstance(payload, dict) else {}
    entry = {
        "event_id": data.get("event_id"),
        "camera_id": data.get("camera_id"),
        "status": plan.status,
        "reasons": list(plan.reasons),
    }
    if isinstance(data.get("message"), str):
        entry["message_sha256"] = _short_hash(data["message"])
    if isinstance(data.get("recipient"), str):
        entry["recipient_ref"] = _short_hash(data["recipient"])
    if plan.status == "BLOCKED_KILL_SWITCH" and plan.reasons:
        entry["kill_switch_reason"] = plan.reasons[0]
    return redact_for_audit(entry)


def redact_for_audit(entry: dict) -> dict:
    """Hanya kunci dalam AUDIT_KEYS yang diteruskan. Kunci lain (termasuk message/recipient) dibuang."""
    return {k: entry[k] for k in AUDIT_KEYS if k in entry}
