"""Koordinator pusat pemicu (read-only).

Menggabungkan tiga aspek dalam satu siklus ringan:
- Deteksi api (core.fire_detection)
- Deteksi kenaikan air siaga 1-3 (core.water_detection)
- Pengamanan & anomali kamera (stream go2rtc mati/offline, akses di luar jadwal privasi CCTV)

Setiap pemicu disusun menjadi laporan insiden terstruktur, disimpan ke
logs/incident_pending.json (antrean persetujuan) dan logs/incident_reports.jsonl
(riwayat), dengan status guardrail BLOCKED_NEEDS_APPROVAL. Tidak ada aksi
eksternal yang dieksekusi sepihak.
"""

import json
import urllib.request
from datetime import datetime
from pathlib import Path

from core import daily_report
from core import guard
from core import logging_utils
from core import cctv_control
from core import fire_detection as fd
from core import water_detection as wd

BASE_DIR = Path(__file__).resolve().parent.parent
INCIDENT_PENDING = BASE_DIR / "logs" / "incident_pending.json"
INCIDENT_LOG = BASE_DIR / "logs" / "incident_reports.jsonl"
STREAMS_BACKUP = BASE_DIR / "config" / "go2rtc_streams_backup.json"
GO2RTC_API = "http://127.0.0.1:1984/api/streams"


def _load_json(path, default):
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, json.JSONDecodeError):
        return default
    return data if isinstance(data, (dict, list)) else default


def _save_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def rotate_log(path, max_bytes=2 * 1024 * 1024, keep_lines=500):
    """Pangkas file .jsonl agar tidak memenuhi disk Mini PC."""
    try:
        if not path.exists() or path.stat().st_size <= max_bytes:
            return
        lines = path.read_text(encoding="utf-8").splitlines()
        trimmed = lines[-keep_lines:]
        path.write_text("\n".join(trimmed) + ("\n" if trimmed else ""), encoding="utf-8")
    except OSError:
        pass


def _append_jsonl(path, record):
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        rotate_log(path)
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        pass


def _load_streams():
    streams = {}
    try:
        with urllib.request.urlopen(GO2RTC_API, timeout=3) as r:
            data = json.loads(r.read().decode("utf-8"))
        for name, info in (data or {}).items():
            producers = (info or {}).get("producers") or []
            if producers and producers[0].get("url"):
                streams[name] = producers[0]["url"]
    except Exception:
        streams = {}
    if not streams and STREAMS_BACKUP.exists():
        try:
            backup = json.loads(STREAMS_BACKUP.read_text(encoding="utf-8"))
            streams = dict(backup.get("streams") or {})
        except (OSError, ValueError, json.JSONDecodeError):
            streams = {}
    return streams


def _active_streams():
    try:
        with urllib.request.urlopen(GO2RTC_API, timeout=3) as r:
            data = json.loads(r.read().decode("utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def build_incident(trigger_type, level, camera, location, metrics=None, timestamp=None):
    return {
        "incident_id": "INC-" + datetime.now().strftime("%Y%m%d%H%M%S%f"),
        "trigger_type": trigger_type,
        "level": level,
        "camera": camera,
        "location": location,
        "timestamp": timestamp or datetime.now().isoformat(),
        "metrics": metrics or {},
        "guard_status": "BLOCKED_NEEDS_APPROVAL",
        "approval_required": True,
        "external_action": False,
    }


def save_incident(incident):
    pending = _load_json(INCIDENT_PENDING, {"incidents": []})
    incidents = pending.get("incidents", []) if isinstance(pending, dict) else []
    if not isinstance(incidents, list):
        incidents = []
    incidents.append(incident)
    pending = {"incidents": incidents, "updated_at": datetime.now().isoformat()}
    _save_json(INCIDENT_PENDING, pending)
    _append_jsonl(INCIDENT_LOG, incident)
    logging_utils.write_log("event_manager", {
        "status": "INCIDENT_RECORDED",
        "trigger_type": incident.get("trigger_type"),
        "level": incident.get("level"),
        "camera": incident.get("camera"),
    })
    return incident


def check_fire(streams):
    incidents = []
    for name, url in (streams or {}).items():
        try:
            insp = fd.inspect_source(url, max_frames=3)
        except Exception:
            continue
        if not insp.get("ok"):
            continue
        candidate_frames = insp.get("candidate_frames", [])
        if candidate_frames:
            incidents.append(build_incident(
                "API", "siaga_2", name, name,
                {"frames_analyzed": len(insp.get("frames", [])),
                 "candidate_count": len(candidate_frames)},
            ))
    return incidents


def check_water(streams):
    incidents = []
    for name, url in (streams or {}).items():
        try:
            insp = wd.inspect_source(url, max_frames=3)
        except Exception:
            continue
        if not insp.get("ok"):
            continue
        frame_count = insp.get("frame_candidate_count", 0)
        confirm = insp.get("confirm_frames", 2)
        if frame_count >= confirm:
            candidate_frames = insp.get("candidate_frames", [])
            highest = None
            for cf in candidate_frames:
                an = cf.get("analysis", {})
                if an.get("highest_level"):
                    highest = an["highest_level"]
            level = highest or "siaga_1_jalan"
            incidents.append(build_incident(
                "AIR", level, name, insp.get("camera_label", name),
                {"frames_analyzed": len(insp.get("frames", [])),
                 "frame_candidate_count": frame_count,
                 "confirm_frames": confirm},
            ))
    return incidents


def check_security(streams):
    incidents = []
    active = _active_streams()
    for name, url in (streams or {}).items():
        if name not in active:
            incidents.append(build_incident(
                "PENGAMANAN", "siaga_2", name, name,
                {"reason": "stream_offline"},
            ))
        try:
            if cctv_control.is_private_now(name) and name in active:
                incidents.append(build_incident(
                    "PENGAMANAN", "siaga_1", name, name,
                    {"reason": "privacy_window_stream_active"},
                ))
        except Exception:
            pass
    return incidents


def _daily_summary(incidents):
    return daily_report.incident_summary(incidents)


def run_cycle(streams=None):
    if streams is None:
        streams = _load_streams()
    incidents = []
    incidents += check_fire(streams)
    incidents += check_water(streams)
    incidents += check_security(streams)
    for inc in incidents:
        save_incident(inc)
    summary = _daily_summary(incidents)
    return {
        "ok": True,
        "incidents": incidents,
        "count": len(incidents),
        "daily_summary": summary,
    }


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description="Koordinator pusat pemicu (read-only)")
    parser.add_argument("--once", action="store_true", default=True)
    args = parser.parse_args(argv)
    result = run_cycle()
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
