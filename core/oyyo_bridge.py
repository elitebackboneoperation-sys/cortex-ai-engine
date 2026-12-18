"""Jembatan dua arah Owner Telegram <-> Buffy CLI.

Eksklusif untuk Owner (chat_id 9176514333). Klien tidak boleh mengakses.

- write_request: catat instruksi Owner terstruktur ke inbox/owner_telegram_requests.jsonl
  dan ringkasan tugas aktif ke inbox/telegram_bridge_task.md.
- read_latest_result: baca outbox/latest_result.md dan kembalikan teksnya.
- is_bridge_request: deteksi pesan yang merupakan instruksi/perubahan sistem.
- is_result_query: deteksi pesan yang menanyakan progres/hasil Buffy.
"""

import datetime
import json
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
BRIDGE_DIR = BASE_DIR / "buffy-bridge"
INBOX_DIR = BRIDGE_DIR / "inbox"
OUTBOX_DIR = BRIDGE_DIR / "outbox"
REQUESTS_PATH = INBOX_DIR / "owner_telegram_requests.jsonl"
TASK_PATH = INBOX_DIR / "telegram_bridge_task.md"
CLIENT_SERVICE_REQUESTS_PATH = INBOX_DIR / "client_service_requests.jsonl"
LATEST_RESULT_PATH = OUTBOX_DIR / "latest_result.md"

BRIDGE_REQUEST_WORDS = (
    "sampaikan ke buffy", "ke buffy", "buffy", "perintah", "instruksi",
    "ubah sistem", "modifikasi", "revisi", "fitur", "laporan bug", "bug",
    "perbaiki", "tambahkan", "hapus fitur", "deploy", "commit", "update sistem",
    "arahan", "tugas", "eksekusi",
)
RESULT_QUERY_WORDS = (
    "cek laporan buffy", "laporan buffy", "hasil buffy", "hasil terakhir buffy",
    "progres buffy", "progress buffy", "apa hasil", "cek hasil", "status buffy",
    "laporan terakhir", "hasil terakhir",
)


def _ensure_dirs() -> None:
    INBOX_DIR.mkdir(parents=True, exist_ok=True)
    OUTBOX_DIR.mkdir(parents=True, exist_ok=True)


def is_bridge_request(text: str) -> bool:
    low = (text or "").lower()
    return any(w in low for w in BRIDGE_REQUEST_WORDS)


def is_result_query(text: str) -> bool:
    low = (text or "").lower()
    return any(w in low for w in RESULT_QUERY_WORDS)


def write_request(chat_id, text: str, owner_name: str = "Owner") -> dict:
    _ensure_dirs()
    entry = {
        "timestamp": datetime.datetime.now().isoformat(timespec="seconds"),
        "chat_id": str(chat_id),
        "owner": owner_name,
        "request": str(text or "").strip(),
    }
    with REQUESTS_PATH.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    TASK_PATH.write_text(
        "# Tugas dari Owner (Telegram)\n\n"
        f"- Waktu: {entry['timestamp']}\n"
        f"- Owner chat_id: {entry['chat_id']}\n"
        f"- Instruksi: {entry['request']}\n",
        encoding="utf-8",
    )
    return {"ok": True, "path": str(REQUESTS_PATH), "task_path": str(TASK_PATH)}


def write_client_service_request(chat_id, site_id: str, client_name: str = "Klien",
                                 request: str = "", service_type: str = "password_change") -> dict:
    """Catat permintaan layanan mandiri klien ke jembatan Buffy (tanpa approval Owner)."""
    _ensure_dirs()
    entry = {
        "timestamp": datetime.datetime.now().isoformat(timespec="seconds"),
        "chat_id": str(chat_id),
        "site_id": str(site_id or "").strip(),
        "client": str(client_name or "Klien").strip(),
        "service_type": str(service_type or "").strip(),
        "request": str(request or "").strip(),
        "status": "AUTO_QUEUED",
    }
    with CLIENT_SERVICE_REQUESTS_PATH.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    # Catat juga ke task markdown agar Buffy memproses.
    with TASK_PATH.open("a", encoding="utf-8") as fh:
        fh.write(
            "\n## Layanan klien (otomatis)\n"
            f"- Waktu: {entry['timestamp']}\n"
            f"- Chat ID: {entry['chat_id']}\n"
            f"- Site: {entry['site_id']}\n"
            f"- Klien: {entry['client']}\n"
            f"- Jenis: {entry['service_type']}\n"
            f"- Permintaan: {entry['request']}\n"
        )
    return {"ok": True, "path": str(CLIENT_SERVICE_REQUESTS_PATH),
            "task_path": str(TASK_PATH)}


def read_latest_result(path: Path | None = None) -> str:
    target = Path(path) if path else LATEST_RESULT_PATH
    try:
        return target.read_text(encoding="utf-8")
    except OSError:
        return ""


def summarize_result(text: str, max_chars: int = 1500) -> str:
    text = (text or "").strip()
    if not text:
        return "Belum ada laporan hasil dari Buffy."
    if len(text) <= max_chars:
        return text
    return text[:max_chars] + "\n...(dipotong)"
