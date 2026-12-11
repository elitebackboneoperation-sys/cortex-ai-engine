"""Kanal API resmi klien (Agent Bell) — Elite Backbone Operations.

- Teks saja. Semua field media dibuang sebelum masuk antrean.
- Memori terpisah (AgentBridge.bell). Data pribadi Ebo/Osso tidak pernah ikut.
- Setiap pesan wajib pending_approval dulu. Kirim hanya setelah Ebo menyetujui
  lewat Telegram atau Dashboard.
- Modul ini tidak membuka jaringan. Transport API disuntikkan dari luar
  (default None = hanya antre).
- Nonaktif sampai Ebo mengisi kredensial dan mengeset BELL_API_ENABLED=true.
"""
import os
from pathlib import Path

from core.agent_adapter import AgentBridge

BASE_DIR = Path(__file__).resolve().parent.parent
CLIENT_NAME_DEFAULT = "Elite Backbone Operations"


def _env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def load_config() -> dict:
    return {
        "enabled": _env("BELL_API_ENABLED", "false").lower() == "true",
        "base_url": _env("BELL_API_BASE_URL"),
        "api_key_set": bool(_env("BELL_API_KEY")),
        "client_name": _env("BELL_CLIENT_NAME", CLIENT_NAME_DEFAULT),
        "text_only": True,
    }


class BellApiChannel:
    """Kanal resmi teks untuk klien Elite Backbone Operations."""

    def __init__(self, bridge: AgentBridge | None = None, transport=None,
                 config: dict | None = None) -> None:
        self.bridge = bridge or AgentBridge(bell_transport=transport)
        self.transport = transport
        self.config = config if isinstance(config, dict) else load_config()
        self.agent = self.bridge.bell
        self.channel = "official_api_text"

    def status(self) -> dict:
        return {
            "channel": self.channel,
            "agent": self.agent.agent,
            "client": self.config.get("client_name"),
            "enabled": bool(self.config.get("enabled")),
            "credentials": bool(self.config.get("base_url")) and bool(self.config.get("api_key_set")),
            "text_only": True,
            "note": "nonaktif sampai kredensial API resmi diisi Ebo",
        }

    def submit(self, text: str, meta: dict | None = None) -> dict:
        """Antre pesan teks. Tidak ada pengiriman sebelum disetujui."""
        body = str(text or "").strip()
        if not body:
            return {"ok": False, "reason": "empty"}
        if len(body) > 4000:
            body = body[:4000]
        result = self.bridge.submit_bell(body, meta)
        self.agent.remember("last_submitted", result["id"])
        return result

    def text_only_snapshot(self) -> dict:
        """Kontek teks yang boleh dipakai kanal ini (tanpa media/memori pribadi)."""
        return self.agent.text_only_snapshot()


def submit(text: str, meta: dict | None = None) -> dict:
    """Pintasan tanpa objek untuk pemanggil skrip."""
    return BellApiChannel().submit(text, meta)
