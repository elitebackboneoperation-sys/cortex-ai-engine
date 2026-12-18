"""Perekam arsip 14 hari hemat disk (substream RTSP + auto-cleanup).

- ffmpeg segment per 10 menit ke recordings/<cam_id>/<YYYY-MM-DD>/<HH-MM-SS>.ts
  (MPEG-TS agar segmen aktif bisa langsung dipotong tanpa menunggu selesai).
- Sumber utama: sub-stream go2rtc (640x360), fallback ke stream utama.
- Auto-cleanup tiap jam: hapus folder > 14 hari atau file terlama bila sisa
  ruang disk di bawah 15%.
- Mode: default service (loop), --cleanup sekali jalan, --check dry-run.
"""
import argparse
import datetime
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from core.logging_utils import write_log

CONFIG_PATH = BASE_DIR / "config" / "archive_recorder.json"
LOG_NAME = "archive_recorder"
NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def _now() -> datetime.datetime:
    return datetime.datetime.now()


def _log(event: str, **fields) -> None:
    try:
        write_log(LOG_NAME, {"event": event, **fields})
    except Exception:  # noqa: BLE001
        pass


def load_config(path=None) -> dict:
    target = Path(path) if path else CONFIG_PATH
    with target.open("r", encoding="utf-8") as f:
        return json.load(f)


def resolve_root(cfg: dict) -> Path:
    root = Path(str(cfg.get("recordings_root") or "recordings"))
    if not root.is_absolute():
        root = BASE_DIR / root
    return root


def disk_free_ratio(path) -> float:
    try:
        p = Path(path)
        if p.exists():
            target = p
        elif p.parent.exists():
            target = p.parent
        else:
            target = BASE_DIR
        usage = shutil.disk_usage(str(target))
        if usage.total <= 0:
            return 1.0
        return usage.free / usage.total
    except OSError:
        return 1.0


def build_ffmpeg_cmd(ffmpeg: str, source: str, out_pattern,
                     segment_seconds: int = 600) -> list:
    return [
        ffmpeg, "-hide_banner", "-loglevel", "error",
        "-rtsp_transport", "tcp",
        "-use_wallclock_as_timestamps", "1",
        "-i", str(source),
        "-map", "0:v:0", "-c:v", "copy", "-an",
        "-f", "segment",
        "-segment_format", "mpegts",
        "-segment_time", str(int(segment_seconds)),
        "-reset_timestamps", "1",
        "-strftime", "1",
        str(out_pattern),
    ]


def _dir_activity(folder: Path):
    latest = (0.0, 0)
    try:
        for item in folder.iterdir():
            if not item.is_file():
                continue
            st = item.stat()
            if (st.st_mtime, st.st_size) > latest:
                latest = (st.st_mtime, st.st_size)
    except OSError:
        pass
    return latest


def _remove_file(path: Path) -> int:
    try:
        size = path.stat().st_size
        path.unlink()
        return size
    except OSError:
        return 0


def cleanup_recordings(root, retention_days: int = 14,
                       min_free_ratio: float = 0.15,
                       now: datetime.date | datetime.datetime | None = None) -> dict:
    """Hapus folder > retention_days, lalu FIFO bila disk < min_free_ratio."""
    root = Path(root)
    now_ref = now or _now()
    today = now_ref.date() if isinstance(now_ref, datetime.datetime) else now_ref
    deleted_files = 0
    deleted_dirs = 0
    freed_bytes = 0

    if root.exists():
        # 1. Folder tanggal yang lebih tua dari batas retensi.
        for cam_dir in list(root.iterdir()):
            if not cam_dir.is_dir():
                continue
            for day_dir in list(cam_dir.iterdir()):
                if not day_dir.is_dir():
                    continue
                try:
                    day = datetime.date.fromisoformat(day_dir.name)
                except ValueError:
                    day = None
                if day is not None and (today - day).days > int(retention_days):
                    for item in day_dir.rglob("*"):
                        if item.is_file():
                            freed_bytes += _remove_file(item)
                            deleted_files += 1
                    shutil.rmtree(day_dir, ignore_errors=True)
                    deleted_dirs += 1

        # 2. File lepas yang lebih tua dari batas retensi (berdasarkan mtime).
        cutoff = time.time() - int(retention_days) * 86400
        for item in root.rglob("*"):
            if not item.is_file():
                continue
            try:
                if item.stat().st_mtime < cutoff:
                    freed_bytes += _remove_file(item)
                    deleted_files += 1
            except OSError:
                pass

        # 3. Sisa ruang disk di bawah ambang: hapus file terlama (FIFO).
        free_ratio = disk_free_ratio(root)
        if free_ratio < float(min_free_ratio):
            files = []
            for item in root.rglob("*"):
                if item.is_file():
                    try:
                        files.append((item.stat().st_mtime, item))
                    except OSError:
                        pass
            files.sort(key=lambda pair: pair[0])
            for _, item in files:
                if disk_free_ratio(root) >= float(min_free_ratio):
                    break
                freed_bytes += _remove_file(item)
                deleted_files += 1

        # 4. Bersihkan folder kosong.
        for cam_dir in sorted([p for p in root.iterdir() if p.is_dir()], reverse=True):
            for day_dir in sorted([p for p in cam_dir.iterdir() if p.is_dir()], reverse=True):
                try:
                    if not any(day_dir.iterdir()):
                        day_dir.rmdir()
                        deleted_dirs += 1
                except OSError:
                    pass
            try:
                if not any(cam_dir.iterdir()):
                    cam_dir.rmdir()
                    deleted_dirs += 1
            except OSError:
                pass

    return {
        "ok": True,
        "root": str(root),
        "deleted_files": deleted_files,
        "deleted_dirs": deleted_dirs,
        "freed_bytes": freed_bytes,
        "free_ratio": round(disk_free_ratio(root), 4),
    }


def _stop_proc(proc) -> None:
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=5)
    except Exception:  # noqa: BLE001
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass


def _record_camera(cam: str, conf: dict, root: Path, cfg: dict,
                   stop_event: threading.Event) -> None:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        _log("ffmpeg_missing", camera=cam)
        return
    sources = [s for s in (conf.get("substream"), conf.get("fallback")) if s]
    if not sources:
        _log("no_source", camera=cam)
        return
    segment_seconds = int(cfg.get("segment_seconds") or 600)
    delay = int(cfg.get("restart_delay_seconds") or 5)
    failures = 0
    while not stop_event.is_set():
        today = datetime.date.today()
        day_dir = root / cam / today.isoformat()
        try:
            day_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            _log("mkdir_failed", camera=cam, error=type(exc).__name__)
            stop_event.wait(delay)
            continue
        source = sources[1] if (failures >= 3 and len(sources) > 1) else sources[0]
        pattern = day_dir / "%H-%M-%S.ts"
        cmd = build_ffmpeg_cmd(ffmpeg, source, pattern, segment_seconds)
        started_at = time.time()
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL,
                                    creationflags=NO_WINDOW)
        except OSError as exc:
            _log("spawn_failed", camera=cam, error=type(exc).__name__)
            failures += 1
            stop_event.wait(delay)
            continue
        _log("started", camera=cam, source="substream" if source == sources[0] else "fallback",
             day=str(today))
        using_fallback = len(sources) > 1 and source == sources[1]
        stall_timeout = int(cfg.get("stall_timeout_seconds") or 75)
        fallback_retry = int(cfg.get("fallback_retry_seconds") or 300)
        last_activity = _dir_activity(day_dir)
        last_change = time.time()
        restart_needed = False
        retry_substream = False
        while not stop_event.is_set():
            if proc.poll() is not None:
                break
            if datetime.date.today() != today:
                restart_needed = True
                _stop_proc(proc)
                break
            if using_fallback and (time.time() - started_at) >= fallback_retry:
                retry_substream = True
                _stop_proc(proc)
                break
            activity = _dir_activity(day_dir)
            if activity != last_activity:
                last_activity = activity
                last_change = time.time()
            elif time.time() - last_change >= stall_timeout:
                _log("stalled", camera=cam, idle=int(time.time() - last_change))
                restart_needed = True
                _stop_proc(proc)
                break
            stop_event.wait(5)
        runtime = time.time() - started_at
        if stop_event.is_set():
            _stop_proc(proc)
            break
        code = proc.poll()
        if retry_substream:
            failures = 0
            _log("retry_substream", camera=cam, runtime=int(runtime))
        elif restart_needed:
            failures += 1
            _log("restarted", camera=cam, code=code, runtime=int(runtime),
                 failures=failures)
        else:
            if runtime < 30:
                failures += 1
            else:
                failures = 0
            _log("exited", camera=cam, code=code, runtime=int(runtime),
                 failures=failures)
        stop_event.wait(delay)
    _log("stopped", camera=cam)


def run_recorder(cfg: dict) -> int:
    root = resolve_root(cfg)
    root.mkdir(parents=True, exist_ok=True)
    stop_event = threading.Event()
    threads = []
    for cam, conf in (cfg.get("cameras") or {}).items():
        t = threading.Thread(target=_record_camera,
                             args=(str(cam), conf or {}, root, cfg, stop_event),
                             daemon=True, name=f"rec-{cam}")
        t.start()
        threads.append(t)
    interval = int(cfg.get("cleanup_interval_seconds") or 3600)
    retention = int(cfg.get("retention_days") or 14)
    min_free = float(cfg.get("min_free_disk_ratio") or 0.15)
    last_cleanup = 0.0
    _log("service_started", root=str(root), cameras=list((cfg.get("cameras") or {}).keys()))
    try:
        while True:
            if time.time() - last_cleanup >= interval:
                result = cleanup_recordings(root, retention, min_free)
                _log("cleanup", **result)
                last_cleanup = time.time()
            time.sleep(5)
    except KeyboardInterrupt:
        pass
    finally:
        stop_event.set()
        for t in threads:
            t.join(timeout=15)
        _log("service_stopped")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Perekam arsip 14 hari CortexCam")
    parser.add_argument("--config", help="Path config JSON")
    parser.add_argument("--cleanup", action="store_true", help="Jalankan cleanup lalu keluar")
    parser.add_argument("--check", action="store_true", help="Tampilkan rencana tanpa eksekusi")
    args = parser.parse_args()
    cfg = load_config(args.config)
    root = resolve_root(cfg)
    if args.check:
        ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
        for cam, conf in (cfg.get("cameras") or {}).items():
            conf = conf or {}
            src = conf.get("substream") or conf.get("fallback")
            pattern = root / str(cam) / "%Y-%m-%d" / "%H-%M-%S.ts"
            print(json.dumps({
                "camera": cam,
                "source": src,
                "root": str(root),
                "pattern": str(pattern),
                "cmd": build_ffmpeg_cmd(ffmpeg, src, pattern,
                                        int(cfg.get("segment_seconds") or 600)),
            }, ensure_ascii=True))
        print(json.dumps({
            "retention_days": cfg.get("retention_days", 14),
            "min_free_disk_ratio": cfg.get("min_free_disk_ratio", 0.15),
            "disk_free_ratio": round(disk_free_ratio(root), 4),
        }, ensure_ascii=True))
        return 0
    if args.cleanup:
        result = cleanup_recordings(root, int(cfg.get("retention_days") or 14),
                                    float(cfg.get("min_free_disk_ratio") or 0.15))
        _log("cleanup", **result)
        print(json.dumps(result, ensure_ascii=True))
        return 0
    return run_recorder(cfg)


if __name__ == "__main__":
    raise SystemExit(main())
