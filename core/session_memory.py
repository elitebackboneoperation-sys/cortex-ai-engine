"""Memori sesi ringan untuk chat interaktif Agent Oyyo.

Tujuan: Agent Oyyo ingat 10 turn terakhir per percakapan tanpa memuat seluruh
riwayat repo. Berbeda dari core/context_store.py (konteks global antar-agen),
modul ini memisahkan memori per session_id.

Aturan:
- Satu berkas JSONL per sesi: logs/sessions/<session_id>.jsonl
- Prompt hanya memakai 10 turn terakhir (MAX_TURNS).
- Berkas di disk dipangkas ke MAX_STORED baris terakhir (tulis atomik).
- Semua teks diredaksi lewat core.log_format.redact lalu dipotong MAX_TEXT.
- Nama sesi tidak sah diganti "default" (fail-closed: tidak menebak path).
- Tanpa jaringan. Baris rusak dilewati dan dihitung, bukan dihentikan.
"""

import datetime
import json
import os
import re
from pathlib import Path

from core.log_format import clean, redact

BASE_DIR = Path(__file__).resolve().parent.parent
SESSION_DIR = BASE_DIR / "logs" / "sessions"

MAX_TURNS = 10
MAX_STORED = 200
MAX_TEXT = 400
MAX_CONTEXT_CHARS = 600
DEFAULT_SESSION = "default"
ROLES = frozenset({"user", "assistant", "system"})
_SESSION_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_SKIP_KEYS = frozenset({"token", "secret", "password", "api_key", "authkey"})


def _now() -> str:
    return datetime.datetime.now().isoformat(timespec="seconds")


def safe_session_id(session_id) -> str:
    """Kembalikan session_id yang aman dipakai sebagai nama berkas."""
    if not isinstance(session_id, str):
        return DEFAULT_SESSION
    value = session_id.strip().lower()
    return value if _SESSION_RE.match(value) else DEFAULT_SESSION


def session_path(session_id, base_dir: Path | None = None) -> Path:
    root = Path(base_dir) if base_dir else SESSION_DIR
    return root / f"{safe_session_id(session_id)}.jsonl"


def _sanitize_meta(meta) -> dict:
    if not isinstance(meta, dict):
        return {}
    out = {}
    for key, value in meta.items():
        name = clean(key, 24).lower()
        if name in _SKIP_KEYS or "token" in name or "secret" in name or "password" in name:
            out[name] = "***"
        elif isinstance(value, (int, float, bool)) or value is None:
            out[name] = value
        else:
            out[name] = clean(value, 80)
    return out


def load_turns(session_id, limit: int = MAX_TURNS, base_dir: Path | None = None) -> list[dict]:
    """Baca turn sesi. Baris rusak dilewati. Kembalikan paling banyak `limit`."""
    path = session_path(session_id, base_dir)
    if not path.exists():
        return []
    turns: list[dict] = []
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return []
    for line in raw.splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and obj.get("role") in ROLES:
            turns.append(obj)
    if limit and limit > 0:
        return turns[-limit:]
    return turns


def append_turn(session_id, role: str, text: str, meta: dict | None = None,
                base_dir: Path | None = None, max_stored: int = MAX_STORED) -> dict:
    """Tambah satu turn ke memori sesi. Kembalikan entri yang disimpan."""
    if role not in ROLES:
        raise ValueError("ROLE_INVALID")
    path = session_path(session_id, base_dir)
    entry = {
        "ts": _now(),
        "role": role,
        "text": clean(redact(str(text or "")), MAX_TEXT),
    }
    clean_meta = _sanitize_meta(meta)
    if clean_meta:
        entry["meta"] = clean_meta

    lines = []
    if path.exists():
        try:
            lines = [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
        except OSError:
            lines = []
    lines.append(json.dumps(entry, ensure_ascii=False))
    if len(lines) > max_stored:
        lines = lines[-max_stored:]

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text("".join(ln + "\n" for ln in lines), encoding="utf-8")
    os.replace(tmp, path)
    return entry


def build_context(session_id, limit: int = MAX_TURNS, max_chars: int = MAX_CONTEXT_CHARS,
                  base_dir: Path | None = None) -> str:
    """Teks ringkas turn terakhir untuk disuntikkan ke prompt model."""
    turns = load_turns(session_id, limit=limit, base_dir=base_dir)
    if not turns:
        return "(belum ada riwayat)"
    lines = []
    for turn in turns:
        who = "Owner" if turn.get("role") == "user" else "Oyyo"
        lines.append(f"{who}: {clean(turn.get('text', '-'), 160)}")
    text = "\n".join(lines)
    if len(text) > max_chars:
        text = "…" + text[-max_chars:]
    return text


def clear_session(session_id, base_dir: Path | None = None) -> bool:
    """Hapus berkas sesi. True bila ada yang dihapus."""
    path = session_path(session_id, base_dir)
    try:
        path.unlink()
        return True
    except FileNotFoundError:
        return False
