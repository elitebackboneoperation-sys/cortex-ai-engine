"""Modul deteksi kenaikan air (read-only).

Modul ini menganalisis frame lokal/video lokal dan menyimpan kandidat ke folder
lokal. Ia tidak mengirim apa pun ke layanan eksternal.

Deteksi gabungan:
1. Hilangnya visibilitas marka kontras/reflektor (tahan IR malam).
2. Perubahan tekstur/warna permukaan terhadap baseline kering.
3. Konfirmasi multi-frame agar tidak false positive oleh bayangan/kendaraan.

Zona ROI bertingkat (siaga_1_jalan, siaga_2_halaman, siaga_3_kritis) memakai
koordinat ternormalisasi (0.0-1.0) agar tidak terpengaruh resolusi stream.
"""

import datetime
import json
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
CONFIG_PATH = BASE_DIR / "config" / "water_detection.json"
CANDIDATE_DIR = BASE_DIR / "reports" / "water_candidates"
PENDING_PATH = BASE_DIR / "logs" / "water_pending.json"
BASELINE_PATH = BASE_DIR / "logs" / "water_baseline.json"
COOLDOWN_PATH = BASE_DIR / "logs" / "water_cooldowns.json"

IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png"}

DEFAULT_CONFIG = {
    "version": 1,
    "enabled": True,
    "max_frames": 3,
    "resize": [320, 240],
    "confirm_frames": 2,
    "cooldown_minutes": 10,
    "cameras": {
        "default": {
            "label": "Lokasi default",
            "zones": [
                {"id": "siaga_1_jalan", "label": "Jalan", "height_cm": 5, "roi": [0.0, 0.65, 1.0, 1.0]},
                {"id": "siaga_2_halaman", "label": "Halaman", "height_cm": 15, "roi": [0.0, 0.4, 1.0, 0.7]},
                {"id": "siaga_3_kritis", "label": "Kritis", "height_cm": 30, "roi": [0.0, 0.0, 1.0, 0.45]},
            ],
            "marker_min_pixels": 20,
            "marker_retention_ratio": 0.5,
            "color_shift_threshold": 25,
            "texture_diff_threshold": 0.12,
        }
    },
}


def dependency_status() -> dict:
    ffmpeg_path = shutil.which("ffmpeg")
    return {
        "ok": bool(_PIL_AVAILABLE and ffmpeg_path),
        "pillow": {"available": bool(_PIL_AVAILABLE), "version": _PIL_VERSION},
        "ffmpeg": {"available": bool(ffmpeg_path), "path": ffmpeg_path},
    }


def _validate_roi(roi):
    if (not isinstance(roi, list) or len(roi) != 4 or
            any(isinstance(x, bool) or not isinstance(x, (int, float)) for x in roi)):
        return [0.0, 0.0, 1.0, 1.0]
    x1, y1, x2, y2 = [float(v) for v in roi]
    x1 = min(max(0.0, x1), 1.0)
    y1 = min(max(0.0, y1), 1.0)
    x2 = min(max(0.0, x2), 1.0)
    y2 = min(max(0.0, y2), 1.0)
    if x2 <= x1 or y2 <= y1:
        return [0.0, 0.0, 1.0, 1.0]
    return [x1, y1, x2, y2]


def _validate_zone(zone):
    if not isinstance(zone, dict):
        return None
    zid = str(zone.get("id") or "").strip()
    if not zid:
        return None
    try:
        height = int(zone.get("height_cm", 0))
    except (TypeError, ValueError):
        height = 0
    return {
        "id": zid,
        "label": str(zone.get("label") or zid),
        "height_cm": max(0, height),
        "roi": _validate_roi(zone.get("roi")),
    }


def _validate_camera(cam):
    if not isinstance(cam, dict):
        return None
    zones = []
    for z in (cam.get("zones") or []):
        vz = _validate_zone(z)
        if vz is not None:
            zones.append(vz)
    if not zones:
        return None
    try:
        marker_min = int(cam.get("marker_min_pixels", 20))
    except (TypeError, ValueError):
        marker_min = 20
    try:
        marker_ret = float(cam.get("marker_retention_ratio", 0.5))
    except (TypeError, ValueError):
        marker_ret = 0.5
    try:
        color_shift = float(cam.get("color_shift_threshold", 25))
    except (TypeError, ValueError):
        color_shift = 25.0
    try:
        texture_diff = float(cam.get("texture_diff_threshold", 0.12))
    except (TypeError, ValueError):
        texture_diff = 0.12
    return {
        "label": str(cam.get("label") or "Lokasi"),
        "zones": zones,
        "marker_min_pixels": max(1, marker_min),
        "marker_retention_ratio": min(max(0.0, marker_ret), 1.0),
        "color_shift_threshold": max(0.0, color_shift),
        "texture_diff_threshold": max(0.0, texture_diff),
    }


def _validate_config(cfg):
    result = dict(DEFAULT_CONFIG)
    if isinstance(cfg, dict):
        for key in ("version", "enabled", "max_frames", "resize", "confirm_frames", "cooldown_minutes"):
            if key in cfg:
                result[key] = cfg[key]
    # enabled
    if not isinstance(result.get("enabled"), bool):
        result["enabled"] = bool(result.get("enabled", True))
    # max_frames
    try:
        mf = int(result.get("max_frames", 3))
    except (TypeError, ValueError):
        mf = 3
    result["max_frames"] = min(max(1, mf), 3)
    # confirm_frames
    try:
        cf = int(result.get("confirm_frames", 2))
    except (TypeError, ValueError):
        cf = 2
    result["confirm_frames"] = min(max(1, cf), result["max_frames"])
    # cooldown
    try:
        cd = int(result.get("cooldown_minutes", 10))
    except (TypeError, ValueError):
        cd = 10
    result["cooldown_minutes"] = max(1, cd)
    # resize
    resize = result.get("resize")
    if (not isinstance(resize, list) or len(resize) != 2 or
            any(isinstance(x, bool) or not isinstance(x, int) or x <= 0 for x in resize)):
        result["resize"] = [320, 240]
    # cameras
    cameras = {}
    raw_cameras = cfg.get("cameras") if isinstance(cfg, dict) else None
    if isinstance(raw_cameras, dict):
        for cid, cam in raw_cameras.items():
            vcam = _validate_camera(cam)
            if vcam is not None:
                cameras[str(cid)] = vcam
    if not cameras:
        cameras = {k: _validate_camera(v) for k, v in DEFAULT_CONFIG["cameras"].items()}
        cameras = {k: v for k, v in cameras.items() if v is not None}
    result["cameras"] = cameras
    return result


def _load_config(path=None):
    target = Path(path) if path else CONFIG_PATH
    try:
        data = json.loads(target.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, json.JSONDecodeError):
        return dict(DEFAULT_CONFIG)
    if not isinstance(data, dict):
        return dict(DEFAULT_CONFIG)
    merged = dict(DEFAULT_CONFIG)
    for key in ("version", "enabled", "max_frames", "resize", "confirm_frames", "cooldown_minutes"):
        if key in data:
            merged[key] = data[key]
    if "cameras" in data:
        merged["cameras"] = data["cameras"]
    return _validate_config(merged)


def _resolve_config(config=None):
    if isinstance(config, dict):
        merged = dict(DEFAULT_CONFIG)
        merged.update(config)
        return _validate_config(merged)
    return _load_config(config)


def load_config(path=None):
    return _load_config(path)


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


def _load_baseline():
    try:
        data = json.loads(BASELINE_PATH.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_baseline(data):
    BASELINE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = BASELINE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(BASELINE_PATH)


def _zone_crop(img, roi):
    w, h = img.size
    x1, y1, x2, y2 = roi
    box = (int(x1 * w), int(y1 * h), int(x2 * w), int(y2 * h))
    if box[2] <= box[0] or box[3] <= box[1]:
        return img
    return img.crop(box)


def _count_markers(img_zone, cfg):
    count = 0
    for x in range(img_zone.width):
        for y in range(img_zone.height):
            r, g, b = img_zone.getpixel((x, y))
            if min(r, g, b) >= 200 and (max(r, g, b) - min(r, g, b)) <= 40:
                count += 1
    return count


def _mean_rgb(img_zone):
    n = img_zone.width * img_zone.height
    sr = sg = sb = 0
    for x in range(img_zone.width):
        for y in range(img_zone.height):
            r, g, b = img_zone.getpixel((x, y))
            sr += r
            sg += g
            sb += b
    if n == 0:
        return [0.0, 0.0, 0.0]
    return [sr / n, sg / n, sb / n]


def _baseline_for_image(img, camera_cfg):
    base = {}
    for zone in camera_cfg["zones"]:
        crop = _zone_crop(img, zone["roi"]).convert("RGB")
        resize = (min(crop.width, 80), min(crop.height, 60))
        crop = crop.resize(resize)
        base[zone["id"]] = {
            "marker_count": _count_markers(crop, camera_cfg),
            "mean_rgb": _mean_rgb(crop),
        }
    return base


def calibrate_baseline(source, camera_id=None, config=None):
    """Kalibrasi baseline dari 1 snapshot kondisi kering."""
    cfg = _resolve_config(config)
    camera_id = camera_id or "default"
    if camera_id not in cfg["cameras"]:
        camera_id = next(iter(cfg["cameras"]))
    camera_cfg = cfg["cameras"][camera_id]
    deps = dependency_status()
    if not deps["ok"]:
        return {"ok": False, "reason": "DEPENDENCY_MISSING", "dependencies": deps}

    path = Path(str(source))
    if path.is_file() and path.suffix.lower() in IMAGE_SUFFIXES:
        try:
            with Image.open(path) as img:
                img = img.convert("RGB")
                base = _baseline_for_image(img, camera_cfg)
        except Exception as exc:
            return {"ok": False, "reason": "IMAGE_OPEN_FAILED", "error": type(exc).__name__}
    else:
        if not deps["ffmpeg"]["available"]:
            return {"ok": False, "reason": "FFMPEG_NOT_AVAILABLE", "dependencies": deps}
        frame_result = media_clip.grab_frames(source, count=1, policy=None, timeout=60)
        if not frame_result.get("ok"):
            return frame_result
        paths = frame_result.get("paths", [])
        if not paths:
            return {"ok": False, "reason": "NO_FRAMES_PRODUCED"}
        try:
            with Image.open(paths[0]) as img:
                img = img.convert("RGB")
                base = _baseline_for_image(img, camera_cfg)
        except Exception as exc:
            return {"ok": False, "reason": "IMAGE_OPEN_FAILED", "error": type(exc).__name__}

    all_base = _load_baseline()
    all_base[camera_id] = base
    _save_baseline(all_base)
    return {"ok": True, "camera": camera_id, "label": camera_cfg["label"], "baseline": base}


def _analyze_image(img, camera_cfg, baseline_cam):
    zones_result = []
    frame_candidate = False
    highest_level = None
    level_order = {"siaga_1_jalan": 1, "siaga_2_halaman": 2, "siaga_3_kritis": 3}
    for zone in camera_cfg["zones"]:
        crop = _zone_crop(img, zone["roi"]).convert("RGB")
        resize = (min(crop.width, 80), min(crop.height, 60))
        crop = crop.resize(resize)
        marker_count = _count_markers(crop, camera_cfg)
        mean_rgb = _mean_rgb(crop)
        base = (baseline_cam or {}).get(zone["id"])
        marker_lost = False
        texture_changed = False
        if base is not None:
            base_markers = base.get("marker_count", 0)
            if base_markers >= camera_cfg["marker_min_pixels"]:
                if marker_count < base_markers * camera_cfg["marker_retention_ratio"]:
                    marker_lost = True
            base_mean = base.get("mean_rgb", [0, 0, 0])
            diff = sum(abs(mean_rgb[i] - base_mean[i]) for i in range(3)) / 3.0
            if diff >= camera_cfg["color_shift_threshold"]:
                texture_changed = True
        water_sign = marker_lost or texture_changed
        if water_sign:
            frame_candidate = True
            if highest_level is None or level_order.get(zone["id"], 0) > level_order.get(highest_level, 0):
                highest_level = zone["id"]
        zones_result.append({
            "zone": zone["id"],
            "label": zone["label"],
            "height_cm": zone["height_cm"],
            "marker_count": marker_count,
            "mean_rgb": [round(v, 2) for v in mean_rgb],
            "marker_lost": marker_lost,
            "texture_changed": texture_changed,
            "water_sign": water_sign,
        })
    return {
        "zones": zones_result,
        "frame_candidate": frame_candidate,
        "highest_level": highest_level,
    }


def inspect_source(source, camera_id=None, max_frames=None, config=None, ffmpeg=None, runner=None):
    cfg = _resolve_config(config)
    deps = dependency_status()
    if not _PIL_AVAILABLE:
        return {"ok": False, "reason": "PILLOW_NOT_AVAILABLE", "source": str(source), "dependencies": deps}

    camera_id = camera_id or "default"
    if camera_id not in cfg["cameras"]:
        camera_id = next(iter(cfg["cameras"]))
    camera_cfg = cfg["cameras"][camera_id]
    baseline_all = _load_baseline()
    baseline_cam = baseline_all.get(camera_id)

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
        images = sorted(p for p in source_path.iterdir() if p.is_file() and p.suffix.lower() in IMAGE_SUFFIXES)
        if not images:
            return {"ok": False, "reason": "NO_IMAGES_FOUND", "source": str(source), "dependencies": deps}
        selected = images[:requested]
        source_type = "folder"
    else:
        if not deps["ffmpeg"]["available"] and ffmpeg is None:
            return {"ok": False, "reason": "FFMPEG_NOT_AVAILABLE", "source": str(source), "dependencies": deps}
        frame_result = media_clip.grab_frames(source, count=requested, ffmpeg=ffmpeg, runner=runner, policy=None, timeout=60)
        if not frame_result.get("ok"):
            return frame_result
        selected = [Path(p) for p in frame_result.get("paths", [])]
        if not selected:
            return {"ok": False, "reason": "NO_FRAMES_PRODUCED", "source": str(source), "dependencies": deps}
        source_type = "video"

    frames = []
    candidate_frames = []
    for index, path in enumerate(selected):
        try:
            with Image.open(path) as img:
                img = img.convert("RGB")
                resized = img.resize((int(cfg["resize"][0]), int(cfg["resize"][1])), Image.BILINEAR)
                analysis = _analyze_image(resized, camera_cfg, baseline_cam)
        except Exception as exc:
            frames.append({"path": str(path), "ok": False, "reason": "IMAGE_OPEN_FAILED", "error": type(exc).__name__})
            continue
        frames.append({"path": str(path), "ok": True, "analysis": analysis, "is_candidate": bool(analysis["frame_candidate"])})
        if analysis["frame_candidate"]:
            candidate_frames.append({"index": index, "path": str(path), "analysis": analysis})

    return {
        "ok": True,
        "source": str(source),
        "source_type": source_type,
        "camera": camera_id,
        "camera_label": camera_cfg["label"],
        "frames": frames,
        "frame_candidate_count": sum(1 for f in frames if f.get("is_candidate")),
        "candidate_frames": candidate_frames,
        "dependencies": deps,
        "max_frames": requested,
        "confirm_frames": cfg["confirm_frames"],
        "baseline_available": bool(baseline_cam),
    }


def run_detection(source, camera_id=None, max_frames=None, config=None, dry_run=True, execute=False, approve=False, ffmpeg=None, runner=None):
    cfg = _resolve_config(config)
    deps = dependency_status()
    now = time.time()
    cd_minutes = int(cfg.get("cooldown_minutes", 10))

    if not cfg.get("enabled", True):
        return {"ok": True, "source": str(source), "dry_run": bool(dry_run), "execute": bool(execute), "approve": bool(approve),
                "skipped": "disabled_by_config", "dependency_status": deps, "cooldown_minutes": cd_minutes,
                "message": "Modul nonaktif lewat config."}

    active, remaining = _cooldown_active(source, now, cd_minutes)
    if active:
        return {"ok": True, "source": str(source), "dry_run": bool(dry_run), "execute": bool(execute), "approve": bool(approve),
                "skipped": "cooldown_active", "remaining_seconds": round(remaining, 3), "dependency_status": deps,
                "cooldown_minutes": cd_minutes, "message": "Cooldown aktif; pemeriksaan dilewati."}

    inspected = inspect_source(source, camera_id=camera_id, max_frames=max_frames, config=cfg, ffmpeg=ffmpeg, runner=runner)
    if not inspected.get("ok"):
        return inspected

    frame_candidate_count = inspected.get("frame_candidate_count", 0)
    confirm_frames = int(inspected.get("confirm_frames", cfg.get("confirm_frames", 2)))
    candidate = frame_candidate_count >= confirm_frames
    candidate_frames = inspected.get("candidate_frames", []) if candidate else []

    actions = {"candidate_saved": [], "logged": False, "pending_written": False, "decision": None}

    if candidate and execute:
        saved = []
        for cf in candidate_frames:
            frame_path = Path(cf["path"])
            try:
                with Image.open(frame_path) as img:
                    out_dir = CANDIDATE_DIR
                    out_dir.mkdir(parents=True, exist_ok=True)
                    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
                    out = out_dir / f"water_candidate_{stamp}_{int(cf.get('index', 0)):02d}.jpg"
                    img.convert("RGB").save(out, "JPEG", quality=85)
                    saved.append(str(out))
            except Exception as exc:
                saved.append({"path": str(frame_path), "error": type(exc).__name__})
        actions["candidate_saved"] = saved

        try:
            logging_utils.write_log("water_detection", {
                "source": str(source),
                "camera": inspected.get("camera"),
                "source_type": inspected.get("source_type"),
                "candidate_count": len(candidate_frames),
                "frames_analyzed": len(inspected.get("frames", [])),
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
                "camera": inspected.get("camera"),
                "camera_label": inspected.get("camera_label"),
                "source_type": inspected.get("source_type"),
                "created_at": datetime.datetime.now().isoformat(),
                "candidate_count": len(candidate_frames),
                "requires_approval": True,
                "note": "Kandidat kenaikan air menunggu persetujuan. Tidak ada alert eksternal yang dikirim.",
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

    highest_levels = []
    for cf in candidate_frames:
        an = cf.get("analysis", {})
        if an.get("highest_level"):
            highest_levels.append(an["highest_level"])

    result = {
        "ok": True,
        "source": str(source),
        "camera": inspected.get("camera"),
        "camera_label": inspected.get("camera_label"),
        "source_type": inspected.get("source_type"),
        "dry_run": bool(dry_run),
        "execute": bool(execute),
        "approve": bool(approve),
        "dependency_status": deps,
        "frames_analyzed": len(inspected.get("frames", [])),
        "frame_candidate_count": frame_candidate_count,
        "confirm_frames": confirm_frames,
        "candidate": candidate,
        "candidate_count": len(candidate_frames),
        "highest_level": highest_levels[0] if highest_levels else None,
        "actions": actions,
        "cooldown_minutes": cd_minutes,
        "baseline_available": inspected.get("baseline_available", False),
    }
    if candidate:
        if execute:
            result["message"] = "Kandidat kenaikan air terdeteksi dan disimpan untuk persetujuan."
        else:
            result["message"] = "Kandidat kenaikan air terdeteksi (dry-run; tidak disimpan)."
    else:
        result["message"] = "Tidak ada kandidat kenaikan air."
    return result


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description="Uji modul deteksi kenaikan air")
    parser.add_argument("--source", required=True)
    parser.add_argument("--camera", default=None)
    parser.add_argument("--calibrate", action="store_true", default=False)
    parser.add_argument("--max-frames", type=int, default=None)
    parser.add_argument("--dry-run", dest="dry_run", action="store_true", default=True)
    parser.add_argument("--execute", action="store_true", default=False)
    parser.add_argument("--approve", action="store_true", default=False)
    args = parser.parse_args(argv)

    if args.calibrate:
        res = calibrate_baseline(args.source, camera_id=args.camera)
        print(json.dumps(res, ensure_ascii=False, indent=2, default=str))
        return 0 if res.get("ok") else 1

    result = run_detection(
        source=args.source,
        camera_id=args.camera,
        max_frames=args.max_frames,
        dry_run=bool(args.dry_run) and not bool(args.execute),
        execute=bool(args.execute),
        approve=bool(args.approve),
    )
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
