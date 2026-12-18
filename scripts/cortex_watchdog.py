"""Self-healing watchdog untuk 4 layanan vital CortexCam/Hermes.

Dijalankan Task Scheduler tiap 1 menit. Jika satu layanan mati/hang, watchdog
me-restart proses tersebut dan mencatat ke logs/watchdog.log. Layanan sehat
tidak diusik.

Layanan:
1. server_ingest_receiver.py  -> port 8787 LISTENING
2. Hermes Telegram Gateway    -> port 9120 LISTENING (Agent_oyyo_bot)
3. go2rtc                     -> port 1984 LISTENING
4. Ollama lokal               -> 127.0.0.1:11434 LISTENING

Pakai: python scripts/cortex_watchdog.py
"""
import datetime
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
LOG = BASE_DIR / "logs" / "watchdog.log"
EXE_DIR = Path(sys.executable).parent
PYW = EXE_DIR / "pythonw.exe"
# Selalu pakai pythonw agar tidak ada jendela konsol.
PY = str(PYW) if PYW.exists() else sys.executable
LOCALAPPDATA = Path(os.environ.get("LOCALAPPDATA", ""))
APPDATA = Path(os.environ.get("APPDATA", ""))
HOME = Path.home()

GO2RTC_DIR = HOME / "go2rtc"
GO2RTC_EXE = GO2RTC_DIR / "go2rtc.exe"
GO2RTC_YAML = GO2RTC_DIR / "go2rtc.yaml"
# Launcher VBS: konsol tersembunyi agar anak proses ffmpeg tidak muncul sebagai jendela.
GO2RTC_VBS = GO2RTC_DIR / "go2rtc_hidden.vbs"
GATEWAY_VBS = APPDATA / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "Hermes_Gateway.vbs"
MOTION_HEARTBEAT = BASE_DIR / "logs" / "motion_heartbeat.txt"
CLEANUP_MARKER = BASE_DIR / "logs" / "cleanup_last.txt"
MOTION_SCRIPT = BASE_DIR / "scripts" / "cortex_motion_watcher.py"
DASHBOARD_SCRIPT = BASE_DIR / "scripts" / "cortex_dashboard.py"
OLLAMA_APP = LOCALAPPDATA / "Programs" / "Ollama" / "ollama app.exe"

CREATE_NO_WINDOW = 0x08000000
DETACHED = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
FLAGS = DETACHED | CREATE_NO_WINDOW


def _log(msg):
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as f:
            f.write(f"{datetime.datetime.now().isoformat()} {msg}\n")
    except OSError:
        pass


def _port_open(host, port, timeout=1.5):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _spawn(args, cwd=None):
    try:
        subprocess.Popen(args, cwd=cwd, creationflags=FLAGS,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except Exception as exc:
        _log(f"SPAWN_FAIL args={args!r} err={type(exc).__name__}")
        return False


def check_receiver():
    if _port_open("127.0.0.1", 8787):
        return "ok"
    ok = _spawn([PY, str(BASE_DIR / "server_ingest_receiver.py")], cwd=str(BASE_DIR))
    _log(f"RESTART receiver -> {'ok' if ok else 'fail'}")
    return "restarted" if ok else "fail"


def check_gateway():
    if _port_open("127.0.0.1", 9120):
        return "ok"
    if GATEWAY_VBS.exists():
        ok = _spawn(["wscript", str(GATEWAY_VBS)])
    else:
        ok = False
    _log(f"RESTART gateway -> {'ok' if ok else 'fail'}")
    return "restarted" if ok else "fail"


def check_go2rtc():
    if _port_open("127.0.0.1", 1984):
        return "ok"
    if GO2RTC_VBS.exists():
        # Wajib lewat VBS: go2rtc tanpa konsol membuat ffmpeg membuka jendela baru
        # setiap kali snapshot diambil, dan jendela itu merebut fokus layar.
        ok = _spawn(["wscript", str(GO2RTC_VBS)])
    elif GO2RTC_EXE.exists():
        ok = _spawn([str(GO2RTC_EXE), "-c", str(GO2RTC_YAML)], cwd=str(GO2RTC_DIR))
    else:
        ok = False
    _log(f"RESTART go2rtc -> {'ok' if ok else 'fail'}")
    return "restarted" if ok else "fail"


def check_motion():
    try:
        age = time.time() - MOTION_HEARTBEAT.stat().st_mtime
    except OSError:
        age = None
    if age is not None and age < 180:
        return "ok"
    ok = _spawn([PY, str(MOTION_SCRIPT)], cwd=str(BASE_DIR))
    _log(f"RESTART motion_watcher -> {'ok' if ok else 'fail'}")
    return "restarted" if ok else "fail"


def check_dashboard():
    if _port_open("127.0.0.1", 8790):
        return "ok"
    ok = _spawn([PY, str(DASHBOARD_SCRIPT)], cwd=str(BASE_DIR))
    _log(f"RESTART dashboard -> {'ok' if ok else 'fail'}")
    return "restarted" if ok else "fail"


def check_ollama():
    if _port_open("127.0.0.1", 11434):
        return "ok"
    ok = False
    if OLLAMA_APP.exists():
        ok = _spawn([str(OLLAMA_APP)])
    if not ok:
        ok = _spawn(["ollama", "serve"])
    _log(f"RESTART ollama -> {'ok' if ok else 'fail'}")
    return "restarted" if ok else "fail"


SNAPSHOT_RETENTION_DAYS = 30
CLIP_RETENTION_DAYS = 14
LOG_MAX_BYTES = 50 * 1024 * 1024
MIN_FREE_PERCENT = 15


def _free_percent() -> float:
    try:
        import shutil
        total, used, free = shutil.disk_usage(str(BASE_DIR))
        return free / total * 100.0 if total else 100.0
    except OSError:
        return 100.0


def _cleanup_old_snapshots() -> int:
    """Rotasi snapshot/klip/log dan jaga disk >= 15% bebas. Sekali sehari."""
    today = datetime.date.today().isoformat()
    try:
        if CLEANUP_MARKER.exists() and CLEANUP_MARKER.read_text(encoding="utf-8").strip() == today:
            return 0
    except OSError:
        pass
    removed = 0
    now = time.time()
    snap_cutoff = now - SNAPSHOT_RETENTION_DAYS * 86400
    clip_cutoff = now - CLIP_RETENTION_DAYS * 86400
    dirs = [BASE_DIR / "logs", BASE_DIR / "reports" / "frames", BASE_DIR / "clips"]
    # 1. snapshot lama
    for d in dirs:
        if not d.exists():
            continue
        for pat in ("*.jpg", "*.jpeg", "*.png"):
            for p in d.rglob(pat):
                try:
                    if p.stat().st_mtime < snap_cutoff:
                        p.unlink()
                        removed += 1
                except OSError:
                    pass
    # 2. klip lama
    for d in dirs:
        if not d.exists():
            continue
        for pat in ("*.mp4", "*.mkv", "*.avi", "*.mov"):
            for p in d.rglob(pat):
                try:
                    if p.stat().st_mtime < clip_cutoff:
                        p.unlink()
                        removed += 1
                except OSError:
                    pass
    # 3. rotasi log besar: pertahankan 5 MB terakhir
    for d in dirs:
        if not d.exists():
            continue
        for p in d.rglob("*.log"):
            try:
                size = p.stat().st_size
                if size > LOG_MAX_BYTES:
                    data = p.read_bytes()
                    keep = data[-5 * 1024 * 1024:]
                    p.write_bytes(keep)
                    removed += 1
            except OSError:
                pass
    # 4. paksa ruang disk >= 15% dengan hapus file tertua
    while _free_percent() < MIN_FREE_PERCENT:
        candidates = []
        for d in dirs:
            if not d.exists():
                continue
            for p in d.rglob("*"):
                if p.is_file():
                    try:
                        candidates.append((p.stat().st_mtime, p))
                    except OSError:
                        pass
        if not candidates:
            break
        candidates.sort(key=lambda x: x[0])
        try:
            candidates[0][1].unlink()
            removed += 1
        except OSError:
            break
    try:
        CLEANUP_MARKER.parent.mkdir(parents=True, exist_ok=True)
        CLEANUP_MARKER.write_text(today, encoding="utf-8")
    except OSError:
        pass
    if removed:
        _log(f"CLEANUP removed={removed}")
    return removed


def _notify_restart(results):
    restarted = [k for k, v in results.items() if v == "restarted"]
    if not restarted:
        return
    try:
        import sys
        sys.path.insert(0, str(BASE_DIR))
        from core.whatsapp_alerts import route_alert
        text = "CortexCam watchdog restart: " + ", ".join(restarted)
        route_alert(text, channel_id="owner_personal", meta={"source": "watchdog"})
    except Exception:
        pass


def run_once():
    _cleanup_old_snapshots()
    results = {
        "receiver": check_receiver(),
        "gateway": check_gateway(),
        "go2rtc": check_go2rtc(),
        "motion": check_motion(),
        "dashboard": check_dashboard(),
        "ollama": check_ollama(),
    }
    _log(f"CHECK {results}")
    _notify_restart(results)
    return results


def main():
    results = run_once()
    print(results)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
