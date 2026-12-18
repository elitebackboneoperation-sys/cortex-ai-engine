"""Kuota obrolan bebas (off-topic) untuk klien Telegram.

Klien mendapat maksimal 8 kali pertanyaan di luar topik layanan inti EBO.
Pada pesan ke-9 dan seterusnya, jawaban bebas ditahan dan klien diinformasikan
bahwa kuota habis dan perlu izin Owner.

Penyimpanan: berkas JSON di logs/offtopic_quota.json (per chat_id).
"""

import datetime
import json
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_PATH = BASE_DIR / "logs" / "offtopic_quota.json"
DEFAULT_LIMIT = 8


def _norm(chat_id) -> str:
    return str(chat_id).strip() if chat_id is not None else ""


class OffTopicQuota:
    def __init__(self, path=None, limit: int = DEFAULT_LIMIT, now_fn=None) -> None:
        self.path = Path(path) if path else DEFAULT_PATH
        self.limit = int(limit)
        self.now_fn = now_fn or (lambda: datetime.datetime.now())

    def _load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _save(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.path)

    def used(self, chat_id) -> int:
        data = self._load()
        stamps = data.get(_norm(chat_id), [])
        return len(stamps) if isinstance(stamps, list) else 0

    def check(self, chat_id) -> dict:
        used = self.used(chat_id)
        remaining = self.limit - used
        if remaining <= 0:
            return {"ok": False, "reason": "QUOTA_EXHAUSTED", "used": used,
                    "limit": self.limit, "remaining": 0}
        return {"ok": True, "reason": "UNDER_QUOTA", "used": used,
                "limit": self.limit, "remaining": remaining}

    def note(self, chat_id) -> dict:
        data = self._load()
        key = _norm(chat_id)
        stamps = data.get(key, [])
        if not isinstance(stamps, list):
            stamps = []
        stamps.append(self.now_fn().isoformat(timespec="seconds"))
        data[key] = stamps
        self._save(data)
        return {"ok": True, "used": len(stamps), "limit": self.limit}

    def reset(self, chat_id) -> dict:
        data = self._load()
        data.pop(_norm(chat_id), None)
        self._save(data)
        return {"ok": True, "used": 0, "limit": self.limit}


def check_quota(chat_id, path=None, limit: int = DEFAULT_LIMIT) -> dict:
    return OffTopicQuota(path=path, limit=limit).check(chat_id)


def note_quota(chat_id, path=None, limit: int = DEFAULT_LIMIT) -> dict:
    return OffTopicQuota(path=path, limit=limit).note(chat_id)


def reset_quota(chat_id, path=None, limit: int = DEFAULT_LIMIT) -> dict:
    return OffTopicQuota(path=path, limit=limit).reset(chat_id)
