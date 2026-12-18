"""Client memory Agent Oyyo (Markdown, APPEND-ONLY) + daftar opportunity untuk Owner.

Files:
- memory/clients/<chat_id>_<nama>.md : catatan profil & riwayat (hanya ditambah).
- memory/oyyo_opportunities.md : catatan opportunity (hanya ditambah, baris terakhir menang).
- logs/oyyo_clients_state.json : timestamp interaksi terakhir & nama klien.

Aturan: DILARANG menghapus, mengosongkan, atau menimpa catatan yang sudah ada.
Semua fungsi tahan galat: kegagalan tulis memory tidak mengganggu balasan bot.
"""

import datetime
import json
import re
import threading
from pathlib import Path

from core.oyyo_security import append_only_append

BASE_DIR = Path(__file__).resolve().parent.parent
MEMORY_DIR = BASE_DIR / "memory"
CLIENTS_DIR = MEMORY_DIR / "clients"
OPPS_PATH = MEMORY_DIR / "oyyo_opportunities.md"
STATE_PATH = BASE_DIR / "logs" / "oyyo_clients_state.json"
WITA = datetime.timezone(datetime.timedelta(hours=8))
_LOCK = threading.Lock()

STATUSES = ("Baru", "Sedang Di-follow-up", "Tertarik", "Selesai")

_NEED_KEYWORDS = {
    "CCTV": ("cctv", "kamera", "camera", "pantau", "pemantauan", "monitoring"),
    "Jaringan": ("jaringan", "network", "wifi", "router", "lan", "internet", "kabel"),
    "Instalasi": ("instal", "pasang", "pemasangan", "setting", "konfigurasi"),
    "Deteksi api/air": ("kebakaran", "api", "banjir", "ketinggian air", "water"),
    "CortexCam AI": ("cortexcam", "cortex cam", "cortexcam ai", "demo", "harga",
                     "penawaran", "biaya", "paket"),
}


def _now() -> datetime.datetime:
    return datetime.datetime.now(WITA)


def _slug(name: str) -> str:
    clean = re.sub(r"[^A-Za-z0-9]+", "-", str(name or "").strip()).strip("-")
    return (clean or "klien")[:40]


def _load_state() -> dict:
    try:
        data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_state(data: dict) -> None:
    try:
        STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = STATE_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(STATE_PATH)
    except OSError:
        pass


def client_path(chat_id, name: str = "klien") -> Path:
    return CLIENTS_DIR / f"{str(chat_id)}_{_slug(name)}.md"


def _find_existing(chat_id) -> Path | None:
    try:
        matches = sorted(CLIENTS_DIR.glob(f"{str(chat_id)}_*.md"))
        return matches[0] if matches else None
    except OSError:
        return None


def _detect_needs(text: str) -> list[str]:
    low = str(text or "").lower()
    found = []
    for label, keys in _NEED_KEYWORDS.items():
        if any(k in low for k in keys):
            found.append(label)
    return found


def _read_opps() -> list[dict]:
    """Baca catatan opportunity append-only: baris terakhir per chat_id menang."""
    by_id: dict[str, dict] = {}
    order: list[str] = []
    try:
        for line in OPPS_PATH.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line.startswith("|") or line.startswith("|---") or "chat_id" in line:
                continue
            cells = [c.strip() for c in line.strip("|").split("|")]
            if len(cells) < 5:
                continue
            row = {"chat_id": cells[0], "name": cells[1], "needs": cells[2],
                   "status": cells[3], "last": cells[4]}
            if row["chat_id"] not in by_id:
                order.append(row["chat_id"])
            by_id[row["chat_id"]] = row
    except OSError:
        return []
    return [by_id[cid] for cid in order]


def _append_opp_row(row: dict) -> None:
    """Tambah satu baris opportunity (append-only, tanpa menimpa baris lama)."""
    line = (f"| {row['chat_id']} | {row['name']} | {row['needs']} | "
            f"{row['status']} | {row['last']} |\n")
    try:
        if not OPPS_PATH.exists():
            append_only_append(OPPS_PATH, "\n".join([
                "# Oyyo Opportunities", "",
                "Catatan append-only; baris terakhir per chat_id adalah status terbaru.", "",
                "| chat_id | nama | kebutuhan | status | terakhir |",
                "|---|---|---|---|---|", "",
            ]))
        append_only_append(OPPS_PATH, line)
    except OSError:
        pass


def upsert_opportunity(chat_id, name: str = "klien", needs: list[str] | None = None,
                       status: str | None = None, now: datetime.datetime | None = None) -> dict:
    """Catat/perbarui satu opportunity. Status lama dipertahankan bila status None."""
    moment = now or _now()
    stamp = moment.strftime("%Y-%m-%d %H:%M WITA")
    with _LOCK:
        rows = _read_opps()
        row = next((r for r in rows if r["chat_id"] == str(chat_id)), None)
        if row is None:
            row = {"chat_id": str(chat_id), "name": name, "needs": "",
                   "status": "Baru", "last": stamp}
            rows.append(row)
        if name and name != "klien":
            row["name"] = name
        if needs:
            current = [n.strip() for n in row["needs"].split(",") if n.strip()]
            for n in needs:
                if n not in current:
                    current.append(n)
            row["needs"] = ", ".join(current)
        if status in STATUSES:
            row["status"] = status
        row["last"] = stamp
        _append_opp_row(row)
    return row


def _render_client(row: dict, history: list[str], extra: dict) -> str:
    lines = [
        f"# Client Memory — {row['name']} ({row['chat_id']})",
        "",
        "## Profil",
        f"- Nama: {row['name']}",
        f"- Chat ID: {row['chat_id']}",
        f"- Bahasa: {extra.get('language', 'id')}",
        f"- Mode: {extra.get('mode', 'text')}",
        f"- Interaksi terakhir: {row['last']}",
        "",
        "## Kebutuhan proyek",
        f"- {row['needs'] or 'Belum terdeteksi'}",
        "",
        "## Status opportunity",
        f"- {row['status']}",
        "",
        "## Riwayat interaksi",
    ]
    lines.extend(f"- {h}" for h in history[-30:])
    lines.append("")
    return "\n".join(lines)


def _append_history(path: Path, line: str) -> list[str]:
    try:
        text = path.read_text(encoding="utf-8") if path.exists() else ""
    except OSError:
        text = ""
    history = [l[2:] for l in text.splitlines() if l.startswith("- ") and ": " in l]
    history.append(line)
    return history[-30:]


def record_interaction(chat_id, name: str = "klien", message: str = "", reply: str = "",
                       language: str = "id", mode: str = "text",
                       now: datetime.datetime | None = None) -> dict:
    """Simpan profil, kebutuhan, dan riwayat klien. Dipanggil di latar belakang."""
    moment = now or _now()
    stamp = moment.strftime("%Y-%m-%d %H:%M WITA")
    needs = _detect_needs(message)
    row = upsert_opportunity(chat_id, name=name or "klien", needs=needs, now=moment)
    with _LOCK:
        state = _load_state()
        entry = state.setdefault(str(chat_id), {})
        if name and name != "klien":
            entry["name"] = name
        entry["last_interaction"] = moment.isoformat(timespec="seconds")
        _save_state(state)
        existing = _find_existing(chat_id)
        path = existing or client_path(chat_id, row["name"])
        safe_msg = re.sub(r"\s+", " ", str(message or "")).strip()[:160]
        try:
            if not path.exists():
                append_only_append(path, "\n".join([
                    f"# Client Memory — {row['name']} ({row['chat_id']})", "",
                    "Catatan append-only: entri baru selalu ditambah di bawah, tidak menimpa entri lama.", "",
                ]))
            needs_text = ", ".join(needs) if needs else "-"
            block = "\n".join([
                f"## Catatan {stamp}",
                f"- Nama: {name or 'klien'}",
                f"- Chat ID: {row['chat_id']}",
                f"- Bahasa: {language}",
                f"- Mode: {mode}",
                f"- Kebutuhan: {needs_text}",
                f"- Status: {row['status']}",
                f"- Pesan: {safe_msg or '(tanpa teks)'}",
                "",
            ])
            append_only_append(path, block)
        except OSError:
            pass
    return {"ok": True, "path": str(path), "needs": needs, "status": row["status"]}


def mark_contacted(chat_id, name: str = "", now: datetime.datetime | None = None) -> None:
    """Perbarui timestamp interaksi terakhir (dipakai sapaan proaktif)."""
    moment = now or _now()
    with _LOCK:
        state = _load_state()
        entry = state.setdefault(str(chat_id), {})
        if name and name != "klien":
            entry["name"] = name
        entry["last_interaction"] = moment.isoformat(timespec="seconds")
        _save_state(state)


def get_state(chat_id) -> dict:
    with _LOCK:
        return dict(_load_state().get(str(chat_id)) or {})


def last_interaction(chat_id) -> datetime.datetime | None:
    raw = get_state(chat_id).get("last_interaction")
    if not raw:
        return None
    try:
        return datetime.datetime.fromisoformat(raw)
    except ValueError:
        return None


def read_client(chat_id) -> str:
    path = _find_existing(chat_id)
    if not path:
        return ""
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def read_leads(limit: int = 20) -> str:
    """Ringkasan opportunity untuk perintah /leads atau /memory (Owner)."""
    rows = _read_opps()
    if not rows:
        return "Belum ada catatan klien atau opportunity."
    lines = ["Daftar klien & opportunity Agent Oyyo:", ""]
    for row in rows[:limit]:
        lines.append(f"- {row['name']} ({row['chat_id']}) | {row['needs'] or '-'} | "
                     f"{row['status']} | terakhir {row['last']}")
    return "\n".join(lines)


def set_lead_status(chat_id, status: str, now: datetime.datetime | None = None) -> dict:
    if status not in STATUSES:
        return {"ok": False, "reason": "INVALID_STATUS"}
    row = upsert_opportunity(chat_id, status=status, now=now)
    return {"ok": True, "row": row}
