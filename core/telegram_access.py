"""Kontrol akses Telegram multi-site untuk Agent Oyyo.

Aturan:
- `chat_id` harus terdaftar di config/telegram_clients.json, atau ditolak.
- Role `owner` boleh lintas-site. Role `client` hanya site_id + allowed_cameras
  miliknya. Kamera di luar daftar = ditolak.
- Rate-limit ringan hanya untuk role `client` (default 10 pesan/jam).
- Semua keputusan gagal-tertutup: config rusak berarti tidak ada yang diizinkan.
- Modul ini tidak membuka jaringan.
"""

import datetime
import json
import os
from pathlib import Path

# --- env loader ---
import os as _os
def _load_env_file():
    try:
        from pathlib import Path as _Path
        for _env in (_Path(__file__).resolve().parent / ".env",
                     _Path(__file__).resolve().parent.parent / ".env"):
            if _env.exists():
                for _line in _env.read_text(encoding="utf-8").splitlines():
                    _line = _line.strip()
                    if not _line or _line.startswith("#") or "=" not in _line:
                        continue
                    _key, _value = _line.split("=", 1)
                    _key = _key.strip()
                    _value = _value.strip().strip('"').strip(chr(39))
                    if _key and _key not in _os.environ:
                        _os.environ[_key] = _value
    except Exception:
        pass
_load_env_file()

BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = BASE_DIR / "config" / "telegram_clients.json"
RATE_PATH = BASE_DIR / "logs" / "telegram_rate.json"
DEFAULT_LIMIT = 10
DEFAULT_TZ = "Asia/Makassar"
ROLES = ("owner", "client")


def _now() -> datetime.datetime:
    return datetime.datetime.now()


def _norm(chat_id) -> str:
    return str(chat_id).strip() if chat_id is not None else ""


def load_config(path: Path | None = None) -> dict:
    """Baca konfigurasi. Config rusak/hilang menghasilkan daftar kosong."""
    target = Path(path) if path else CONFIG_PATH
    try:
        data = json.loads(target.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {"clients": [], "timezone_default": DEFAULT_TZ,
                "rate_limit": {"messages_per_hour": DEFAULT_LIMIT, "apply_to": ["client"]}}
    if not isinstance(data, dict) or not isinstance(data.get("clients"), list):
        return {"clients": [], "timezone_default": DEFAULT_TZ,
                "rate_limit": {"messages_per_hour": DEFAULT_LIMIT, "apply_to": ["client"]}}
    return data


def resolve_chat_id(entry: dict, env: dict | None = None) -> str:
    """Ambil chat_id dari field literal atau env var. Kosong bila belum diisi."""
    source = env if isinstance(env, dict) else os.environ
    literal = _norm(entry.get("chat_id"))
    if literal:
        return literal
    name = _norm(entry.get("chat_id_env"))
    if not name:
        return ""
    return _norm(source.get(name, ""))


class TelegramAccess:
    """Resolusi chat_id, izin kamera, dan rate-limit."""

    def __init__(self, config: dict | None = None, env: dict | None = None,
                 rate_path: Path | None = None, now_fn=None) -> None:
        self.config = config if isinstance(config, dict) else load_config()
        self.env = env if isinstance(env, dict) else os.environ
        self.rate_path = Path(rate_path) if rate_path else RATE_PATH
        self.now_fn = now_fn or _now
        self.timezone_default = self.config.get("timezone_default") or DEFAULT_TZ
        limit_cfg = self.config.get("rate_limit") or {}
        self.limit = int(limit_cfg.get("messages_per_hour") or DEFAULT_LIMIT)
        self.limit_roles = tuple(limit_cfg.get("apply_to") or ["client"])

    # --- data ---
    def records(self) -> list[dict]:
        out = []
        for entry in self.config.get("clients") or []:
            if not isinstance(entry, dict):
                continue
            chat_id = resolve_chat_id(entry, self.env)
            if not chat_id:
                continue
            record = dict(entry)
            record["chat_id"] = chat_id
            record["role"] = _norm(entry.get("role")).lower()
            if record["role"] not in ROLES:
                continue
            record["site_id"] = _norm(entry.get("site_id"))
            record["client_name"] = _norm(entry.get("client_name") or "Klien")
            record["allowed_cameras"] = tuple(
                str(c) for c in (entry.get("allowed_cameras") or []))
            record["timezone"] = _norm(entry.get("timezone") or self.timezone_default)
            record["all_sites"] = bool(entry.get("all_sites")) or record["role"] == "owner"
            out.append(record)
        return out

    def client_chat_ids(self) -> list[str]:
        return [r["chat_id"] for r in self.records() if r["role"] == "client"]

    def owner_chat_ids(self) -> list[str]:
        return [r["chat_id"] for r in self.records() if r["role"] == "owner"]

    def resolve(self, chat_id) -> dict | None:
        target = _norm(chat_id)
        for record in self.records():
            if record["chat_id"] == target:
                return record
        return None

    # --- izin ---
    def authorize(self, chat_id, action: str = "chat") -> dict:
        record = self.resolve(chat_id)
        if record is None:
            return {"ok": False, "reason": "CHAT_UNKNOWN", "chat_id": _norm(chat_id)}
        result = {"ok": True, "reason": "ALLOWED", "role": record["role"],
                  "site_id": record["site_id"], "client_name": record["client_name"],
                  "cameras": list(record["allowed_cameras"]),
                  "all_sites": record["all_sites"], "timezone": record["timezone"],
                  "chat_id": record["chat_id"]}
        if action in ("media", "privacy", "delete") and not result["cameras"]:
            result.update(ok=False, reason="NO_CAMERA_ACCESS")
        return result

    def camera_allowed(self, chat_id, camera: str) -> bool:
        record = self.resolve(chat_id)
        if record is None:
            return False
        return str(camera) in record["allowed_cameras"]

    def is_owner(self, chat_id) -> bool:
        record = self.resolve(chat_id)
        return bool(record and record["role"] == "owner")

    # --- rate limit ---
    def _load_rate(self) -> dict:
        try:
            data = json.loads(self.rate_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _save_rate(self, data: dict) -> None:
        self.rate_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.rate_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.rate_path)

    def check_rate(self, chat_id) -> dict:
        record = self.resolve(chat_id)
        if record is None:
            return {"ok": False, "reason": "CHAT_UNKNOWN"}
        if record["role"] not in self.limit_roles:
            return {"ok": True, "reason": "NOT_LIMITED", "remaining": None}
        now = self.now_fn()
        cutoff = now - datetime.timedelta(hours=1)
        data = self._load_rate()
        stamps = []
        for raw in data.get(record["chat_id"], []):
            try:
                moment = datetime.datetime.fromisoformat(str(raw))
            except ValueError:
                continue
            if moment > cutoff:
                stamps.append(moment)
        remaining = self.limit - len(stamps)
        if remaining <= 0:
            return {"ok": False, "reason": "RATE_LIMITED", "remaining": 0,
                    "limit": self.limit}
        return {"ok": True, "reason": "UNDER_LIMIT", "remaining": remaining,
                "limit": self.limit}

    def note_message(self, chat_id) -> dict:
        record = self.resolve(chat_id)
        if record is None:
            return {"ok": False, "reason": "CHAT_UNKNOWN"}
        now = self.now_fn()
        cutoff = now - datetime.timedelta(hours=1)
        data = self._load_rate()
        stamps = []
        for raw in data.get(record["chat_id"], []):
            try:
                moment = datetime.datetime.fromisoformat(str(raw))
            except ValueError:
                continue
            if moment > cutoff:
                stamps.append(moment)
        stamps.append(now)
        data[record["chat_id"]] = [s.isoformat(timespec="seconds") for s in stamps]
        self._save_rate(data)
        return {"ok": True, "count": len(stamps), "limit": self.limit}
