"""Pengiriman laporan ke klien via Telegram.

Aturan:
- Fail-closed. Tanpa kanal aktif, opt-in, izin eksplisit, atau kredensial,
  tidak ada pengiriman.
- Kredensial dibaca dari env: TELEGRAM_BOT_TOKEN dan TELEGRAM_CLIENT_CHAT_ID.
  Nilai tidak pernah dicetak atau ditulis ke log.
- Modul ini tidak mengubah config dan tidak menyimpan kredensial.

Catatan: Modul ini memanggil API Telegram (jaringan). Hanya jalankan bila
pengguna menyetujui pengiriman.
"""

import datetime
import json
import os
import urllib.error
import urllib.request
from pathlib import Path

from core import report_policy

TELEGRAM_API = "https://api.telegram.org/bot{token}/sendMessage"
TELEGRAM_DELETE_API = "https://api.telegram.org/bot{token}/deleteMessage"

BASE_DIR = Path(__file__).resolve().parent
MESSAGE_STORE = BASE_DIR / "logs" / "telegram_messages.json"


def _token() -> str | None:
    value = os.environ.get("TELEGRAM_BOT_TOKEN")
    return value.strip() if isinstance(value, str) and value.strip() else None


def _chat_id() -> str | None:
    value = os.environ.get("TELEGRAM_CLIENT_CHAT_ID")
    return value.strip() if isinstance(value, str) and value.strip() else None


def check_ready(approved: bool, policy=None) -> dict:
    """Periksa kesiapan tanpa mengirim."""
    delivery = report_policy.check_delivery("telegram", approved=approved, policy=policy)
    if not delivery["ok"]:
        return delivery
    if _token() is None:
        return {"ok": False, "reason": "TOKEN_MISSING"}
    if _chat_id() is None:
        return {"ok": False, "reason": "CHAT_ID_MISSING"}
    return {"ok": True, "reason": "READY"}


def send_text(text: str, approved: bool, policy=None) -> dict:
    """Kirim teks ke Telegram. Mengembalikan status tanpa nilai kredensial."""
    ready = check_ready(approved, policy=policy)
    if not ready["ok"]:
        return {"ok": False, "reason": ready["reason"], "sent": False}

    token = _token()
    chat_id = _chat_id()
    url = TELEGRAM_API.format(token=token)
    payload = {"chat_id": chat_id, "text": text}
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json"}, method="POST")

    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            status = response.status
            body = response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        return {"ok": False, "reason": "HTTP_ERROR", "status": exc.code, "sent": False}
    except (urllib.error.URLError, OSError):
        return {"ok": False, "reason": "NETWORK_ERROR", "sent": False}

    try:
        parsed = json.loads(body)
    except json.JSONDecodeError:
        return {"ok": False, "reason": "BAD_RESPONSE", "status": status, "sent": False}

    if isinstance(parsed, dict) and parsed.get("ok") is True:
        result = parsed.get("result")
        message_id = result.get("message_id") if isinstance(result, dict) else None
        out = {"ok": True, "reason": "SENT", "status": status, "sent": True}
        if isinstance(message_id, int) and not isinstance(message_id, bool):
            out["message_id"] = message_id
        return out
    return {"ok": False, "reason": "API_REJECTED", "status": status, "sent": False}


def delete_message(message_id, approved=False, policy=None) -> dict:
    """Hapus pesan lama dari Telegram. Fail-closed."""
    ready = check_ready(approved, policy)
    if not ready["ok"]:
        return {"ok": False, "reason": ready["reason"], "deleted": False}
    if isinstance(message_id, bool) or not isinstance(message_id, int):
        return {"ok": False, "reason": "MESSAGE_ID_INVALID", "deleted": False}
    token = _token()
    chat_id = _chat_id()
    url = TELEGRAM_DELETE_API.format(token=token)
    payload = {"chat_id": chat_id, "message_id": message_id}
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            status = response.status
            body = response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        return {"ok": False, "reason": "HTTP_ERROR", "status": exc.code, "deleted": False}
    except (urllib.error.URLError, OSError):
        return {"ok": False, "reason": "NETWORK_ERROR", "deleted": False}
    try:
        parsed = json.loads(body)
    except json.JSONDecodeError:
        return {"ok": False, "reason": "BAD_RESPONSE", "status": status, "deleted": False}
    if isinstance(parsed, dict) and parsed.get("ok") is True:
        return {"ok": True, "reason": "DELETED", "status": status, "deleted": True}
    return {"ok": False, "reason": "API_REJECTED", "status": status, "deleted": False}


def _store_path(path=None):
    return Path(path) if path is not None else MESSAGE_STORE


def load_sent_messages(path=None):
    """Baca daftar ID pesan Telegram yang tersimpan. Fail-closed ke daftar kosong."""
    target = _store_path(path)
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    out = []
    for item in data:
        if not isinstance(item, dict):
            continue
        message_id = item.get("message_id")
        if isinstance(message_id, bool) or not isinstance(message_id, int):
            continue
        out.append(item)
    return out


def _save_sent_messages(items, path=None):
    target = _store_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")


def record_sent_message(message_id, kind=None, sent_at=None, path=None):
    """Simpan ID pesan terkirim untuk retensi. Tidak mengirim jaringan."""
    if isinstance(message_id, bool) or not isinstance(message_id, int):
        return False
    if kind is not None and not isinstance(kind, str):
        return False
    items = load_sent_messages(path)
    if any(item.get("message_id") == message_id for item in items):
        return True
    if sent_at is None:
        sent_at = datetime.datetime.now().isoformat(timespec="seconds")
    elif not isinstance(sent_at, str) or not sent_at.strip():
        return False
    items.append({"message_id": message_id, "kind": kind, "sent_at": sent_at.strip()})
    _save_sent_messages(items, path)
    return True


def _parse_sent_at(value):
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return datetime.datetime.fromisoformat(value.strip())
    except ValueError:
        return None


def cleanup_old_messages(days=7, approved=False, policy=None, now=None, path=None):
    """Hapus pesan Telegram yang usianya lebih dari days hari. Fail-closed."""
    if isinstance(days, bool) or not isinstance(days, int) or days < 1:
        return {"ok": False, "reason": "DAYS_INVALID", "deleted": 0}
    if now is None:
        now = datetime.datetime.now()
    if not isinstance(now, datetime.datetime):
        return {"ok": False, "reason": "NOW_INVALID", "deleted": 0}

    items = load_sent_messages(path)
    cutoff = now - datetime.timedelta(days=days)
    kept = []
    deleted = 0
    for item in items:
        sent_at = _parse_sent_at(item.get("sent_at"))
        if sent_at is None or sent_at > cutoff:
            kept.append(item)
            continue
        result = delete_message(item["message_id"], approved=approved, policy=policy)
        if result.get("deleted") is True:
            deleted += 1
        else:
            # Simpan ulang bila gagal, agar bisa dicoba lagi nanti.
            kept.append(item)
    _save_sent_messages(kept, path)
    return {"ok": True, "reason": "CLEANUP_DONE", "checked": len(items),
            "deleted": deleted, "kept": len(kept)}
