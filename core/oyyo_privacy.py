"""Pause / stop rekaman CCTV sementara atas permintaan klien.

Aturan bisnis EBO:
- Klien boleh meminta jeda kamera kapan saja, dengan durasi yang ia sebut.
- Setiap permintaan dicatat ke logs/client_privacy_audit.jsonl.
- Kamera kembali otomatis saat durasi habis (`auto_resume`), atau saat klien
  meminta `resume`.
- Jeda memakai mesin jadwal privasi yang sudah ada: entri sementara ditulis ke
  config/cctv_schedule.json lalu `scripts/cctv_schedule.py --once` dijalankan,
  sehingga stream benar-benar diputus dari go2rtc.
- Jadwal lama disimpan dan dipulihkan saat resume.

Modul ini tidak membuka jaringan sendiri.
"""

import datetime
import json
import os
import re
from pathlib import Path

import core.logging_utils as lu
from core import cctv_control

BASE_DIR = Path(__file__).resolve().parent.parent
STATE_PATH = BASE_DIR / "logs" / "oyyo_pause_state.json"
AUDIT_NAME = "client_privacy_audit"
MIN_MINUTES = 5
MAX_MINUTES = 480
DEFAULT_MINUTES = 60
_PAUSE_RE = re.compile(
    r"\b(pause|jeda|hentikan|stop|matikan|nonaktifkan)\b.*\b(rekam|rekaman|cctv|kamera)\b"
    r"|\b(rekam|rekaman|cctv)\b.*\b(pause|jeda|hentikan|stop)\b", re.IGNORECASE)
_RESUME_RE = re.compile(r"\b(resume|lanjut|aktifkan kembali|nyalakan kembali|hidupkan kembali)\b",
                        re.IGNORECASE)
_CAM_RE = re.compile(r"(?:kamera|cam|cctv)\s*([12])\b", re.IGNORECASE)
_MINUTES_RE = re.compile(r"(\d{1,3})\s*(menit|minute|min|jam|hour)", re.IGNORECASE)


def _now() -> datetime.datetime:
    return datetime.datetime.now()


def _audit(entry: dict) -> None:
    lu.write_log(AUDIT_NAME, entry)


def parse_command(text: str) -> dict | None:
    """Baca perintah pause/resume. None bila bukan perintah privasi."""
    raw = (text or "").strip()
    low = raw.lower()
    if not low:
        return None
    resume = bool(_RESUME_RE.search(low))
    pause = bool(_PAUSE_RE.search(low))
    if not resume and not pause:
        return None
    cam = _CAM_RE.search(low)
    minutes = None
    match = _MINUTES_RE.search(low)
    if match:
        value = int(match.group(1))
        unit = match.group(2).lower()
        minutes = value * 60 if unit in ("jam", "hour") else value
    return {
        "action": "resume" if resume and not pause else "pause",
        "camera": f"xiaomi_cam{cam.group(1)}" if cam else None,
        "minutes": minutes,
        "text": low,
    }


def _load_state() -> dict:
    try:
        data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"version": 1, "pauses": {}}
    if not isinstance(data, dict) or not isinstance(data.get("pauses"), dict):
        return {"version": 1, "pauses": {}}
    return data


def _save_state(state: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, STATE_PATH)


def _hhmm(moment: datetime.datetime) -> str:
    return moment.strftime("%H:%M")


def active_pauses(now: datetime.datetime | None = None) -> dict:
    """Pause yang masih berlaku (belum lewat `until`)."""
    moment = now or _now()
    out = {}
    for camera, entry in (_load_state().get("pauses") or {}).items():
        try:
            until = datetime.datetime.fromisoformat(str(entry.get("until")))
        except (TypeError, ValueError):
            continue
        if until > moment:
            out[camera] = entry
    return out


def is_paused(camera: str, now: datetime.datetime | None = None) -> bool:
    return camera in active_pauses(now)


def start_pause(camera: str, minutes: int | None = None, requested_by: str = "",
                site_id: str = "", reason: str = "permintaan klien",
                now: datetime.datetime | None = None, apply_fn=None,
                schedule_loader=None, schedule_saver=None) -> dict:
    """Jeda satu kamera selama `minutes`. Kembalikan hasil + teks balasan."""
    moment = now or _now()
    duration = int(minutes or DEFAULT_MINUTES)
    duration = max(MIN_MINUTES, min(MAX_MINUTES, duration))
    until = moment + datetime.timedelta(minutes=duration)

    loader = schedule_loader or cctv_control.load_schedule
    saver = schedule_saver or cctv_control.save_schedule
    previous = dict(loader() or {})

    state = _load_state()
    pauses = state.setdefault("pauses", {})
    pauses[camera] = {
        "started": moment.isoformat(timespec="seconds"),
        "until": until.isoformat(timespec="seconds"),
        "minutes": duration,
        "requested_by": str(requested_by),
        "site_id": str(site_id),
        "reason": str(reason),
        "previous_schedule": previous,
    }
    _save_state(state)

    temp = dict(previous)
    temp.update({
        "enabled": True,
        "camera": camera,
        "disable_start": _hhmm(moment),
        "disable_end": _hhmm(until),
    })
    saver(temp)
    applied = {}
    if apply_fn is not None:
        try:
            applied = apply_fn() or {}
        except Exception as exc:  # noqa: BLE001
            applied = {"ok": False, "reason": type(exc).__name__}

    _audit({
        "event": "pause_start",
        "camera": camera,
        "minutes": duration,
        "until": until.isoformat(timespec="seconds"),
        "requested_by": str(requested_by),
        "site_id": str(site_id),
        "reason": str(reason),
        "applied_ok": bool((applied or {}).get("ok", True)),
    })
    reply = (f"Baik, rekaman {camera} saya jeda selama {duration} menit "
             f"(sampai {until.strftime('%H:%M')} WITA). "
             f"Kamera aktif otomatis setelah itu, atau balas \"resume\" untuk melanjutkan sekarang.")
    return {"ok": True, "status": "PAUSED", "camera": camera, "minutes": duration,
            "until": until.isoformat(timespec="seconds"), "applied": applied,
            "reply": reply}


def end_pause(camera: str, requested_by: str = "", site_id: str = "",
              now: datetime.datetime | None = None, apply_fn=None,
              schedule_loader=None, schedule_saver=None, reason: str = "resume") -> dict:
    """Akhiri jeda dan pulihkan jadwal sebelumnya."""
    moment = now or _now()
    state = _load_state()
    pauses = state.get("pauses") or {}
    entry = pauses.pop(camera, None)
    if entry is None:
        return {"ok": False, "reason": "NOT_PAUSED",
                "reply": f"{camera} tidak sedang dijeda."}
    _save_state(state)

    loader = schedule_loader or cctv_control.load_schedule
    saver = schedule_saver or cctv_control.save_schedule
    restore = entry.get("previous_schedule") if isinstance(entry.get("previous_schedule"), dict) else {}
    saver(restore or loader() or {})
    applied = {}
    if apply_fn is not None:
        try:
            applied = apply_fn() or {}
        except Exception as exc:  # noqa: BLE001
            applied = {"ok": False, "reason": type(exc).__name__}

    _audit({
        "event": "pause_end",
        "camera": camera,
        "requested_by": str(requested_by),
        "site_id": str(site_id),
        "reason": str(reason),
        "ended_at": moment.isoformat(timespec="seconds"),
    })
    return {"ok": True, "status": "RESUMED", "camera": camera, "applied": applied,
            "reply": f"Rekaman {camera} sudah aktif kembali. Terima kasih."}


def auto_resume(now: datetime.datetime | None = None, apply_fn=None,
                schedule_loader=None, schedule_saver=None) -> list:
    """Pulihkan semua jeda yang sudah lewat waktunya. Kembalikan daftar kamera."""
    moment = now or _now()
    resumed = []
    for camera, entry in list((_load_state().get("pauses") or {}).items()):
        try:
            until = datetime.datetime.fromisoformat(str(entry.get("until")))
        except (TypeError, ValueError):
            until = moment
        if until <= moment:
            result = end_pause(camera, requested_by="auto", site_id=str(entry.get("site_id") or ""),
                               now=moment, apply_fn=apply_fn,
                               schedule_loader=schedule_loader,
                               schedule_saver=schedule_saver, reason="auto_resume")
            if result.get("ok"):
                resumed.append(camera)
    return resumed
