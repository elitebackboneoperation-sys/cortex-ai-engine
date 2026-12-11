"""Penyimpanan konteks terpusat Hermes (append-only JSONL).

Tujuan: saat model gagal dan failover ke tier lain, riwayat percakapan tidak
hilang. Semua agen membaca dari satu berkas ini, bukan dari memori masing-masing.

Aturan:
- Append-only. Tidak ada penghapusan atau penulisan ulang riwayat.
- Kunci sensitif dibuang, nilai rahasia diredaksi (lewat core.log_format.redact).
- Ringkasan per giliran dipotong agar hemat token.
- Tanpa jaringan, tanpa membaca berkas lain.

Berkas: logs/hermes_context.jsonl (bisa diarahkan lewat parameter path atau
variabel modul CONTEXT_PATH untuk pengujian).
"""

import datetime
import json
from pathlib import Path

from core.log_format import clean, redact

BASE_DIR = Path(__file__).resolve().parent.parent
CONTEXT_PATH = BASE_DIR / "logs" / "hermes_context.jsonl"

MAX_SUMMARY = 400
MAX_TURNS = 200
DENY_KEYS = frozenset({
    "password", "passwd", "pwd", "token", "secret", "api_key", "apikey",
    "authkey", "auth_key", "credential", "credentials", "private_key",
})


def _now() -> str:
    return datetime.datetime.now().isoformat(timespec="seconds")


def sanitize_turn(turn: dict) -> dict:
    """Buang kunci sensitif, redaksi nilai, batasi panjang."""
    if not isinstance(turn, dict):
        return {}
    out: dict = {}
    for key, value in turn.items():
        name = clean(key, 32).lower()
        if name in DENY_KEYS or "token" in name or "secret" in name or "password" in name:
            out[name] = "***"
            continue
        if isinstance(value, (int, float, bool)) or value is None:
            out[name] = value
        elif isinstance(value, (list, tuple)):
            out[name] = clean(", ".join(str(v) for v in value), MAX_SUMMARY)
        elif isinstance(value, dict):
            out[name] = {str(k): clean(v, 80) for k, v in value.items()}
        else:
            out[name] = clean(value, MAX_SUMMARY)
    return out


def record_turn(turn: dict, path: Path | None = None, max_turns: int = MAX_TURNS) -> dict:
    """Tambah satu giliran ke konteks. Kembalikan entri yang disimpan."""
    target = Path(path) if path else CONTEXT_PATH
    data = sanitize_turn(turn)
    data.setdefault("timestamp", _now())
    data.setdefault("agent", "agent osso")
    data.setdefault("tier", "-")
    data.setdefault("skill", "-")
    data.setdefault("role", "assistant")
    data["summary"] = clean(data.get("summary", "-"), MAX_SUMMARY)
    target.parent.mkdir(parents=True, exist_ok=True)
    turns = load_turns(target)
    if len(turns) >= max_turns:
        # Fail-closed: tolak, jangan potong riwayat diam-diam.
        raise ValueError("CONTEXT_FULL")
    with target.open("a", encoding="utf-8") as f:
        f.write(json.dumps(data, ensure_ascii=False) + "\n")
    return data


def load_turns(path: Path | None = None, limit: int | None = None) -> list[dict]:
    """Baca giliran dari konteks. Baris rusak dilewati."""
    target = Path(path) if path else CONTEXT_PATH
    if not target.exists():
        return []
    turns: list[dict] = []
    for line in target.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            turns.append(obj)
    if limit and limit > 0:
        return turns[-limit:]
    return turns


def context_snapshot(agent: str | None = None, limit: int = 5,
                     path: Path | None = None) -> dict:
    """Rekap konteks untuk failover antar-model.

    Keluaran hanya berisi ringkasan yang sudah diredaksi. Aman untuk dikirim ke
    tier berikutnya tanpa membawa rahasia.
    """
    turns = load_turns(path, limit=limit)
    if agent:
        filtered = [t for t in turns if str(t.get("agent", "")).lower() == agent.lower()]
        turns = filtered or turns
    lines = []
    for t in turns:
        lines.append(
            f"{t.get('role', 'assistant')}/{t.get('agent', '-')}/{t.get('tier', '-')}"
            f"/{t.get('skill', '-')}: {t.get('summary', '-')}"
        )
    return {
        "count": len(turns),
        "last_agent": turns[-1].get("agent") if turns else None,
        "last_status": turns[-1].get("status") if turns else None,
        "turns": turns,
        "summary": redact(" || ".join(lines)) if lines else "",
    }


def format_context(snapshot: dict, max_chars: int = 1200) -> str:
    """Teks ringkas untuk prompt model berikutnya."""
    if not isinstance(snapshot, dict) or not snapshot.get("summary"):
        return "(konteks kosong)"
    text = redact(str(snapshot["summary"]))
    if len(text) > max_chars:
        text = text[-max_chars:]
    return text
