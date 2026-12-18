"""Quota guard Owner vs Klien untuk Agent Oyyo (EBO CortexCam).

Aturan:
- Owner (env `OWNER_TELEGRAM_IDS`, default 9176514333, pisah koma): tanpa batas
  dan boleh memakai Claude Haiku API (Tier 1).
- Klien: kuota obrolan bebas harian (env `CLIENT_DAILY_FREE_CHAT`, default 8),
  reset otomatis 00:00 WITA (Asia/Makassar). Klien TIDAK boleh memakai Haiku API;
  routing klien mulai dari Groq.
- Penyimpanan: logs/qa_quota_guard.json -> {chat_id: {"day": "YYYY-MM-DD", "used": n}}.
  Hanya angka, tanpa isi pesan dan tanpa kredensial.

Modul ini tanpa jaringan dan aman diimpor di mana saja.
"""

import datetime
import json
import os
from pathlib import Path

try:
    from zoneinfo import ZoneInfo
    WITA = ZoneInfo("Asia/Makassar")
except Exception:  # noqa: BLE001
    WITA = datetime.timezone(datetime.timedelta(hours=8))

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_PATH = BASE_DIR / "logs" / "qa_quota_guard.json"
DEFAULT_OWNER_IDS = "9176514333"
DEFAULT_CLIENT_LIMIT = 8


def _norm(chat_id) -> str:
    return str(chat_id).strip() if chat_id is not None else ""


def owner_ids(env=None) -> frozenset:
    """Daftar Owner dari OWNER_TELEGRAM_IDS (+ TELEGRAM_OWNER_CHAT_ID bila ada)."""
    src = env if isinstance(env, dict) else os.environ
    raw = (src.get("OWNER_TELEGRAM_IDS") or DEFAULT_OWNER_IDS)
    ids = {part.strip() for part in str(raw).replace(";", ",").split(",") if part.strip()}
    extra = str(src.get("TELEGRAM_OWNER_CHAT_ID") or "").strip()
    if extra:
        ids.add(extra)
    return frozenset(ids)


def is_owner(chat_id, env=None) -> bool:
    key = _norm(chat_id)
    return bool(key) and key in owner_ids(env)


def allow_haiku(chat_id=None, owner_mode: bool = False, env=None) -> bool:
    """Haiku API hanya untuk Owner. Klien selalu False."""
    if chat_id is not None and _norm(chat_id):
        return is_owner(chat_id, env)
    return bool(owner_mode)


def wita_today(now: datetime.datetime | None = None) -> str:
    moment = now or datetime.datetime.now(WITA)
    if moment.tzinfo is None:
        # Jam lokal Mini PC (Bali) dianggap WITA.
        moment = moment.replace(tzinfo=WITA)
    return moment.astimezone(WITA).date().isoformat()


class QuotaGuard:
    def __init__(self, path=None, limit: int | None = None, now_fn=None, env=None) -> None:
        self.env = env if isinstance(env, dict) else os.environ
        self.path = Path(path) if path else DEFAULT_PATH
        if limit is None:
            try:
                limit = int(self.env.get("CLIENT_DAILY_FREE_CHAT") or DEFAULT_CLIENT_LIMIT)
            except ValueError:
                limit = DEFAULT_CLIENT_LIMIT
        self.limit = int(limit)
        self.now_fn = now_fn or (lambda: datetime.datetime.now(WITA))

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
        entry = self._load().get(_norm(chat_id)) or {}
        if not isinstance(entry, dict) or entry.get("day") != wita_today(self.now_fn()):
            return 0  # hari baru (lewat 00:00 WITA) = reset
        try:
            return int(entry.get("used") or 0)
        except (TypeError, ValueError):
            return 0

    def check(self, chat_id) -> dict:
        if is_owner(chat_id, self.env):
            return {"ok": True, "reason": "OWNER_UNLIMITED", "used": 0,
                    "limit": None, "remaining": None, "haiku": True}
        used = self.used(chat_id)
        remaining = self.limit - used
        if remaining <= 0:
            return {"ok": False, "reason": "QUOTA_EXHAUSTED", "used": used,
                    "limit": self.limit, "remaining": 0, "haiku": False,
                    "reset": "00:00 WITA"}
        return {"ok": True, "reason": "UNDER_QUOTA", "used": used, "limit": self.limit,
                "remaining": remaining, "haiku": False, "reset": "00:00 WITA"}

    def note(self, chat_id) -> dict:
        if is_owner(chat_id, self.env):
            return {"ok": True, "used": 0, "limit": None}
        data = self._load()
        key = _norm(chat_id)
        used = self.used(chat_id) + 1
        data[key] = {"day": wita_today(self.now_fn()), "used": used}
        self._save(data)
        return {"ok": True, "used": used, "limit": self.limit}

    def reset(self, chat_id) -> dict:
        data = self._load()
        data.pop(_norm(chat_id), None)
        self._save(data)
        return {"ok": True, "used": 0, "limit": self.limit}


def check_quota(chat_id, path=None, limit=None) -> dict:
    return QuotaGuard(path=path, limit=limit).check(chat_id)


def note_quota(chat_id, path=None, limit=None) -> dict:
    return QuotaGuard(path=path, limit=limit).note(chat_id)


def reset_quota(chat_id, path=None, limit=None) -> dict:
    return QuotaGuard(path=path, limit=limit).reset(chat_id)


def _self_test() -> int:
    import tempfile
    tmp = Path(tempfile.mkdtemp()) / "q.json"
    env = {"OWNER_TELEGRAM_IDS": "9176514333"}
    day1 = datetime.datetime(2026, 12, 18, 23, 59, tzinfo=WITA)
    day2 = datetime.datetime(2026, 12, 19, 0, 0, tzinfo=WITA)
    clock = {"now": day1}
    guard = QuotaGuard(path=tmp, limit=2, now_fn=lambda: clock["now"], env=env)
    checks = []
    checks.append(("owner unlimited", guard.check("9176514333")["ok"]))
    checks.append(("owner boleh haiku", allow_haiku("9176514333", env=env)))
    checks.append(("klien tidak boleh haiku", not allow_haiku("555", env=env)))
    guard.note("555")
    guard.note("555")
    checks.append(("klien habis 2/2", not guard.check("555")["ok"]))
    clock["now"] = day2
    checks.append(("reset 00:00 WITA", guard.check("555")["ok"] and guard.used("555") == 0))
    ok = all(v for _, v in checks)
    for name, value in checks:
        print(("PASS " if value else "FAIL ") + name)
    print("RINGKASAN: {}/{} lulus".format(sum(1 for _, v in checks if v), len(checks)))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(_self_test())
