"""Ringkasan keputusan akhir (readiness) notify_owner. Baca/simulasi murni.

Menyatukan: external_config (kill switch), recipient_allowlist, notify_limits (rate_limit),
dan notify_simulator (sampel dry-run). Hasil berupa verdict READY atau NOT_READY beserta daftar blocker.

- Tidak membaca berkas. Config dan kill switch diterima sebagai argumen.
- Tidak mengubah config, ledger, maupun HANDLERS. Hanya membaca status HANDLERS.
- Tidak melakukan jaringan/MCP. Sampel memakai QueuedTransport (tidak mengirim).
- Tidak menampilkan alias penerima, pesan, atau nomor. Hanya jumlah penerima dan kode alasan.

READY hanya mungkin jika SEMUA blocker hilang. TRANSPORT_NOT_ACTIVE selalu ada selama
integrasi MCP belum aktif dan disetujui user, sehingga verdict sekarang selalu NOT_READY.
"""

from datetime import datetime

import action_worker
from core.external_config import ExternalConfig
from core.notify_limits import NotifyLedger, parse_rate_config
from core.notify_message import QueuedTransport
from core.notify_simulator import simulate_notify
from core.recipient_allowlist import validate_recipients


def readiness_summary(config: object, cfg: ExternalConfig, ledger: NotifyLedger, now: datetime,
                      sample_payload: object = None) -> dict:
    blockers: list[str] = []
    if not isinstance(config, dict):
        return {"verdict": "NOT_READY", "blockers": ["CONFIG_NOT_OBJECT", "TRANSPORT_NOT_ACTIVE"],
                "kill_switch": cfg.reason, "recipients_configured": 0, "allowlist_reasons": []}

    if not cfg.enabled:
        blockers.append("KILL_SWITCH_OFF")
    if "notify_owner" not in action_worker.HANDLERS:
        blockers.append("NO_HANDLER")

    recipients = config.get("recipients")
    count = len(recipients) if isinstance(recipients, list) else 0
    if count == 0:
        blockers.append("NO_RECIPIENTS")

    allow = validate_recipients(config)
    if not allow.ok:
        blockers.append("ALLOWLIST_INVALID")
    if parse_rate_config(config) is None:
        blockers.append("RATE_CONFIG_INVALID")
    blockers.append("TRANSPORT_NOT_ACTIVE")

    summary = {
        "verdict": "READY" if not blockers else "NOT_READY",
        "blockers": blockers,
        "kill_switch": cfg.reason,
        "recipients_configured": count,
        "allowlist_reasons": list(allow.reasons),
    }
    if sample_payload is not None:
        r = simulate_notify(sample_payload, config, cfg, ledger, now, QueuedTransport())
        summary["sample"] = {"status": r["status"], "dry_run": r["dry_run"], "sent": r["sent"]}
    return summary
