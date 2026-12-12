#!/usr/bin/env python3
"""Pemantauan berkala deteksi api (read-only).

Jalankan via Task Scheduler tiap 10-30 menit:
  python scripts/fire_detection_monitor.py

Perilaku:
- Hanya menganalisis stream RTSP lokal dari config/go2rtc_streams_backup.json
  (atau API go2rtc bila tersedia).
- Memanggil core.fire_detection.run_detection(..., execute=True, approve=False).
- Kandidat disimpan ke reports/fire_candidates/ (lokal).
- core.guard.decide(execute=True, approve=False, requires_approval=True)
  menghasilkan BLOCKED_NEEDS_APPROVAL, sehingga tidak ada aksi eksternal otomatis.
- Menulis ringkasan ke logs/fire_monitor.jsonl dan logs/fire_pending.json (jika kandidat).
- Tidak pernah mengirim Telegram/WA/API pihak ketiga.

Tidak ada alert eksternal yang dikirim. Persetujuan Ebo tetap wajib untuk tindakan lanjut.
"""

import argparse
import json
import os
import sys
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import fire_detection as fd
from core.logging_utils import write_log

BACKUP_PATH = ROOT / "config" / "go2rtc_streams_backup.json"
GO2RTC_API = "http://127.0.0.1:1984/api/streams"
MONITOR_LOG = ROOT / "logs" / "fire_monitor.jsonl"
CONFIG_PATH = ROOT / "config" / "fire_detection.json"


def load_streams() -> dict[str, str]:
    """Ambil daftar stream aktif. Utamakan API go2rtc, fallback ke backup."""
    streams: dict[str, str] = {}
    try:
        with urllib.request.urlopen(GO2RTC_API, timeout=3) as r:
            data = json.loads(r.read().decode("utf-8"))
        for name, info in (data or {}).items():
            producers = (info or {}).get("producers") or []
            if producers and producers[0].get("url"):
                streams[name] = producers[0]["url"]
    except Exception:
        streams = {}
    if not streams and BACKUP_PATH.exists():
        try:
            backup = json.loads(BACKUP_PATH.read_text(encoding="utf-8"))
            streams = dict(backup.get("streams") or {})
        except (OSError, ValueError, json.JSONDecodeError):
            streams = {}
    return streams


def append_monitor_log(record: dict) -> None:
    try:
        MONITOR_LOG.parent.mkdir(parents=True, exist_ok=True)
        with MONITOR_LOG.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        pass


def run_once(cfg: dict) -> dict:
    deps = fd.dependency_status()
    if not deps.get("ok"):
        record = {
            "timestamp": datetime.now().isoformat(),
            "status": "DEPENDENCY_MISSING",
            "dependencies": deps,
        }
        append_monitor_log(record)
        write_log("fire_detection_monitor", record)
        return record

    streams = load_streams()
    if not streams:
        record = {
            "timestamp": datetime.now().isoformat(),
            "status": "NO_STREAMS",
        }
        append_monitor_log(record)
        write_log("fire_detection_monitor", record)
        return record

    results = []
    for name, url in streams.items():
        try:
            result = fd.run_detection(
                source=url,
                max_frames=cfg.get("max_frames"),
                dry_run=False,
                execute=True,
                approve=False,  # wajib False: tidak ada aksi eksternal otomatis
            )
            summary = {
                "stream": name,
                "url": url,
                "ok": bool(result.get("ok")),
                "candidate": bool(result.get("candidate")),
                "candidate_count": int(result.get("candidate_count", 0) or 0),
                "frames_analyzed": int(result.get("frames_analyzed", 0) or 0),
                "message": result.get("message"),
            }
            results.append(summary)
            append_monitor_log({
                "timestamp": datetime.now().isoformat(),
                "stream": name,
                "url": url,
                "candidate": summary["candidate"],
                "candidate_count": summary["candidate_count"],
                "frames_analyzed": summary["frames_analyzed"],
                "ok": summary["ok"],
            })
        except Exception as exc:  # satu stream gagal tidak menghentikan yang lain
            err = {"stream": name, "url": url, "error": type(exc).__name__}
            results.append(err)
            append_monitor_log({
                "timestamp": datetime.now().isoformat(),
                "stream": name,
                "url": url,
                "error": type(exc).__name__,
            })

    record = {
        "timestamp": datetime.now().isoformat(),
        "status": "OK",
        "streams": len(streams),
        "candidates": sum(1 for r in results if r.get("candidate")),
        "results": results,
    }
    write_log("fire_detection_monitor", {
        "status": "OK",
        "streams": len(streams),
        "candidates": record["candidates"],
    })
    return record


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Pemantauan berkala deteksi api (read-only)")
    parser.add_argument("--once", action="store_true", default=True, help="Satu putaran lalu keluar (default)")
    args = parser.parse_args(argv)

    cfg = fd.load_config(CONFIG_PATH)
    if not cfg.get("enabled", True):
        out = {"ok": True, "status": "DISABLED_BY_CONFIG", "message": "Modul nonaktif lewat config."}
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    record = run_once(cfg)
    print(json.dumps(record, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
