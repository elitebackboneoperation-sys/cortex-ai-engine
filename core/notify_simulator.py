"""Simulator dry-run untuk alur notify_owner: payload -> rencana -> amplop -> QueuedTransport -> audit.

- TIDAK mengirim. Hasil selalu sent=False, dry_run=True.
- Hanya menerima QueuedTransport. Transport lain ditolak SEBELUM dipanggil (fail-closed),
  sehingga jalur MCP/jaringan sungguhan tidak bisa terpasang lewat simulator.
- TIDAK mencatat ke NotifyLedger. Simulasi berulang untuk event yang sama tetap menghasilkan
  rencana yang sama. Pencatatan hanya milik pengirim sungguhan kelak.
- Audit memakai redact_for_audit: pesan dan alias penerima tidak pernah keluar.

Tidak didaftarkan ke HANDLERS. Tidak ada jaringan, env, atau penulisan berkas.
"""

from datetime import datetime

from core.external_config import ExternalConfig
from core.notify_limits import NotifyLedger
from core.notify_message import QueuedTransport, audit_entry, build_envelope, redact_for_audit


def simulate_notify(payload: object, config: dict, cfg: ExternalConfig, ledger: NotifyLedger,
                    now: datetime, transport: object) -> dict:
    if not isinstance(transport, QueuedTransport):
        raise ValueError("TRANSPORT_NOT_SIMULATION")

    plan, env = build_envelope(payload, config, cfg, ledger, now)
    status = plan.status if env is None else transport.dispatch(env)

    audit = audit_entry(payload, plan)
    audit["status"] = status
    return {
        "status": status,
        "dry_run": True,
        "sent": False,
        "audit": redact_for_audit(audit),
    }
