"""Kanal WhatsApp MCP pribadi (Agent Osso).

Khusus nomor pribadi Ebo: status rumah, CCTV, catatan/pengingat.
- Memori terpisah dari kanal lain (AgentBridge.osso). Tidak pernah dibaca Bell.
- Media (foto/audio) boleh lewat kanal ini.
- Aksi sensitif (kirim ke pihak lain, ubah konfigurasi, API baru) masuk antrean
  pending_approval dulu. Ebo menyetujui lewat Telegram atau Dashboard.
- Modul ini tidak membuka jaringan. Transport disuntikkan dari luar
  (default None = hanya antre).
- Nonaktif sampai Ebo mengisi kredensial/QR dan mengeset
  WHATSAPP_MCP_ENABLED=true di .env.
"""
import os
from pathlib import Path

from core import cctv_control
from core.agent_adapter import AgentBridge

BASE_DIR = Path(__file__).resolve().parent.parent
SENSITIVE_WORDS = ("kirim", "teruskan", "share", "bagikan", "hapus", "transfer",
                   "klien", "bell", "api", "integrasi baru", "ubah nomor")
NOTE_LIMIT = 50


def _env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def load_config() -> dict:
    return {
        "enabled": _env("WHATSAPP_MCP_ENABLED", "false").lower() == "true",
        "session": _env("WHATSAPP_MCP_SESSION"),
        "owner_number": _env("WHATSAPP_MCP_OWNER_NUMBER"),
        "bridge_url": _env("WHATSAPP_MCP_BRIDGE_URL"),
        "has_credentials": bool(_env("WHATSAPP_MCP_SESSION")) and bool(_env("WHATSAPP_MCP_OWNER_NUMBER")),
    }


def is_sensitive(text: str) -> bool:
    low = (text or "").lower()
    return any(word in low for word in SENSITIVE_WORDS)


class WhatsappMcpChannel:
    """Kanal pribadi Ebo lewat WhatsApp MCP."""

    def __init__(self, bridge: AgentBridge | None = None, transport=None,
                 config: dict | None = None) -> None:
        self.bridge = bridge or AgentBridge()
        self.transport = transport
        self.config = config if isinstance(config, dict) else load_config()
        self.agent = self.bridge.osso
        self.channel = "whatsapp_mcp"

    # --- status ---
    def status(self) -> dict:
        return {
            "channel": self.channel,
            "agent": self.agent.agent,
            "enabled": bool(self.config.get("enabled")),
            "credentials": bool(self.config.get("has_credentials")),
            "media_allowed": True,
            "note": "nonaktif sampai kredensial/QR WhatsApp MCP diisi Ebo",
        }

    # --- status rumah (dipakai jawaban Osso) ---
    def home_status(self) -> str:
        # Tanpa jaringan: hanya membaca konfigurasi lokal.
        return cctv_control._status_text(cctv_control.load_schedule())  # noqa: SLF001

    # --- catatan / pengingat pribadi (memori privat kanal ini) ---
    def add_note(self, text: str) -> dict:
        notes = self.agent.recall("notes", [])
        if not isinstance(notes, list):
            notes = []
        notes.append(str(text).strip()[:200])
        notes = notes[-NOTE_LIMIT:]
        self.agent.remember("notes", notes)
        return {"ok": True, "notes": len(notes)}

    def list_notes(self) -> list:
        notes = self.agent.recall("notes", [])
        return notes if isinstance(notes, list) else []

    # --- kirim pesan ---
    def send(self, text: str, media=None) -> dict:
        if not self.config.get("enabled"):
            return {"ok": False, "reason": "disabled",
                    "note": "isi WHATSAPP_MCP_ENABLED=true setelah kredensial siap"}
        if is_sensitive(text):
            entry = self.bridge.submit_approval(
                "osso", self.channel, text,
                {"needs": "explicit_approval", "media": bool(media)})
            return {"ok": True, "queued": True, "status": "pending_approval",
                    "id": entry["id"]}
        delivered = False
        if self.transport is not None:
            try:
                delivered = bool(self.transport.send(text, media=media))
            except Exception:  # noqa: BLE001
                delivered = False
        return {"ok": True, "channel": self.channel, "agent": "osso",
                "media_allowed": True, "delivered": delivered,
                "queued": not delivered}

    # --- pesan masuk dari Ebo ---
    def handle_owner_text(self, text: str) -> dict:
        raw = (text or "").strip()
        if not raw:
            return {"ok": False, "reason": "empty"}
        command = cctv_control.handle_text(raw)
        if command:
            return {"ok": True, "kind": "cctv", "reply": command["reply"],
                    "action": command.get("action")}
        low = raw.lower()
        if low.startswith(("catat", "ingat", "pengingat", "reminder")):
            body = raw.split(" ", 1)[1] if " " in raw else ""
            self.add_note(body)
            return {"ok": True, "kind": "note", "reply": "Catatan disimpan."}
        if "status rumah" in low or "status cctv" in low:
            return {"ok": True, "kind": "status", "reply": self.home_status()}
        return {"ok": True, "kind": "chat",
                "reply": "Pesan diterima. Aksi ini tidak mengubah apa pun."}


def handle_owner_text(text: str) -> dict:
    """Pintasan tanpa objek untuk pemanggil skrip."""
    return WhatsappMcpChannel().handle_owner_text(text)
