"""Modul testbed deteksi api (read-only).

Modul ini hanya menganalisis frame lokal/video lokal dan menulis kandidat ke folder
lokal. Ia tidak mengirim apa pun ke Telegram, CCTV, atau layanan eksternal.

Alur:
1. Cek ketersediaan Pillow dan ffmpeg (terstruktur, tanpa crash).
2. Baca config/fire_detection.json.
3. Terima gambar tunggal, folder frame, atau video/RTSP lokal.
4. Untuk video/RTSP, gunakan core.media_clip.grab_frames (maksimal 3 frame).
5. Pre-filter di 320x240: piksel api, inti terang, kepadatan grid 4x4.
6. Jika kandidat ditemukan: simpan ke reports/fire_candidates/, catat log, dan tulis
   logs/fire_pending.json melalui core.guard.decide (status BLOCKED_NEEDS_APPROVAL).
7. Cooldown 10 menit per sumber.
"""

import datetime
import json
import re
import shutil
import time
from pathlib import Path

try:
    from PIL import Image
    _PIL_AVAILABLE = True
    _PIL_VERSION = getattr(Image, "__version__", "unknown")
except Exception:  # pragma: no cover - jalur tanpa Pillow
    Image = None
    _PIL_AVAILABLE = False
    _PIL_VERSION = None

from core import guard
from core import logging_utils
from core import media_clip
from core import report_policy

BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = BASE_DIR / "config" / "fire_detection.json"
CANDIDATE_DIR = BASE_DIR / "reports" / "fire_candidates"
PENDING_PATH = BASE_DIR / "logs" / "fire_pending.json"
COOLDOWN_PATH = BASE_DIR / "logs" / "fire_cooldowns.json"

IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png"}
DEFAULT_CONFIG = {
    "version": 1,
    "enabled": True,
    "max_frames": 3,
    "resize": [320, 240],
    "min_fire_ratio": 0.005,
    "min_bright_core_ratio": 0.001,
    "min_grid_hits": 3,
    "cooldown_minutes": 10,
    "vision_verify_enabled": False,
}


def dependency_status() -> dict:
    """Status Pillow dan ffmpeg, tanpa melempar exception."""
    ffmpeg_path = shutil.which("ffmpeg")
    return {
        "ok": bool(_PIL_AVAILABLE and ffmpeg_path),
        "pillow": {
            "available": bool(_PIL_AVAILABLE),
            "version": _PIL_VERSION,
        },
        "ffmpeg": {
            "available": bool(ffmpeg_path),
            "path": ffmpeg_path,
        },
    }


def _resolve_config(config=None):
    if isinstance(config, dict):
        merged = dict(DEFAULT_CONFIG)
        merged.update(config)
        return _validate_config(merged)
    return _load_config(config)


def _load_config(path=None):
    target = Path(path) if path else CONFIG_PATH
    try:
        data = json.loads(target.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, json.JSONDecodeError):
        return dict(DEFAULT_CONFIG)
    if not isinstance(data, dict):
        return dict(DEFAULT_CONFIG)
    merged = dict(DEFAULT_CONFIG)
    for key in DEFAULT_CONFIG:
        if key in data:
            merged[key] = data[key]
    return _validate_config(merged)


def _validate_config(cfg):
    result = dict(DEFAULT_CONFIG)
    result.update(cfg or {})
    resize = result.get("resize")
    if (not isinstance(resize, list) or len(resize) != 2 or
            any(isinstance(x, bool) or not isinstance(x, int) or x <= 0 for x in resize)):
        result["resize"] = [320, 240]
    try:
        max_frames = int(result.get("max_frames", 3))
    except (TypeError, ValueError):
        max_frames = 3
    result["max_frames"] = min(max(1, max_frames), 3)
    try:
        cooldown = int(result.get("cooldown_minutes", 10))
    except (TypeError, ValueError):
        cooldown = 10
    result["cooldown_minutes"] = max(1, cooldown)
    for key in ("min_fire_ratio", "min_bright_core_ratio"):
        try:
            result[key] = float(result.get(key, DEFAULT_CONFIG[key]))
        except (TypeError, ValueError):
            result[key] = DEFAULT_CONFIG[key]
    try:
        result["min_grid_hits"] = int(result.get("min_grid_hits", 3))
    except (TypeError, ValueError):
        result["min_grid_hits"] = 3
    if not isinstance(result.get("enabled"), bool):
        result["enabled"] = bool(result.get("enabled", True))
    if not isinstance(result.get("vision_verify_enabled"), bool):
        result["vision_verify_enabled"] = bool(result.get("vision_verify_enabled", False))
    return result


def load_config(path=None):
    """Baca config. Jika path None, pakai config/fire_detection.json."""
    return _load_config(path)


def check_dependencies():
    """Alias terbaca untuk dependency_status()."""
    return dependency_status()


def _safe_name(source):
    name = Path(str(source)).stem or "source"
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("._")
    return name or "source"


def _cooldown_state():
    try:
        data = json.loads(COOLDOWN_PATH.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _cooldown_active(source, now, minutes):
    last = _cooldown_state().get(str(source))
    try:
        last = float(last)
    except (TypeError, ValueError):
        return False, 0.0
    remaining = (last + minutes * 60) - now
    return remaining > 0, max(0.0, remaining)


def _save_cooldown(source, now):
    data = _cooldown_state()
    data[str(source)] = now
    COOLDOWN_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = COOLDOWN_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(COOLDOWN_PATH)


def _metrics_for_image(img, cfg):
    if not _PIL_AVAILABLE:
        raise RuntimeError("PILLOW_NOT_AVAILABLE")
    resize = (int(cfg["resize"][0]), int(cfg["resize"][1]))
    resized = img.convert("RGB").resize(resize, Image.BILINEAR)
    width, height = resized.size
    fire_pixels = 0
    bright_pixels = 0
    grid = set()
    grid_w = max(1, width // 4)
    grid_h = max(1, height // 4)
    for y in range(height):
        for x in range(width):
            red, green, blue = resized.getpixel((x, y))
            if red > 200 and red >= green and green >= blue and (red - blue) > 80:
                fire_pixels += 1
                grid.add((x // grid_w, y // grid_h))
            if red > 235 and green > 180:
                bright_pixels += 1
    total = width * height
    fire_ratio = fire_pixels / total if total else 0.0
    bright_ratio = bright_pixels / total if total else 0.0
    grid_hits = len(grid)
    is_candidate = (
        bool(cfg.get("enabled", True))
        and fire_ratio >= float(cfg.get("min_fire_ratio", 0.005))
        and bright_ratio >= float(cfg.get("min_bright_core_ratio", 0.001))
        and grid_hits >= int(cfg.get("min_grid_hits", 3))
    )
    return {
        "size": [width, height],
        "fire_pixels": fire_pixels,
        "fire_ratio": round(fire_ratio, 6),
        "bright_core_pixels": bright_pixels,
        "bright_core_ratio": round(bright_ratio, 6),
        "grid_hits": grid_hits,
        "is_candidate": bool(is_candidate),
        "thresholds": {
            "min_fire_ratio": cfg.get("min_fire_ratio"),
            "min_bright_core_ratio": cfg.get("min_bright_core_ratio"),
            "min_grid_hits": cfg.get("min_grid_hits"),
        },
    }


def _analyze_path(path, cfg):
    path = Path(path)
    try:
        with Image.open(path) as img:
            metrics = _metrics_for_image(img, cfg)
    except Exception as exc:
        return {
            "path": str(path),
            "ok": False,
            "reason": "IMAGE_OPEN_FAILED",
            "error": type(exc).__name__,
        }
    return {
        "path": str(path),
        "ok": True,
        "metrics": metrics,
        "is_candidate": bool(metrics.get("is_candidate")),
    }


def _save_candidate(img, source, index):
    CANDIDATE_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    safe = _safe_name(source)
    path = CANDIDATE_DIR / f"fire_candidate_{stamp}_{int(index):02d}_{safe}.jpg"
    img.save(path, "JPEG", quality=85)
    return path


def inspect_source(source, max_frames=None, config=None, ffmpeg=None, runner=None):
    """Analisis sumber tanpa efek samping (kecuali grab_frames menulis frame)."""
    cfg = _resolve_config(config)
    deps = dependency_status()
    if not _PIL_AVAILABLE:
        return {
            "ok": False,
            "reason": "PILLOW_NOT_AVAILABLE",
            "source": str(source),
            "dependencies": deps,
        }

    requested = cfg["max_frames"] if max_frames is None else max_frames
    try:
        requested = int(requested)
    except (TypeError, ValueError):
        requested = cfg["max_frames"]
    requested = min(max(1, requested), cfg["max_frames"], 3)

    source_path = Path(str(source))
    selected = []
    source_type = "unknown"

    if source_path.is_file() and source_path.suffix.lower() in IMAGE_SUFFIXES:
        selected = [source_path]
        source_type = "image"
    elif source_path.is_dir():
        images = sorted(
            p for p in source_path.iterdir()
            if p.is_file() and p.suffix.lower() in IMAGE_SUFFIXES
        )
        if not images:
            return {
                "ok": False,
                "reason": "NO_IMAGES_FOUND",
                "source": str(source),
                "dependencies": deps,
            }
        selected = images[:requested]
        source_type = "folder"
    else:
        if not deps["ffmpeg"]["available"] and ffmpeg is None:
            return {
                "ok": False,
                "reason": "FFMPEG_NOT_AVAILABLE",
                "source": str(source),
                "dependencies": deps,
            }
        frame_result = media_clip.grab_frames(
            source,
            count=requested,
            ffmpeg=ffmpeg,
            runner=runner,
            policy=None,
            timeout=60,
        )
        if not frame_result.get("ok"):
            return frame_result
        selected = [Path(p) for p in frame_result.get("paths", [])]
        if not selected:
            return {
                "ok": False,
                "reason": "NO_FRAMES_PRODUCED",
                "source": str(source),
                "dependencies": deps,
            }
        source_type = "video"

    frames = []
    candidate_frames = []
    for index, path in enumerate(selected):
        frame_result = _analyze_path(path, cfg)
        frames.append(frame_result)
        if frame_result.get("ok") and frame_result.get("is_candidate"):
            candidate_frames.append({
                "index": index,
                "path": str(path),
                "metrics": frame_result.get("metrics"),
            })

    return {
        "ok": True,
        "source": str(source),
        "source_type": source_type,
        "frames": frames,
        "candidate": bool(candidate_frames),
        "candidate_count": len(candidate_frames),
        "candidate_frames": candidate_frames,
        "dependencies": deps,
        "max_frames": requested,
        "config": cfg,
    }


def analyze_image(path, config=None):
    """Inspeksi satu gambar."""
    return inspect_source(path, max_frames=1, config=config)


def analyze_folder(folder, max_frames=3, config=None):
    """Inspeksi folder frame."""
    return inspect_source(folder, max_frames=max_frames, config=config)


def analyze_video(source, frames=3, config=None, ffmpeg=None, runner=None):
    """Inspeksi video/RTSP lokal via FFmpeg."""
    return inspect_source(source, max_frames=frames, config=config, ffmpeg=ffmpeg, runner=runner)


def run_detection(source, max_frames=None, config=None, dry_run=True, execute=False,
                  approve=False, ffmpeg=None, runner=None):
    """Jalankan satu pemeriksaan sumber dan, bila execute, simpan kandidat."""
    cfg = _resolve_config(config)
    deps = dependency_status()
    now = time.time()
    cd_minutes = int(cfg.get("cooldown_minutes", 10))

    if not cfg.get("enabled", True):
        return {
            "ok": True,
            "source": str(source),
            "dry_run": bool(dry_run),
            "execute": bool(execute),
            "approve": bool(approve),
            "skipped": "disabled_by_config",
            "dependency_status": deps,
            "cooldown_minutes": cd_minutes,
            "message": "Modul nonaktif lewat config.",
        }

    active, remaining = _cooldown_active(source, now, cd_minutes)
    if active:
        return {
            "ok": True,
            "source": str(source),
            "dry_run": bool(dry_run),
            "execute": bool(execute),
            "approve": bool(approve),
            "skipped": "cooldown_active",
            "remaining_seconds": round(remaining, 3),
            "dependency_status": deps,
            "cooldown_minutes": cd_minutes,
            "message": "Cooldown aktif; pemeriksaan dilewati.",
        }

    inspected = inspect_source(
        source, max_frames=max_frames, config=cfg, ffmpeg=ffmpeg, runner=runner
    )
    if not inspected.get("ok"):
        return inspected

    candidate = bool(inspected.get("candidate"))
    candidate_frames = inspected.get("candidate_frames", [])
    actions = {
        "candidate_saved": [],
        "logged": False,
        "pending_written": False,
        "decision": None,
    }

    if candidate and execute:
        saved = []
        for cf in candidate_frames:
            frame_path = Path(cf["path"])
            try:
                with Image.open(frame_path) as img:
                    out = _save_candidate(img, source, cf.get("index", 0))
                    saved.append(str(out))
            except Exception as exc:
                saved.append({"path": str(frame_path), "error": type(exc).__name__})
        actions["candidate_saved"] = saved

        try:
            logging_utils.write_log("fire_detection", {
                "source": str(source),
                "source_type": inspected.get("source_type"),
                "candidate_count": len(candidate_frames),
                "candidate_paths": saved,
                "frames": inspected.get("frames", []),
            })
            actions["logged"] = True
        except Exception:
            actions["logged"] = False

        decision = guard.decide(execute=True, approve=False, requires_approval=True)
        actions["decision"] = decision.status
        if decision.status == guard.BLOCKED_NEEDS_APPROVAL:
            pending = {
                "status": decision.status,
                "allowed": decision.allowed,
                "source": str(source),
                "source_type": inspected.get("source_type"),
                "created_at": datetime.datetime.now().isoformat(),
                "candidate_count": len(candidate_frames),
                "candidates": [
                    {
                        "frame_path": cf.get("path"),
                        "metrics": cf.get("metrics"),
                        "saved_path": saved[i] if i < len(saved) else None,
                    }
                    for i, cf in enumerate(candidate_frames)
                ],
                "requires_approval": True,
                "note": "Kandidat deteksi api menunggu persetujuan. Tidak ada alert eksternal yang dikirim.",
            }
            try:
                PENDING_PATH.parent.mkdir(parents=True, exist_ok=True)
                tmp = PENDING_PATH.with_suffix(".tmp")
                tmp.write_text(json.dumps(pending, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                tmp.replace(PENDING_PATH)
                actions["pending_written"] = True
            except OSError:
                actions["pending_written"] = False

        _save_cooldown(source, time.time())
    elif candidate:
        decision = guard.decide(execute=False, approve=False, requires_approval=True)
        actions["decision"] = decision.status

    result = {
        "ok": True,
        "source": str(source),
        "source_type": inspected.get("source_type"),
        "dry_run": bool(dry_run),
        "execute": bool(execute),
        "approve": bool(approve),
        "dependency_status": deps,
        "frames_analyzed": len(inspected.get("frames", [])),
        "candidate": candidate,
        "candidate_count": len(candidate_frames),
        "frames": inspected.get("frames", []),
        "actions": actions,
        "cooldown_minutes": cd_minutes,
    }
    if candidate:
        if execute:
            result["message"] = "Kandidat api terdeteksi dan disimpan untuk persetujuan."
        else:
            result["message"] = "Kandidat api terdeteksi (dry-run; tidak disimpan)."
    else:
        result["message"] = "Tidak ada kandidat api."
    return result


def main(argv=None):
    """Helper kecil untuk uji langsung modul."""
    import argparse

    parser = argparse.ArgumentParser(description="Uji modul deteksi api")
    parser.add_argument("--source", required=True)
    parser.add_argument("--max-frames", type=int, default=None)
    parser.add_argument("--execute", action="store_true", default=False)
    args = parser.parse_args(argv)
    result = run_detection(
        source=args.source,
        max_frames=args.max_frames,
        dry_run=not args.execute,
        execute=args.execute,
        approve=False,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
