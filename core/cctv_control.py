"""Kontrol jadwal privasi CCTV lewat teks (suara Osso dan Telegram).

Perintah yang dikenali:
- /cctv_status                     -> tampilkan status jadwal
- /cctv_on <cam1|cam2>             -> aktifkan kamera kembali (jadwal dimatikan)
- /cctv_privasi <cam> <mulai> <selesai>
  contoh: /cctv_privasi cam2 22:00 06:00
- Bentuk suara:
  * "matikan kamera 2 dari jam 10 malam sampai jam 6 pagi"
  * "privasi cctv kamera 2 jam 22 sampai 6"
  * "aktifkan kembali kamera 2"
  * "status cctv"

Setiap perubahan ditulis ke config/cctv_schedule.json lalu langsung dijalankan
lewat `scripts/cctv_schedule.py --once` (tanpa jendela konsol).
"""
import ast
import datetime
import json
import re
import subprocess
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
SCHEDULE_PATH = BASE_DIR / "config" / "cctv_schedule.json"
SCHEDULE_SCRIPT = BASE_DIR / "scripts" / "cctv_schedule.py"
NO_WINDOW = 0x08000000

DEFAULT = {
    "version": 1,
    "enabled": False,
    "camera": "xiaomi_cam2",
    "disable_start": "22:00",
    "disable_end": "06:00",
}

CAMERAS = ("xiaomi_cam1", "xiaomi_cam2")

_TIME_RE = re.compile(
    r"(\d{1,2})[:.](\d{2})"
    r"|jam\s*(\d{1,2})(?:\s*(pagi|siang|sore|malam|subuh))?",
    re.IGNORECASE,
)
_CAM_RE = re.compile(r"(?:kamera|cam|cctv)\s*([12])", re.IGNORECASE)
_OFF_RE = re.compile(
    r"\b(matikan|nonaktifkan|matiin|privasi)\b.*\bkamera\b|\bkamera\b.*\bprivasi\b",
    re.IGNORECASE,
)
_ON_RE = re.compile(
    r"\b(aktifkan|nyalakan|hidupkan|aktif)\b\s*(kembali\s*)?\bkamera\b",
    re.IGNORECASE,
)


def load_schedule() -> dict:
    cfg = dict(DEFAULT)
    try:
        data = json.loads(SCHEDULE_PATH.read_text(encoding="utf-8-sig"))
        if isinstance(data, dict):
            cfg.update(data)
    except (OSError, ValueError):
        pass
    return cfg


def save_schedule(cfg: dict) -> None:
    SCHEDULE_PATH.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": 1,
        "enabled": bool(cfg.get("enabled", False)),
        "camera": str(cfg.get("camera", DEFAULT["camera"])),
        "disable_start": str(cfg.get("disable_start", DEFAULT["disable_start"])),
        "disable_end": str(cfg.get("disable_end", DEFAULT["disable_end"])),
        "_note": "enabled=true menonaktifkan kamera pada jendela waktu. Bisa diubah lewat suara atau Telegram.",
    }
    user_schedules = cfg.get("user_schedules")
    if isinstance(user_schedules, dict) and user_schedules:
        payload["user_schedules"] = user_schedules
    SCHEDULE_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                             encoding="utf-8")


def _pythonw() -> str:
    exe = Path(sys.executable)
    win = exe.with_name("pythonw.exe")
    return str(win if win.exists() else exe)


def apply_now() -> dict:
    """Jalankan cctv_schedule.py --once tanpa jendela konsol."""
    if not SCHEDULE_SCRIPT.exists():
        return {"ok": False, "reason": "script_missing"}
    try:
        proc = subprocess.run(
            [_pythonw(), str(SCHEDULE_SCRIPT), "--once"],
            cwd=str(BASE_DIR),
            capture_output=True,
            text=True,
            timeout=45,
            creationflags=NO_WINDOW,
        )
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "reason": type(exc).__name__}
    applied = {}
    for line in (proc.stdout or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            applied = json.loads(line)
        except ValueError:
            try:
                applied = ast.literal_eval(line)
            except (ValueError, SyntaxError):
                applied = {}
    return {"ok": proc.returncode == 0, "applied": applied}


def _find_camera(text: str):
    m = _CAM_RE.search(text)
    if m:
        return f"xiaomi_cam{m.group(1)}"
    return None


def _normalize_hour(hour: int, period: str | None) -> int:
    hour = max(0, min(23, hour))
    if period:
        period = period.lower()
        if period in ("malam", "sore") and 1 <= hour <= 11:
            hour += 12
        elif period == "malam" and hour == 12:
            hour = 0
    return hour % 24


def _find_times(text: str) -> list:
    out = []
    for m in _TIME_RE.finditer(text):
        if m.group(1) is not None:
            hh, mm = int(m.group(1)), int(m.group(2))
            if mm > 59:
                continue
            val = f"{hh % 24:02d}:{mm:02d}"
        else:
            hh = _normalize_hour(int(m.group(3)), m.group(4))
            val = f"{hh:02d}:00"
        if val not in out:
            out.append(val)
    return out


def _cam_label(camera: str) -> str:
    return camera.replace("xiaomi_", "")


def _in_window(entry: dict, camera: str, now=None) -> bool:
    if not isinstance(entry, dict) or not entry.get("enabled", False) or entry.get("camera") != camera:
        return False
    try:
        sh, sm = str(entry["disable_start"]).split(":")
        eh, em = str(entry["disable_end"]).split(":")
        start = int(sh) * 60 + int(sm)
        end = int(eh) * 60 + int(em)
    except (KeyError, ValueError):
        return False
    n = now or datetime.datetime.now()
    minute = n.hour * 60 + n.minute
    if start <= end:
        return start <= minute < end
    return minute >= start or minute < end


def is_private_now(camera: str, now=None, user: str | None = None) -> bool:
    """True bila kamera masuk jendela privasi global atau per-user yang sedang aktif."""
    cfg = load_schedule()
    if _in_window(cfg, camera, now):
        return True
    user_schedules = cfg.get("user_schedules")
    if isinstance(user_schedules, dict):
        if user:
            return _in_window(user_schedules.get(user, {}), camera, now)
        return any(_in_window(entry, camera, now) for entry in user_schedules.values())
    return False


def _status_text(cfg: dict) -> str:
    if not cfg.get("enabled"):
        return "Jadwal privasi CCTV nonaktif. Semua kamera aktif."
    return (f"Jadwal privasi aktif: {_cam_label(cfg.get('camera', ''))} nonaktif "
            f"{cfg.get('disable_start')}-{cfg.get('disable_end')}.")


def _result(action: str, reply: str) -> dict:
    applied = apply_now()
    return {"ok": bool(applied.get("ok")), "action": action, "reply": reply,
            "applied": applied.get("applied", {})}


def handle_text(text: str):
    """Kembalikan dict hasil bila teks adalah perintah jadwal, atau None."""
    raw = (text or "").strip()
    low = raw.lower()
    if not low:
        return None

    status_keys = ("/cctv_status", "status privasi", "status cctv", "cek jadwal privasi")
    if any(k in low for k in status_keys):
        return {"ok": True, "action": "status", "reply": _status_text(load_schedule())}

    on_keys = ("/cctv_on", "cctv on", "matikan jadwal privasi", "nonaktifkan jadwal privasi",
               "jadwal privasi off")
    if any(k in low for k in on_keys) or _ON_RE.search(low):
        cfg = load_schedule()
        cam = _find_camera(low)
        if cam and cfg.get("enabled") and cfg.get("camera") != cam:
            return {"ok": True, "action": "already_active",
                    "reply": f"{_cam_label(cam)} memang aktif. Jadwal privasi menahan "
                             f"{_cam_label(str(cfg.get('camera')))}."}
        cfg["enabled"] = False
        save_schedule(cfg)
        label = _cam_label(cam) if cam else "semua kamera"
        return _result("disabled_schedule",
                       f"Jadwal privasi dimatikan. {label} aktif kembali.")

    privasi_keys = ("/cctv_privasi", "privasi cctv", "jadwal privasi")
    if any(k in low for k in privasi_keys) or (_OFF_RE.search(low) and "kamera" in low):
        cfg = load_schedule()
        cam = _find_camera(low)
        if cam:
            cfg["camera"] = cam
        times = _find_times(low)
        if len(times) >= 2:
            cfg["disable_start"], cfg["disable_end"] = times[0], times[1]
        elif len(times) == 1:
            cfg["disable_start"] = times[0]
        cfg["enabled"] = True
        save_schedule(cfg)
        return _result("enabled_schedule",
                       f"Jadwal privasi disimpan: {_cam_label(cfg['camera'])} nonaktif "
                       f"{cfg['disable_start']}-{cfg['disable_end']}.")

    return None
