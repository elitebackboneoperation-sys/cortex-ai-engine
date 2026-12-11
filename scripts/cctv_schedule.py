"""Scheduler jadwal privasi CCTV (potong total stream RTSP di go2rtc).

Alur:
1. Simpan URL RTSP asli tiap kamera ke config/go2rtc_streams_backup.json.
2. Jika `enabled` true dan waktu sekarang masuk jendela disable_start..disable_end,
   entri kamera dihapus dari go2rtc.yaml (stream benar-benar tidak ada lagi).
3. Di luar jendela (atau saat jadwal dimatikan / `/cctv_on`), entri kamera
   dipulihkan ke go2rtc.yaml dari backup.
4. go2rtc hanya di-restart bila isi go2rtc.yaml benar-benar berubah. Restart
   lewat VBS konsol tersembunyi (CREATE_NO_WINDOW), jadi tidak ada kedip layar.

Pakai:
  python scripts/cctv_schedule.py --once
  python scripts/cctv_schedule.py            (loop tiap 60 detik)

Catatan: kredensial RTSP hanya ada di go2rtc.yaml dan file backup; tidak pernah
dicetak ke layar/log.
"""
import argparse
import datetime
import json
import os
import shutil
import socket
import subprocess
import time
import urllib.request
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG = BASE_DIR / "config" / "cctv_schedule.json"
BACKUP = BASE_DIR / "config" / "go2rtc_streams_backup.json"
LOG = BASE_DIR / "logs" / "cctv_schedule.log"
GO2RTC = "http://127.0.0.1:1984"
GO2RTC_DIR = Path(os.environ.get("GO2RTC_DIR", r"C:\Users\Lenovo_10FL\go2rtc"))
GO2RTC_YAML = Path(os.environ.get("GO2RTC_YAML", str(GO2RTC_DIR / "go2rtc.yaml")))
GO2RTC_VBS = Path(os.environ.get("GO2RTC_VBS", str(GO2RTC_DIR / "go2rtc_hidden.vbs")))
NO_WINDOW = 0x08000000
DETACHED = 0x00000008 | 0x00000200
SPAWN_FLAGS = DETACHED | NO_WINDOW


def _load_schedule():
    try:
        data = json.loads(CONFIG.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _parse_hhmm(s):
    h, m = s.strip().split(":")
    return int(h) * 60 + int(m)


def _in_window(now_min, start_min, end_min):
    if start_min <= end_min:
        return start_min <= now_min < end_min
    return now_min >= start_min or now_min < end_min


def _streams():
    """Nama stream yang diketahui go2rtc, atau None bila API tidak terjangkau."""
    try:
        with urllib.request.urlopen(f"{GO2RTC}/api/streams", timeout=3) as r:
            data = json.loads(r.read().decode("utf-8"))
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def _port_open(port, host="127.0.0.1", timeout=1.0):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


# ---------------------------------------------------------------- backup JSON

def _load_backup():
    try:
        data = json.loads(BACKUP.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {"version": 1, "streams": {}}
    if not isinstance(data, dict) or not isinstance(data.get("streams"), dict):
        return {"version": 1, "streams": {}}
    data.setdefault("version", 1)
    return data


def _save_backup(data):
    BACKUP.parent.mkdir(parents=True, exist_ok=True)
    tmp = BACKUP.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, BACKUP)


# --------------------------------------------------------------- go2rtc.yaml

def _read_yaml_lines():
    try:
        return GO2RTC_YAML.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None


def _entries(lines):
    """Peta kamera -> (indeks baris, nilai src) di dalam blok `streams:`."""
    out = {}
    inside = False
    for i, line in enumerate(lines):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not line[:1].isspace():
            inside = line.split(":", 1)[0].strip() == "streams"
            continue
        if not inside:
            continue
        name, sep, value = line.partition(":")
        if sep:
            out[name.strip()] = (i, value.strip())
    return out


def _remove_entry(lines, camera):
    entries = _entries(lines)
    if camera not in entries:
        return None
    i = entries[camera][0]
    return lines[:i] + lines[i + 1:]


def _insert_entry(lines, camera, src, order=()):
    entries = _entries(lines)
    if camera in entries:
        return None
    new_line = f"  {camera}: {src}"
    # Sisipkan dekat tetangga sesuai urutan backup agar susunan file tetap rapi.
    rank = {name: i for i, name in enumerate(order)}
    pos = None
    for name, (i, _) in entries.items():
        if name in rank and camera in rank and rank[name] < rank[camera]:
            pos = i if pos is None else max(pos, i)
    if pos is not None:
        return lines[: pos + 1] + [new_line] + lines[pos + 1:]
    for i, line in enumerate(lines):
        if not line[:1].isspace() and line.split(":", 1)[0].strip() == "streams":
            return lines[: i + 1] + [new_line] + lines[i + 1:]
    if lines and lines[-1].strip():
        lines = lines + [""]
    return lines + ["streams:", new_line]


def _write_yaml(lines):
    """Tulis yaml secara atomik. Simpan satu cadangan sebelum perubahan pertama."""
    GO2RTC_YAML.parent.mkdir(parents=True, exist_ok=True)
    bak = GO2RTC_YAML.with_name(GO2RTC_YAML.name + ".bak.privacy")
    if GO2RTC_YAML.exists() and not bak.exists():
        try:
            shutil.copy2(GO2RTC_YAML, bak)
        except OSError:
            pass
    tmp = GO2RTC_YAML.with_name(GO2RTC_YAML.name + ".tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.replace(tmp, GO2RTC_YAML)


# ------------------------------------------------------------------- restart

def _stop_go2rtc():
    """Hentikan go2rtc. Utamakan taskkill; cadangan lewat Task Scheduler."""
    try:
        proc = subprocess.run(["taskkill", "/F", "/IM", "go2rtc.exe"],
                              capture_output=True, timeout=15, creationflags=NO_WINDOW)
        if proc.returncode == 0:
            return True
    except Exception:
        pass
    try:
        subprocess.run(["schtasks", "/end", "/tn", "go2rtc_svc"],
                       capture_output=True, timeout=20, creationflags=NO_WINDOW)
        return True
    except Exception:
        return False


def _restart_go2rtc(wait_s=25):
    """Restart go2rtc tanpa jendela: hentikan proses lalu spawn lewat VBS tersembunyi."""
    if not _stop_go2rtc():
        return False
    for _ in range(40):
        if not _port_open(1984, timeout=0.5):
            break
        time.sleep(0.25)
    if not GO2RTC_VBS.exists():
        return False
    try:
        subprocess.Popen(["wscript", str(GO2RTC_VBS)], cwd=str(GO2RTC_DIR),
                         creationflags=SPAWN_FLAGS,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        return False
    deadline = time.time() + wait_s
    while time.time() < deadline:
        if _port_open(1984, timeout=0.5):
            return True
        time.sleep(0.5)
    return False


# --------------------------------------------------------------------- cek

def _log(res):
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        if LOG.exists() and LOG.stat().st_size > 2_000_000:
            tail = LOG.read_text(encoding="utf-8", errors="replace").splitlines()[-500:]
            LOG.write_text("\n".join(tail) + "\n", encoding="utf-8")
        with LOG.open("a", encoding="utf-8") as f:
            f.write(f"{datetime.datetime.now().isoformat()} {json.dumps(res)}\n")
    except OSError:
        pass


def check_once(now=None):
    cfg = _load_schedule()
    if not cfg:
        return {"ok": False, "reason": "config_missing"}

    camera = cfg.get("camera")
    start = end = None
    try:
        start = _parse_hhmm(cfg["disable_start"])
        end = _parse_hhmm(cfg["disable_end"])
    except (KeyError, ValueError):
        pass

    n = now or datetime.datetime.now()
    now_min = n.hour * 60 + n.minute
    private = bool(cfg.get("enabled", False)) and start is not None and camera \
        and _in_window(now_min, start, end)

    lines = _read_yaml_lines()
    if lines is None:
        return {"ok": False, "reason": "yaml_missing", "camera": camera}

    # Simpan/segarkan URL asli dari yaml ke backup (file lokal, tidak dicetak).
    backup = _load_backup()
    entries = _entries(lines)
    dirty_backup = False
    for cam, (_, src) in entries.items():
        if src and backup["streams"].get(cam) != src:
            backup["streams"][cam] = src
            dirty_backup = True
    if dirty_backup:
        _save_backup(backup)

    changed = False
    if private:
        new_lines = _remove_entry(lines, camera)
        if new_lines is not None:
            lines = new_lines
            changed = True
    elif camera and camera not in entries:
        src = backup["streams"].get(camera, "")
        if src:
            new_lines = _insert_entry(lines, camera, src, tuple(backup["streams"].keys()))
            if new_lines is not None:
                lines = new_lines
                changed = True
        else:
            return {"ok": False, "reason": "backup_empty", "camera": camera}

    # go2rtc hanya memuat ulang yaml saat start. Restart juga bila isi yaml sudah
    # benar tetapi stream di memori go2rtc masih tidak sesuai (mis. restart gagal
    # dari pemanggil non-admin). Ini membuat keadaan pulih sendiri tiap menit.
    streams = _streams()
    drift = False
    if streams is not None and camera:
        present = camera in streams
        drift = (private and present) or (not private and not present)

    result = {"ok": True, "camera": camera, "private": private}
    if not changed and not drift:
        result["action"] = "already_disabled" if private else "already_enabled"
        result["restart"] = False
        return result

    if changed:
        _write_yaml(lines)
    restarted = _restart_go2rtc()
    result["action"] = "disabled" if private else "enabled"
    result["restart"] = restarted
    result["yaml_changed"] = changed
    streams = _streams()
    result["in_streams"] = bool(streams is not None and camera in streams)
    if not restarted:
        result["ok"] = False
        result["reason"] = "restart_failed"
    return result


def main():
    ap = argparse.ArgumentParser(description="Scheduler jadwal privasi CCTV")
    ap.add_argument("--once", action="store_true", help="Cek sekali lalu keluar")
    ap.add_argument("--interval", type=int, default=60)
    args = ap.parse_args()
    if args.once:
        res = check_once()
        _log(res)
        print(json.dumps(res))
        return 0
    while True:
        res = check_once()
        _log(res)
        if res.get("action") in ("disabled", "enabled"):
            print(json.dumps(res))
        time.sleep(max(10, args.interval))


if __name__ == "__main__":
    raise SystemExit(main())
