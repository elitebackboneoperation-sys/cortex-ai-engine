"""Pemotong klip dan pengambil frame dari stream, dijaga core/report_policy.py.

Aturan:
- Durasi klip 10-15 detik. Di luar itu ditolak sebelum ffmpeg dipanggil.
- Frame maksimal 3 per pengambilan. Lebih dari itu ditolak.
- Modul ini hanya menulis ke folder lokal. Tidak mengirim apa pun ke klien.
- Semua perintah dibangun sebagai daftar argumen, tanpa shell.
- `runner` bisa disuntik saat uji, supaya ffmpeg tidak benar-benar dijalankan.
"""

import os
import shutil
import subprocess
from pathlib import Path

from core import report_policy

BASE_DIR = Path(__file__).resolve().parent.parent
CLIP_DIR = BASE_DIR / "reports" / "clips"
FRAME_DIR = BASE_DIR / "reports" / "frames"
DEFAULT_SECONDS = 12
DEFAULT_GAP = 2


class MediaError(RuntimeError):
    """Perintah media gagal atau tidak tersedia."""


NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def _default_runner(cmd, timeout):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                          creationflags=NO_WINDOW)


def _resolve(ffmpeg, name="ffmpeg"):
    if ffmpeg:
        return ffmpeg
    return shutil.which(name)


def clip_command(ffmpeg, source, out_path, seconds):
    """Perintah ffmpeg untuk satu klip MP4 dengan audio AAC.

    Video di-encode libx264/yuv420p agar Telegram memutar sebagai video penuh.
    Audio asli kamera dipakai bila ada; bila tidak ada, disuntik audio hening
    (anullsrc) agar berkas tetap memiliki track audio AAC.
    """
    return [
        ffmpeg, "-hide_banner", "-loglevel", "error",
        "-rtsp_transport", "tcp",
        "-use_wallclock_as_timestamps", "1",
        "-i", str(source),
        "-f", "lavfi",
        "-i", "anullsrc=channel_layout=mono:sample_rate=44100",
        "-t", str(int(seconds)),
        "-map", "0:v:0",
        "-map", "0:a?",
        "-map", "1:a",
        "-c:v", "libx264",
        "-preset", "veryfast",
        "-pix_fmt", "yuv420p",
        "-c:a", "aac",
        "-b:a", "64k",
        "-movflags", "+faststart",
        "-y", str(out_path),
    ]


def frame_command(ffmpeg, source, out_dir, count, gap=DEFAULT_GAP):
    """Perintah ffmpeg untuk beberapa frame. Nama berkas berurutan.

    Frame dipotong ke resolusi standar (640x480) agar ringan untuk laporan.
    """
    pattern = str(Path(out_dir) / "frame_%03d.jpg")
    return [
        ffmpeg, "-hide_banner", "-loglevel", "error",
        "-rtsp_transport", "tcp",
        "-i", str(source),
        "-vf", f"fps=1/{int(gap)}",
        "-vf", f"fps=1/{int(gap)},scale=640:-2",
        "-s", "640x480",
        "-frames:v", str(int(count)),
        "-q:v", "3",
        "-y", pattern,
    ]


def cut_clip(source, seconds=DEFAULT_SECONDS, out_path=None, runner=None,
             ffmpeg=None, policy=None, timeout=None):
    """Potong klip dari stream. Kembalikan hasil, tanpa mengirim ke siapa pun."""
    verdict = report_policy.check_clip(seconds, policy)
    if not verdict["ok"]:
        return {"ok": False, "reason": verdict["reason"], "sent": False}
    binary = _resolve(ffmpeg)
    if not binary:
        return {"ok": False, "reason": "FFMPEG_NOT_FOUND", "sent": False}
    target = Path(out_path) if out_path else CLIP_DIR / f"clip-{int(seconds)}s.mp4"
    target.parent.mkdir(parents=True, exist_ok=True)
    cmd = clip_command(binary, source, target, seconds)
    run = runner or _default_runner
    try:
        result = run(cmd, timeout or int(seconds) * 4 + 20)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "reason": "FFMPEG_FAILED", "error": type(exc).__name__,
                "sent": False}
    code = getattr(result, "returncode", 1)
    if code != 0:
        return {"ok": False, "reason": "FFMPEG_FAILED", "code": code, "sent": False}
    if not target.exists() or target.stat().st_size == 0:
        return {"ok": False, "reason": "OUTPUT_EMPTY", "sent": False}
    return {
        "ok": True,
        "reason": "CLIP_READY",
        "path": str(target),
        "bytes": target.stat().st_size,
        "seconds": int(seconds),
        "sent": False,
    }


def grab_frames(source, count=3, out_dir=None, gap=DEFAULT_GAP, runner=None,
                ffmpeg=None, policy=None, timeout=60):
    """Ambil beberapa frame dari stream. Maksimal 3 per pengambilan."""
    verdict = report_policy.check_frames(count, policy)
    if not verdict["ok"]:
        return {"ok": False, "reason": verdict["reason"], "paths": [], "sent": False}
    binary = _resolve(ffmpeg)
    if not binary:
        return {"ok": False, "reason": "FFMPEG_NOT_FOUND", "paths": [], "sent": False}
    folder = Path(out_dir) if out_dir else FRAME_DIR
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.glob("frame_*.jpg"):
        old.unlink()
    cmd = frame_command(binary, source, folder, count, gap)
    run = runner or _default_runner
    try:
        result = run(cmd, timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "reason": "FFMPEG_FAILED", "error": type(exc).__name__,
                "paths": [], "sent": False}
    code = getattr(result, "returncode", 1)
    if code != 0:
        return {"ok": False, "reason": "FFMPEG_FAILED", "code": code, "paths": [], "sent": False}
    paths = sorted(str(p) for p in folder.glob("frame_*.jpg") if p.stat().st_size > 0)
    if not paths:
        return {"ok": False, "reason": "OUTPUT_EMPTY", "paths": [], "sent": False}
    return {"ok": True, "reason": "FRAMES_READY", "paths": paths, "sent": False}


def probe_duration(path, runner=None, ffprobe=None):
    """Durasi berkas dalam detik. None bila ffprobe tidak ada atau gagal."""
    binary = _resolve(ffprobe, "ffprobe")
    if not binary or not Path(path).exists():
        return None
    cmd = [binary, "-v", "error", "-show_entries", "format=duration",
           "-of", "default=nw=1:nk=1", str(path)]
    run = runner or _default_runner
    try:
        result = run(cmd, 15)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if getattr(result, "returncode", 1) != 0:
        return None
    try:
        return round(float(str(getattr(result, "stdout", "")).strip()), 2)
    except ValueError:
        return None


def describe(result, policy=None):
    """Satu paragraf pendek untuk laporan. Tanpa alamat stream."""
    if not result.get("ok"):
        return f"GAGAL: {result.get('reason')}"
    if "paths" in result:
        return f"{len(result['paths'])} frame siap di {Path(result['paths'][0]).parent}"
    durasi = result.get("seconds", "-")
    return f"Klip {durasi} detik siap ({result.get('bytes', 0)} byte), belum dikirim"
