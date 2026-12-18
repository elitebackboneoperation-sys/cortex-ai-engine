"""Kontrak transport MCP dry-run di balik QueuedTransport. TANPA jaringan, TANPA pengiriman.

- DryRunMcpTransport: membungkus QueuedTransport. Hanya mencatat jumlah panggilan (tanpa isi pesan,
  alias, atau nomor). Status yang dikembalikan selalu QUEUED_FOR_MCP_DISPATCH.
- check_transport_contract(t, envelope): memastikan transport memenuhi kontrak:
    * punya dispatch yang dapat dipanggil
    * mengembalikan str dari STATUS_SET (status jujur)
    * tidak pernah mengklaim terkirim (SENT, DELIVERED, TERKIRIM)
    * tidak memutasi amplop
    * pengecualian dilaporkan sebagai RAISED tanpa pesan asli

Modul ini tidak membuka socket, tidak memanggil urllib/http, dan tidak didaftarkan ke HANDLERS.
"""

from core.notify_message import Envelope, QueuedTransport

STATUS_SET = frozenset({
    "QUEUED_FOR_MCP_DISPATCH",
    "BLOCKED_KILL_SWITCH",
    "BLOCKED_CONFIG_UNAVAILABLE",
    "BLOCKED_NEEDS_APPROVAL",
    "BLOCKED_NO_MCP_TRANSPORT",
    "BLOCKED_INVALID_ENVELOPE",
    "FAILED",
})
FORBIDDEN_CLAIMS = frozenset({"SENT", "DELIVERED", "TERKIRIM", "DELIVERED_TO_OWNER"})


class DryRunMcpTransport:
    """Transport dry-run. Tidak punya koneksi; hanya menghitung panggilan."""

    def __init__(self) -> None:
        self._inner = QueuedTransport()
        self.calls = 0

    def dispatch(self, envelope: Envelope) -> str:
        self.calls += 1
        return self._inner.dispatch(envelope)


def check_transport_contract(transport: object, envelope: Envelope) -> dict:
    codes = []
    dispatch = getattr(transport, "dispatch", None)
    if not callable(dispatch):
        return {"ok": False, "codes": ["NO_DISPATCH"], "status": None}
    snap = (envelope.event_id, envelope.channel, envelope.recipient_alias, envelope.camera_id, envelope.message)
    try:
        status = dispatch(envelope)
    except Exception:  # noqa: BLE001 - fail-closed; pesan asli sengaja tidak dikembalikan
        return {"ok": False, "codes": ["RAISED"], "status": None}
    if (envelope.event_id, envelope.channel, envelope.recipient_alias, envelope.camera_id, envelope.message) != snap:
        codes.append("ENVELOPE_MUTATED")
    if not isinstance(status, str):
        codes.append("NOT_STRING")
    else:
        if status in FORBIDDEN_CLAIMS:
            codes.append("FORBIDDEN_CLAIM")
        elif status not in STATUS_SET:
            codes.append("UNKNOWN_STATUS")
    return {"ok": not codes, "codes": codes, "status": status if isinstance(status, str) else None}
