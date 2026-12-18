"""Adapter terisolasi untuk dua kanal agen.

- Agent Osso  : kanal WhatsApp MCP pribadi. Boleh media. Memori terpisah.
- Agent Bell  : API resmi klien EBO, teks saja. Memori terpisah.

Aturan isolasi:
1. Setiap kanal punya instance memori sendiri. Tidak ada objek memori bersama.
2. Kanal Bell hanya menerima teks. Semua field media dibuang sebelum antre.
3. Pesan ke Bell masuk antrean pending_approval dulu. Kirim hanya setelah
   disetujui lewat dashboard atau Telegram.
4. Modul ini tidak membuka jaringan. Pengiriman nyata diserahkan ke transport
   yang disuntikkan (default None = hanya antre).
"""
import datetime
import hashlib
import json
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
QUEUE_PATH = BASE_DIR / "logs" / "pending_approval.jsonl"
MEDIA_KEYS = frozenset({"media", "image", "photo", "audio", "video", "file", "attachment"})


def _now() -> str:
    return datetime.datetime.now().isoformat(timespec="seconds")


class IsolatedContext:
    """Memori privat satu agen. Tidak bisa dibaca agen lain."""

    def __init__(self, agent: str, channel: str, allows_media: bool) -> None:
        self.agent = agent
        self.channel = channel
        self.allows_media = allows_media
        self.__memory = {}

    def remember(self, key: str, value) -> None:
        self.__memory[str(key)] = value

    def recall(self, key: str, default=None):
        return self.__memory.get(str(key), default)

    def forget_all(self) -> None:
        self.__memory.clear()

    def text_only_snapshot(self) -> dict:
        out = {}
        for key, value in self.__memory.items():
            if any(k in key.lower() for k in MEDIA_KEYS):
                continue
            if isinstance(value, (str, int, float, bool)) or value is None:
                out[key] = value
            else:
                out[key] = str(value)[:200]
        return out


class AgentBridge:
    def __init__(self, queue_path: Path | None = None, bell_transport=None) -> None:
        self.osso = IsolatedContext("osso", "whatsapp_mcp", allows_media=True)
        self.bell = IsolatedContext("bell", "official_api_text", allows_media=False)
        self.queue_path = Path(queue_path) if queue_path else QUEUE_PATH
        self._bell_transport = bell_transport
        assert self.osso is not self.bell

    # --- antrean ---
    def _load_queue(self) -> list:
        if not self.queue_path.exists():
            return []
        items = []
        for line in self.queue_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict):
                items.append(obj)
        return items

    def _save_queue(self, items: list) -> None:
        self.queue_path.parent.mkdir(parents=True, exist_ok=True)
        self.queue_path.write_text(
            "".join(json.dumps(i, ensure_ascii=False) + "\n" for i in items),
            encoding="utf-8")

    @staticmethod
    def _text_only(payload: dict) -> dict:
        return {k: v for k, v in (payload or {}).items() if k.lower() not in MEDIA_KEYS}

    # --- kanal Osso (WhatsApp MCP) ---
    def send_osso(self, text: str, media=None) -> dict:
        self.osso.remember("last_text", text)
        if media is not None:
            self.osso.remember("last_media", "attached")
        return {"ok": True, "channel": "whatsapp_mcp", "agent": "osso",
                "media_allowed": True, "queued": False}

    # --- antrean persetujuan umum ---
    def submit_approval(self, agent: str, channel: str, text: str,
                        meta: dict | None = None) -> dict:
        """Masukkan aksi sensitif ke antrean pending_approval (tanpa kirim)."""
        clean_meta = self._text_only(meta or {})
        clean_meta.pop("memory", None)  # memori satu agen tidak boleh ikut
        entry = {
            "id": hashlib.sha256(f"{_now()}|{agent}|{text}".encode("utf-8")).hexdigest()[:12],
            "ts": _now(),
            "agent": agent,
            "channel": channel,
            "text": text,
            "meta": clean_meta,
            "status": "pending_approval",
        }
        items = self._load_queue()
        items.append(entry)
        self._save_queue(items)
        return {"ok": True, "queued": True, "status": "pending_approval", "id": entry["id"]}

    # --- kanal Bell (API resmi, teks saja, perlu persetujuan) ---
    def submit_bell(self, text: str, meta: dict | None = None) -> dict:
        result = self.submit_approval("bell", "official_api_text", text, meta)
        self.bell.remember("last_pending", result["id"])
        return result

    def list_pending(self) -> list:
        return [i for i in self._load_queue() if i.get("status") == "pending_approval"]

    def _set_status(self, entry_id: str, status: str) -> bool:
        items = self._load_queue()
        found = False
        for item in items:
            if item.get("id") == entry_id and item.get("status") == "pending_approval":
                item["status"] = status
                item["decided_at"] = _now()
                found = True
        if found:
            self._save_queue(items)
        return found

    def approve(self, entry_id: str) -> dict:
        items = self._load_queue()
        target = next((i for i in items if i.get("id") == entry_id), None)
        if target is None:
            return {"ok": False, "reason": "not_found"}
        if target.get("status") != "pending_approval":
            return {"ok": False, "reason": "not_pending", "status": target.get("status")}
        delivered = False
        if self._bell_transport is not None:
            try:
                delivered = bool(self._bell_transport.dispatch(self._text_only(target)))
            except Exception:
                delivered = False
        self._set_status(entry_id, "approved" if delivered else "approved_queued")
        return {"ok": True, "id": entry_id, "delivered": delivered}

    def reject(self, entry_id: str) -> dict:
        if self._set_status(entry_id, "rejected"):
            return {"ok": True, "id": entry_id, "status": "rejected"}
        return {"ok": False, "reason": "not_pending"}
