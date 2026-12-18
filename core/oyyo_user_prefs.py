"""Preferensi pengguna Agent Oyyo per chat_id (bahasa & mode interaksi)."""

import json
import threading
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
STATE_PATH = BASE_DIR / "logs" / "oyyo_user_prefs.json"
DEFAULT_LANGUAGE = "id"
DEFAULT_MODE = "text"
VALID_LANGUAGES = ("id", "en")
VALID_MODES = ("voice", "text")
_LOCK = threading.Lock()


def _load(path: Path | None = None) -> dict:
    target = Path(path) if path else STATE_PATH
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(data: dict, path: Path | None = None) -> None:
    target = Path(path) if path else STATE_PATH
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


def get(chat_id, path: Path | None = None) -> dict:
    with _LOCK:
        data = _load(path)
    item = data.get(str(chat_id)) or {}
    language = item.get("language") if item.get("language") in VALID_LANGUAGES else DEFAULT_LANGUAGE
    mode = item.get("mode") if item.get("mode") in VALID_MODES else DEFAULT_MODE
    return {"chat_id": str(chat_id), "language": language, "mode": mode}


def set_language(chat_id, language: str, path: Path | None = None) -> dict:
    lang = language if language in VALID_LANGUAGES else DEFAULT_LANGUAGE
    with _LOCK:
        data = _load(path)
        item = data.setdefault(str(chat_id), {})
        item["language"] = lang
        _save(data, path)
    return get(chat_id, path)


def set_mode(chat_id, mode: str, path: Path | None = None) -> dict:
    value = mode if mode in VALID_MODES else DEFAULT_MODE
    with _LOCK:
        data = _load(path)
        item = data.setdefault(str(chat_id), {})
        item["mode"] = value
        _save(data, path)
    return get(chat_id, path)
