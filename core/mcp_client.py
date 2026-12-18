"""Klien MCP nonaktif di belakang saklar mati-permanen. FAIL-CLOSED.

Aturan urutan (setiap send):
1. Amplop bukan Envelope            -> BLOCKED_INVALID_ENVELOPE
2. Kill switch dibaca ulang (tanpa cache) dari berkas:
   - MISSING/UNREADABLE/INVALID_*/NOT_BOOLEAN -> BLOCKED_CONFIG_UNAVAILABLE (alasan dicatat)
   - DISABLED (false)                         -> BLOCKED_KILL_SWITCH
3. Belum disetujui (approved=False)          -> BLOCKED_NEEDS_APPROVAL
4. Tidak ada transport nyata yang disuntikkan -> BLOCKED_NO_MCP_TRANSPORT
5. Transport disuntikkan: hasil dipetakan; status di luar STATUS_SET -> FAILED

Modul ini TIDAK punya transport nyata dan TIDAK membuka jaringan. Default transport = None.
Keluaran hanya berisi status dan alasan kill switch (kode). Tidak menulis log, tidak menyimpan amplop.
"""

from pathlib import Path

import core.external_config as ext
from core.mcp_transport import STATUS_SET
from core.notify_message import Envelope

CONFIG_FAILURES = frozenset({"MISSING", "UNREADABLE", "INVALID_JSON", "INVALID_STRUCTURE", "NOT_BOOLEAN"})


class McpClient:
    def __init__(self, config_path: Path | None = None, transport: object = None) -> None:
        self._config_path = config_path  # None = berkas produksi (hanya dibaca)
        self._transport = transport      # None = tidak ada transport nyata

    def send(self, envelope: object, approved: bool = False) -> dict:
        if not isinstance(envelope, Envelope):
            return {"status": "BLOCKED_INVALID_ENVELOPE", "kill_switch_reason": None}

        cfg = ext.load_external_config(self._config_path)  # dibaca ulang setiap pemanggilan
        if cfg.reason in CONFIG_FAILURES:
            return {"status": "BLOCKED_CONFIG_UNAVAILABLE", "kill_switch_reason": cfg.reason}
        if not cfg.enabled:
            return {"status": "BLOCKED_KILL_SWITCH", "kill_switch_reason": cfg.reason}
        if approved is not True:
            return {"status": "BLOCKED_NEEDS_APPROVAL", "kill_switch_reason": cfg.reason}
        if self._transport is None:
            return {"status": "BLOCKED_NO_MCP_TRANSPORT", "kill_switch_reason": cfg.reason}

        try:
            status = self._transport.dispatch(envelope)
        except Exception:  # noqa: BLE001 - fail-closed; pesan asli tidak dikembalikan
            return {"status": "FAILED", "kill_switch_reason": cfg.reason}
        if not isinstance(status, str) or status not in STATUS_SET:
            status = "FAILED"
        return {"status": status, "kill_switch_reason": cfg.reason}
