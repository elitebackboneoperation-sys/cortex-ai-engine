"""Blokir permintaan hapus rekaman dari klien.

Aturan bisnis EBO:
- Klien TIDAK BOLEH menghapus rekaman sendiri.
- Setiap permintaan langsung diblokir dengan status
  BLOCKED_NEEDS_OWNER_APPROVAL, dimasukkan ke antrean approval, dan memicu
  laporan urgent ke Owner.
- Owner membalas `approve`/`reject`. Persetujuan hanya mengubah status dan
  mencatat izin; modul ini TIDAK menghapus berkas apa pun karena repo belum
  punya API hapus rekaman.
- Semua kejadian dicatat ke logs/client_privacy_audit.jsonl.
"""

import datetime
import hashlib
import json
import os
import re
from pathlib import Path

import core.logging_utils as lu
from core.log_format import clean

BASE_DIR = Path(__file__).resolve().parent.parent
QUEUE_PATH = BASE_DIR / "logs" / "pending_approval.jsonl"
AUDIT_NAME = "client_privacy_audit"
STATUS_BLOCKED = "BLOCKED_NEEDS_OWNER_APPROVAL"

_DELETE_WORDS = ("hapus", "delete", "buang", "hilangkan", "bersihkan", "remove")
_RECORD_WORDS = ("rekaman", "rekam", "video", "klip", "arsip", "recording", "file")
_RANGE_RE = re.compile(r"(\d{1,2})[:.](\d{2})\s*(?:-|sampai|sd|hingga)\s*(\d{1,2})[:.](\d{2})")


def _now() -> datetime.datetime:
    return datetime.datetime.now()


def is_delete_request(text: str) -> bool:
    low = (text or "").lower()
    return any(w in low for w in _DELETE_WORDS) and any(w in low for w in _RECORD_WORDS)


def parse_range(text: str) -> str:
    """Ambil rentang waktu dari teks, misal 'jam 14:00-15:00'."""
    match = _RANGE_RE.search(text or "")
    if match:
        return f"{int(match.group(1)):02d}:{match.group(2)}-{int(match.group(3)):02d}:{match.group(4)}"
    single = re.search(r"(?:jam\s*)?(\d{1,2})[:.](\d{2})", text or "")
    if single:
        return f"{int(single.group(1)):02d}:{single.group(2)}"
    return "-"


def _load_queue(path: Path | None = None) -> list:
    target = Path(path) if path else QUEUE_PATH
    if not target.exists():
        return []
    items = []
    for line in target.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            items.append(obj)
    return items


def _save_queue(items: list, path: Path | None = None) -> None:
    target = Path(path) if path else QUEUE_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".tmp")
    tmp.write_text("".join(json.dumps(i, ensure_ascii=False) + "\n" for i in items),
                   encoding="utf-8")
    os.replace(tmp, target)


def submit(chat_id: str, role: str, site_id: str, camera: str, text: str,
           alert_sender=None, queue_path: Path | None = None, now=None) -> dict:
    """Blokir permintaan hapus, antrekan, dan kirim laporan urgent ke Owner."""
    moment = now or _now()
    window = parse_range(text)
    entry_id = hashlib.sha256(f"{moment.isoformat()}|{chat_id}|{text}".encode("utf-8")).hexdigest()[:12]
    entry = {
        "id": entry_id,
        "ts": moment.isoformat(timespec="seconds"),
        "agent": "oyyo",
        "channel": "telegram",
        "text": clean(text, 240),
        "status": "pending_approval",
        "meta": {
            "intent": "recording_delete",
            "site_id": clean(site_id, 40),
            "chat_id": clean(chat_id, 32),
            "role": clean(role, 16),
            "camera": clean(camera, 40),
            "window": window,
            "needs": "explicit_owner_approval",
            "guard_status": STATUS_BLOCKED,
        },
    }
    items = _load_queue(queue_path)
    items.append(entry)
    _save_queue(items, queue_path)

    alert = (
        "[URGENT ALERT - RECORDING DELETE REQUEST]\n"
        f"Site       : {site_id or '-'}\n"
        f"Client     : {chat_id} ({role})\n"
        f"Camera     : {camera or '-'}\n"
        f"Rentang    : {window}\n"
        f"Alasan     : {clean(text, 200)}\n"
        f"Status     : {STATUS_BLOCKED}\n"
        f"ID antrean : {entry_id}\n"
        "Balas approve <ID> untuk mengizinkan admin menghapus, atau reject <ID> untuk menolak."
    )
    delivered = False
    if alert_sender is not None:
        try:
            result = alert_sender(alert)
            delivered = bool(isinstance(result, dict) and result.get("ok"))
        except Exception:  # noqa: BLE001
            delivered = False

    lu.write_log(AUDIT_NAME, {
        "event": "delete_request",
        "status": STATUS_BLOCKED,
        "entry_id": entry_id,
        "chat_id": clean(chat_id, 32),
        "role": clean(role, 16),
        "site_id": clean(site_id, 40),
        "camera": clean(camera, 40),
        "window": window,
        "alert_delivered": delivered,
    })
    reply = ("Mohon maaf, rekaman tidak bisa dihapus dari sisi Bapak/Ibu. "
             "Permintaan ini sudah saya teruskan ke pusat untuk otorisasi Owner. "
             f"Nomor permintaan: {entry_id}.")
    return {"ok": True, "status": STATUS_BLOCKED, "entry_id": entry_id,
            "alert_delivered": delivered, "reply": reply, "window": window}


def decide(entry_id: str, approve: bool, decider: str = "owner",
           queue_path: Path | None = None, now=None) -> dict:
    """Putuskan permintaan hapus. Tidak menghapus berkas apa pun."""
    moment = now or _now()
    items = _load_queue(queue_path)
    target = next((i for i in items if i.get("id") == entry_id), None)
    if target is None:
        return {"ok": False, "reason": "NOT_FOUND"}
    if str(target.get("status")) != "pending_approval":
        return {"ok": False, "reason": "NOT_PENDING", "status": target.get("status")}
    target["status"] = "approved_pending_admin" if approve else "rejected"
    target["decided_at"] = moment.isoformat(timespec="seconds")
    target["decided_by"] = clean(decider, 32)
    _save_queue(items, queue_path)
    lu.write_log(AUDIT_NAME, {
        "event": "delete_decision",
        "entry_id": entry_id,
        "status": target["status"],
        "decided_by": clean(decider, 32),
        "deleted": False,
    })
    reply = ("Permintaan disetujui. Admin EBO akan menghapus rekaman secara manual; "
             "bot tidak menghapus berkas." if approve
             else "Permintaan hapus rekaman ditolak. Rekaman tetap utuh.")
    return {"ok": True, "entry_id": entry_id, "status": target["status"],
            "deleted": False, "reply": reply}


def format_owner_summary(items: list) -> str:
    """Ringkas antrean hapus rekaman untuk Owner."""
    pending = [i for i in (items or [])
               if (i.get("meta") or {}).get("intent") == "recording_delete"
               and i.get("status") == "pending_approval"]
    if not pending:
        return "Tidak ada permintaan hapus rekaman yang menunggu."
    lines = [f"{len(pending)} permintaan hapus rekaman menunggu:"]
    for item in pending[-5:]:
        meta = item.get("meta") or {}
        lines.append(f"- {item.get('id')} | {meta.get('site_id', '-')} | "
                     f"{meta.get('camera', '-')} | {meta.get('window', '-')}")
    return "\n".join(lines)
