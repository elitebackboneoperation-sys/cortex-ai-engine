"""Format log standar Hermes: [STATUS] | [ACTIVE AGENT] | [SKILL] | [SUMMARY].

Aturan:
- Satu baris per kejadian. Tidak ada baris baru di dalam ringkasan.
- Status ditulis huruf besar. Status tak dikenal tetap dicatat (tidak dibuang),
  supaya tidak ada kejadian hilang diam-diam.
- Rahasia diredaksi sebelum ditulis: token, kredensial di URL, password, api key.
- Tidak melakukan jaringan, tidak membaca berkas.
"""

import re

from core.logging_utils import write_log

SEPARATOR = " | "

MAX_SUMMARY = 160
MAX_FIELD = 40
MODE_FIELD = 20

_SECRET_PATTERNS = (
    re.compile(r"tskey-[A-Za-z0-9_-]{6,}"),
    re.compile(r"\b[A-Fa-f0-9]{32,}\b"),
    re.compile(r"(?i)\b(?:password|passwd|pwd|token|secret|api[_-]?key)\s*[:=]\s*\S+"),
    re.compile(r"(?i)\b(?:password|passwd|pwd|token|secret|api[_-]?key)\s+di\s+\S+"),
    re.compile(r"://[^/\s:@]+:[^/\s@]+@"),
)

REDACTED = "***"


def redact(text: str) -> str:
    """Hapus pola rahasia dan ganti dengan ***."""
    out = str(text)
    for pat in _SECRET_PATTERNS:
        out = pat.sub(REDACTED, out)
    return out


def clean(text: object, max_len: int = MAX_FIELD) -> str:
    """Satu baris, tanpa pipa dan tanpa baris baru, dipotong sesuai batas."""
    s = redact(str(text if text is not None else ""))
    s = s.replace("\r", " ").replace("\n", " ").replace(SEPARATOR.strip(), "/")
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) > max_len:
        s = s[: max_len - 1] + "…"
    return s or "-"


def format_line(status: str, agent: str, skill: str, summary: str,
                mode: str | None = None) -> str:
    """Bentuk satu baris log standar.

    `mode` opsional menambah kolom [MODE: X] setelah nama agen. Tanpa mode,
    keluarannya tetap 4 kolom seperti sebelumnya (kompatibel pemanggil lama).
    """
    cols = [
        f"[{clean(status, MAX_FIELD).upper()}]",
        f"[{clean(agent)}]",
    ]
    if mode:
        cols.append(f"[MODE: {clean(mode, MODE_FIELD).upper()}]")
    cols.append(f"[{clean(skill)}]")
    cols.append(f"[{clean(summary, MAX_SUMMARY)}]")
    return SEPARATOR.join(cols)


def entry(status: str, agent: str, skill: str, summary: str, extra: dict | None = None,
          mode: str | None = None) -> dict:
    """Entri JSONL untuk write_log, sudah aman."""
    data = {
        "status": clean(status, MAX_FIELD).upper(),
        "agent": clean(agent),
        "skill": clean(skill),
        "summary": clean(summary, MAX_SUMMARY),
        "line": format_line(status, agent, skill, summary, mode=mode),
    }
    if mode:
        data["mode"] = clean(mode, MODE_FIELD).upper()
    if isinstance(extra, dict):
        for k, v in extra.items():
            key = clean(k, 24)
            data[key] = clean(v, MAX_SUMMARY) if isinstance(v, (str, int, float, bool)) else "-"
    return data


def write_status(status: str, agent: str, skill: str, summary: str,
                 log_name: str = "hermes", extra: dict | None = None,
                 mode: str | None = None) -> str:
    """Tulis satu baris standar ke logs/<log_name>.log. Kembalikan barisnya."""
    data = entry(status, agent, skill, summary, extra, mode=mode)
    write_log(log_name, data)
    return data["line"]


def parse_line(line: str) -> dict:
    """Baca kembali satu baris standar. Dipakai oleh uji dan alat diagnosa."""
    parts = [p.strip() for p in str(line).split(SEPARATOR.strip())]
    mode = ""
    if len(parts) == 5 and parts[2].startswith("[MODE:"):
        mode = parts[2][1:-1].split(":", 1)[1].strip()
        del parts[2]
    if len(parts) != 4 or not all(p.startswith("[") and p.endswith("]") for p in parts):
        return {}
    out = {
        "status": parts[0][1:-1],
        "agent": parts[1][1:-1],
        "skill": parts[2][1:-1],
        "summary": parts[3][1:-1],
    }
    if mode:
        out["mode"] = mode
    return out
