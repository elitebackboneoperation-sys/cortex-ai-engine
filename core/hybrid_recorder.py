"""Hybrid recorder 24/7 + approval klip (>20 detik) + jadwal nonaktif kamera.

Modul ini MURNI logika + pembangun perintah FFmpeg. Tidak menjalankan jaringan.
Semua path, runner, dan waktu bisa disuntik agar uji berjalan offline.
"""

import datetime
import json
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

HDD_ROOT = Path(os.environ.get("CORTEX_HDD_ROOT") or "G:/")
RECORDINGS_DIRNAME = "CortexCam_Recordings"
RECORDINGS_ROOT = HDD_ROOT / RECORDINGS_DIRNAME

PENDING_FILENAME = "hybrid_recorder_pending.json"
SCHEDULE_FILENAME = "hybrid_cam_schedule.json"
PENDING_PATH = BASE_DIR / "logs" / PENDING_FILENAME
SCHEDULE_PATH = BASE_DIR / "config" / SCHEDULE_FILENAME
STREAMS_BACKUP = BASE_DIR / "config" / "go2rtc_streams_backup.json"

AUTO_APPROVE_MAX_SECONDS = 20
DEFAULT_CLIP_SECONDS = 10
SEGMENT_MINUTES = 10
DISK_THRESHOLD = 0.10
NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def _now():
    return datetime.datetime.now()


def _default_runner(cmd, timeout):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                          creationflags=NO_WINDOW)


def recordings_root(hdd_root=None):
    root = Path(hdd_root) if hdd_root else HDD_ROOT
    return root / RECORDINGS_DIRNAME


def camera_dir(camera_id, when=None, hdd_root=None):
    when = when or _now()
    return recordings_root(hdd_root) / str(camera_id) / when.strftime("%Y-%m-%d")


def segment_name(when=None):
    when = when or _now()
    return when.strftime("%H-%M-%S") + ".mp4"


def build_record_cmd(ffmpeg, source, out_pattern, segment_seconds=None):
    """Perintah FFmpeg rekam kontinu dengan segmentasi (tanpa re-encode)."""
    seg = int(segment_seconds or (SEGMENT_MINUTES * 60))
    return [
        ffmpeg, "-hide_banner", "-loglevel", "error",
        "-rtsp_transport", "tcp",
        "-i", str(source),
        "-c:v", "copy", "-an",
        "-f", "segment", "-segment_time", str(seg),
        "-reset_timestamps", "1",
        "-strftime", "1",
        str(out_pattern),
    ]


def build_cut_cmd(ffmpeg, source, out_path, start=None, duration=None):
    """Perintah FFmpeg potong klip (copy, tanpa re-encode)."""
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-rtsp_transport", "tcp"]
    if start is not None:
        cmd += ["-ss", str(start)]
    cmd += ["-i", str(source)]
    if duration is not None:
        cmd += ["-t", str(int(duration))]
    cmd += ["-c", "copy", "-y", str(out_path)]
    return cmd


def disk_free_ratio(path):
    try:
        p = Path(path)
        target = p if p.exists() else (p.parent if p.parent.exists() else Path("."))
        usage = shutil.disk_usage(str(target))
        if usage.total <= 0:
            return 1.0
        return usage.free / usage.total
    except OSError:
        return 1.0


def cleanup_old_recordings(root=None, threshold=DISK_THRESHOLD, runner=None):
    """Hapus berkas lama (FIFO) bila sisa disk < threshold."""
    root = Path(root) if root else RECORDINGS_ROOT
    free = disk_free_ratio(root if root.exists() else root.parent)
    if free >= threshold:
        return {"ok": True, "deleted": 0, "reason": "ENOUGH_SPACE", "free": free}
    files = []
    if root.exists():
        for p in root.rglob("*.mp4"):
            try:
                files.append((p.stat().st_mtime, p))
            except OSError:
                pass
    files.sort()
    deleted = 0
    for _, p in files:
        try:
            p.unlink()
            deleted += 1
        except OSError:
            continue
        free = disk_free_ratio(root)
        if free >= threshold:
            break
    return {"ok": True, "deleted": deleted, "free": disk_free_ratio(root)}


# ---------------- jadwal nonaktif kamera ----------------

def _schedule_path(path=None):
    return Path(path) if path else SCHEDULE_PATH


def load_schedule(path=None):
    p = _schedule_path(path)
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, json.JSONDecodeError):
        data = {"version": 1, "rules": []}
    if not isinstance(data, dict):
        data = {"version": 1, "rules": []}
    data.setdefault("rules", [])
    return data


def save_schedule(data, path=None):
    p = _schedule_path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": int(data.get("version", 1)),
        "rules": list(data.get("rules", [])),
    }
    p.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                 encoding="utf-8")
    return {"ok": True}


def _parse_hhmm(value):
    text = str(value).strip()
    hh, mm = text.split(":")
    return int(hh) * 60 + int(mm)


def _in_range_minute(minute, start, end):
    if start <= end:
        return start <= minute <= end
    return minute >= start or minute <= end


def _rule_fields(rule):
    """Ambil (start_minute, end_minute) dari berbagai nama field."""
    candidates = [
        ("off_from", "off_until"),
        ("deny_from", "deny_until"),
        ("off_start", "off_end"),
        ("start", "end"),
        ("disable_start", "disable_end"),
    ]
    for a, b in candidates:
        if a in rule and b in rule:
            try:
                return _parse_hhmm(rule[a]), _parse_hhmm(rule[b])
            except (ValueError, TypeError):
                continue
    return None


def is_camera_blocked(camera_id, user_id=None, now=None, path=None):
    """True bila kamera nonaktif untuk user pada jam sekarang."""
    data = load_schedule(path)
    now = now or _now()
    minute = now.hour * 60 + now.minute
    for rule in data.get("rules", []):
        if not rule.get("enabled", True):
            continue
        if str(rule.get("camera_id")) != str(camera_id):
            continue
        rule_user = rule.get("user_id")
        if rule_user not in (None, "", "*") and str(rule_user) != str(user_id):
            continue
        fields = _rule_fields(rule)
        if fields is None:
            continue
        start, end = fields
        if _in_range_minute(minute, start, end):
            return True
    return False


def is_camera_allowed(camera_id, user_id=None, now=None, path=None):
    return not is_camera_blocked(camera_id, user_id, now=now, path=path)


def add_cam_schedule(camera_id, off_start, off_end, user_id=None, path=None,
                    enabled=True):
    data = load_schedule(path)
    data["rules"] = [
        r for r in data["rules"]
        if not (str(r.get("camera_id")) == str(camera_id)
                and r.get("user_id") == user_id)
    ]
    data["rules"].append({
        "camera_id": str(camera_id),
        "user_id": user_id,
        "off_from": str(off_start),
        "off_until": str(off_end),
        "enabled": bool(enabled),
    })
    save_schedule(data, path)
    return {"ok": True, "camera_id": str(camera_id), "off_from": str(off_start),
            "off_until": str(off_end)}


def remove_cam_schedule(camera_id, user_id=None, path=None):
    data = load_schedule(path)
    before = len(data["rules"])
    data["rules"] = [
        r for r in data["rules"]
        if not (str(r.get("camera_id")) == str(camera_id)
                and r.get("user_id") == user_id)
    ]
    save_schedule(data, path)
    return {"ok": True, "removed": before - len(data["rules"])}


def parse_cam_schedule_text(text):
    """Parse '/cam_schedule <camera_id> off <HH:MM>-<HH:MM>'."""
    if not text:
        return None
    m = re.search(
        r"cam_schedule\s+(\S+)\s+off\s+(\d{1,2}:\d{2})\s*[-–]\s*(\d{1,2}:\d{2})",
        str(text), re.IGNORECASE)
    if not m:
        return None
    return {"camera_id": m.group(1), "off_start": m.group(2), "off_end": m.group(3)}


# ---------------- antrean klip ----------------

def _pending_path(path=None):
    return Path(path) if path else PENDING_PATH


def _load_pending(path=None):
    p = _pending_path(path)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        return []
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in ("requests", "pending", "items"):
            if isinstance(data.get(key), list):
                return data[key]
    return []


def _save_pending(items, path=None):
    p = _pending_path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(list(items), ensure_ascii=False, indent=2) + "\n",
                 encoding="utf-8")
    return {"ok": True}


def _new_id():
    return uuid.uuid4().hex[:10]


def normalize_duration(duration):
    """Normalisasi durasi ke detik. None -> default 10 detik."""
    if duration is None:
        return DEFAULT_CLIP_SECONDS
    if isinstance(duration, bool):
        return DEFAULT_CLIP_SECONDS
    if isinstance(duration, (int, float)):
        s = int(duration)
        if s <= 0:
            return DEFAULT_CLIP_SECONDS
        return s
    text = str(duration).strip().lower()
    m = re.search(r"(\d+(?:\.\d+)?)", text)
    if not m:
        return DEFAULT_CLIP_SECONDS
    value = float(m.group(1))
    if "menit" in text or "minute" in text or "min" in text:
        value *= 60
    s = int(value)
    if s <= 0:
        return DEFAULT_CLIP_SECONDS
    return s


def classify_clip(duration):
    d = normalize_duration(duration)
    return "auto" if d <= AUTO_APPROVE_MAX_SECONDS else "pending"


def request_clip(camera_id, user_id, duration=None, start=None, chat_id=None,
                 now=None, pending_path=None, schedule_path=None, notify=None,
                 hdd_root=None):
    """Ajukan permintaan klip. <=20s auto, >20s pending approval owner."""
    now = now or _now()
    d = normalize_duration(duration)
    # blokir jadwal
    if is_camera_blocked(camera_id, user_id, now=now, path=schedule_path):
        return {"ok": False, "status": "BLOCKED_SCHEDULE",
                "requires_approval": False, "duration": d,
                "reply": "Mohon maaf, kamera ini tidak tersedia pada jam tersebut."}
    if d <= AUTO_APPROVE_MAX_SECONDS:
        req = {
            "id": _new_id(), "camera_id": str(camera_id), "user_id": user_id,
            "chat_id": chat_id, "start": start, "duration": d,
            "status": "auto_approved", "created_at": now.isoformat(),
        }
        return {"ok": True, "status": "AUTO_APPROVED", "requires_approval": False,
                "duration": d, "request_id": req["id"], "request": req}
    # pending
    req = {
        "id": _new_id(), "camera_id": str(camera_id), "user_id": user_id,
        "chat_id": chat_id, "start": start, "duration": d,
        "status": "pending", "created_at": now.isoformat(),
    }
    items = _load_pending(pending_path)
    items.append(req)
    _save_pending(items, pending_path)
    notify_payload = {
        "text": (f"Permintaan klip {d} detik dari {user_id or '-'} "
                 f"untuk {camera_id}. Setujui?"),
        "inline_keyboard": [[
            {"text": "Approve", "callback_data": f"approve_clip:{req['id']}"},
            {"text": "Tolak", "callback_data": f"reject_clip:{req['id']}"},
        ]],
        "request": req,
    }
    if callable(notify):
        try:
            notify(req, notify_payload)
        except Exception:
            pass
    return {"ok": True, "status": "PENDING_APPROVAL", "requires_approval": True,
            "duration": d, "request_id": req["id"], "request": req,
            "notify": notify_payload}


def get_pending(request_id=None, pending_path=None):
    items = _load_pending(pending_path)
    if request_id:
        for r in items:
            if r.get("id") == request_id:
                return r
        return None
    return [r for r in items if r.get("status") == "pending"]


def approve_clip(request_id, pending_path=None, cutter=None, sender=None, **kwargs):
    items = _load_pending(pending_path)
    target = None
    for r in items:
        if r.get("id") == request_id:
            r["status"] = "approved"
            target = r
    if target is None:
        return {"ok": False, "reason": "NOT_FOUND", "status": "NOT_FOUND"}
    _save_pending(items, pending_path)
    if callable(cutter):
        try:
            cutter(target)
        except Exception:
            pass
    if callable(sender):
        try:
            sender(target)
        except Exception:
            pass
    return {"ok": True, "status": "APPROVED", "request": target}


def reject_clip(request_id, pending_path=None, notifier=None, **kwargs):
    items = _load_pending(pending_path)
    found = False
    for r in items:
        if r.get("id") == request_id:
            r["status"] = "rejected"
            found = True
    if found:
        _save_pending(items, pending_path)
    if callable(notifier):
        try:
            notifier(request_id)
        except Exception:
            pass
    return {"ok": found, "status": "REJECTED" if found else "NOT_FOUND"}


def find_archive(camera_id, moment, archive_root=None):
    """Cari berkas arsip rekaman untuk kamera dan tanggal (best effort)."""
    root = Path(archive_root) if archive_root else recordings_root()
    if not root.exists():
        return None
    stamp = moment.strftime("%Y%m%d") if hasattr(moment, "strftime") else str(moment)
    best = None
    for p in root.rglob("*"):
        if not p.is_file() or p.suffix.lower() not in (".mp4",):
            continue
        if str(camera_id) not in str(p):
            continue
        if stamp not in str(p) and stamp not in p.name:
            # coba cocokkan tanggal folder
            if moment is not None and hasattr(moment, "strftime"):
                folder_stamp = moment.strftime("%Y-%m-%d")
                if folder_stamp not in str(p):
                    continue
        try:
            if best is None or p.stat().st_mtime > best.stat().st_mtime:
                best = p
        except OSError:
            pass
    return str(best) if best else None


# Aliases
is_blocked = is_camera_blocked
is_allowed = is_camera_allowed


class HybridRecorder:
    """Pembungkus berbasis objek (opsional)."""

    def __init__(self, hdd_root=None, pending_path=None, schedule_path=None):
        self.hdd_root = Path(hdd_root) if hdd_root else HDD_ROOT
        self.recordings_root = self.hdd_root / RECORDINGS_DIRNAME
        self.pending_path = Path(pending_path) if pending_path else PENDING_PATH
        self.schedule_path = Path(schedule_path) if schedule_path else SCHEDULE_PATH

    def recordings_root_path(self):
        return self.recordings_root

    def camera_dir(self, camera_id, when=None):
        when = when or _now()
        return self.recordings_root / str(camera_id) / when.strftime("%Y-%m-%d")

    def request_clip(self, *a, **k):
        k.setdefault("pending_path", self.pending_path)
        k.setdefault("schedule_path", self.schedule_path)
        return request_clip(*a, **k)

    def is_camera_blocked(self, *a, **k):
        k.setdefault("path", self.schedule_path)
        return is_camera_blocked(*a, **k)

    def is_camera_allowed(self, *a, **k):
        return not self.is_camera_blocked(*a, **k)

    def add_cam_schedule(self, *a, **k):
        k.setdefault("path", self.schedule_path)
        return add_cam_schedule(*a, **k)

    def approve_clip(self, *a, **k):
        k.setdefault("pending_path", self.pending_path)
        return approve_clip(*a, **k)

    def reject_clip(self, *a, **k):
        k.setdefault("pending_path", self.pending_path)
        return reject_clip(*a, **k)

    def cleanup(self, *a, **k):
        k.setdefault("root", self.recordings_root)
        return cleanup_old_recordings(*a, **k)

    def parse_cam_schedule(self, text):
        return parse_cam_schedule_text(text)


# Kompatibilitas nama lama/umum
HybridClipRecorder = HybridRecorder
Recorder = HybridRecorder
