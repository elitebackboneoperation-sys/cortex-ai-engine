"""Uji offline filter bahaya api/air Agent Oyyo.

Cakupan:
- validasi fire (2-3 frame, confidence >= 0.75)
- klasifikasi water level NORMAL/WASPADA/BAHAYA
- tolak glare, frame korup, percikan air
- cooldown per kamera
- catat false alarm ke logs/false_alarms.jsonl
- pesan darurat instan + kirim ke klien site + owner
"""

import datetime
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import core.logging_utils as lu
from core import hazard_filter, telegram_access

RESULTS = []


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond), detail))
    print(("PASS " if cond else "FAIL ") + name + (f"  [{detail}]" if detail and not cond else ""))


class FakeClient:
    def __init__(self):
        self.calls = []

    def send_message(self, chat_id, text):
        self.calls.append({"method": "sendMessage", "chat_id": str(chat_id), "text": text})
        return {"ok": True}

    def send_photo(self, chat_id, path, caption=""):
        self.calls.append({"method": "sendPhoto", "chat_id": str(chat_id), "path": str(path), "caption": caption})
        return {"ok": True}


def make_access(tmp):
    config = {
        "timezone_default": "Asia/Makassar",
        "rate_limit": {"messages_per_hour": 10, "apply_to": ["client"]},
        "clients": [
            {"chat_id": "999", "role": "owner", "site_id": "SITE-MINI-PC",
             "client_name": "Libriyan", "all_sites": True,
             "allowed_cameras": ["xiaomi_cam1", "xiaomi_cam2"]},
            {"chat_id": "555", "role": "client", "site_id": "SITE-001",
             "client_name": "Pak Andi", "allowed_cameras": ["xiaomi_cam1"]},
        ],
    }
    return telegram_access.TelegramAccess(config=config, env={},
                                         rate_path=Path(tmp) / "rate.json")


def run_suite():
    tmp_root = Path(tempfile.mkdtemp(prefix="oyyo_hazard_"))
    lu.LOGS_DIR = tmp_root / "logs"
    hazard_filter.FALSE_ALARM_LOG = lu.LOGS_DIR / "false_alarms.jsonl"
    hazard_filter.COOLDOWN_PATH = lu.LOGS_DIR / "hazard_cooldowns.json"

    # --- fire valid ---
    fire_ok = hazard_filter.evaluate({
        "kind": "fire", "camera": "xiaomi_cam1", "site_id": "SITE-001",
        "frames": [{"confidence": 0.9}, {"confidence": 0.8}, {"confidence": 0.85}],
        "now": datetime.datetime(2026, 12, 14, 14, 0),
    })
    check("HAZ-1 fire valid diterima", fire_ok.get("accepted") is True and fire_ok.get("alert") is True,
          str(fire_ok))
    check("HAZ-2 alasan fire valid", fire_ok.get("reason") == "VALID_FIRE", str(fire_ok))

    # --- fire kurang frame ---
    fire_low_frames = hazard_filter.evaluate({
        "kind": "fire", "camera": "xiaomi_cam1", "site_id": "SITE-001",
        "frames": [{"confidence": 0.9}],
        "now": datetime.datetime(2026, 12, 14, 14, 1),
    })
    check("HAZ-3 fire 1 frame ditolak", fire_low_frames.get("accepted") is False
          and fire_low_frames.get("reason") == "INSUFFICIENT_FRAMES", str(fire_low_frames))

    # --- fire confidence rendah ---
    fire_low_conf = hazard_filter.evaluate({
        "kind": "fire", "camera": "xiaomi_cam1", "site_id": "SITE-001",
        "frames": [{"confidence": 0.9}, {"confidence": 0.5}],
        "now": datetime.datetime(2026, 12, 14, 14, 2),
    })
    check("HAZ-4 fire confidence rendah ditolak",
          fire_low_conf.get("accepted") is False and fire_low_conf.get("reason") == "LOW_CONFIDENCE",
          str(fire_low_conf))

    # --- glare ditolak ---
    glare = hazard_filter.evaluate({
        "kind": "fire", "camera": "xiaomi_cam1", "site_id": "SITE-001",
        "frames": [{"confidence": 0.9}, {"confidence": 0.9}],
        "glare": True,
        "now": datetime.datetime(2026, 12, 14, 14, 3),
    })
    check("HAZ-5 glare ditolak", glare.get("accepted") is False and glare.get("reason") == "GLARE",
          str(glare))

    # --- frame korup ditolak ---
    corrupt = hazard_filter.evaluate({
        "kind": "fire", "camera": "xiaomi_cam1", "site_id": "SITE-001",
        "frames": [{"confidence": 0.9}, {"confidence": 0.9}],
        "corrupt": True,
        "now": datetime.datetime(2026, 12, 14, 14, 4),
    })
    check("HAZ-6 frame korup ditolak",
          corrupt.get("accepted") is False and corrupt.get("reason") == "CORRUPT_FRAME",
          str(corrupt))

    # --- water BAHAYA ---
    water_bad = hazard_filter.evaluate({
        "kind": "water_level", "camera": "xiaomi_cam1", "site_id": "SITE-001",
        "level": "BAHAYA", "stable": True,
        "now": datetime.datetime(2026, 12, 14, 14, 5),
    })
    check("HAZ-7 water BAHAYA diterima", water_bad.get("accepted") is True
          and water_bad.get("alert") is True and water_bad.get("level") == "BAHAYA",
          str(water_bad))

    (lu.LOGS_DIR / "hazard_cooldowns.json").write_text("{}", encoding="utf-8")
    # --- water WASPADA tidak alert ---
    water_warn = hazard_filter.evaluate({
        "kind": "water_level", "camera": "xiaomi_cam1", "site_id": "SITE-001",
        "level": "WASPADA", "stable": True,
        "now": datetime.datetime(2026, 12, 14, 14, 6),
    })
    check("HAZ-8 water WASPADA diterima tanpa alert",
          water_warn.get("accepted") is True and water_warn.get("alert") is False,
          str(water_warn))

    # --- splash ditolak ---
    splash = hazard_filter.evaluate({
        "kind": "water_level", "camera": "xiaomi_cam1", "site_id": "SITE-001",
        "level": "BAHAYA", "splash": True,
        "now": datetime.datetime(2026, 12, 14, 14, 7),
    })
    check("HAZ-9 splash ditolak", splash.get("accepted") is False
          and splash.get("reason") == "UNSTABLE_WATER", str(splash))

    # --- false alarm log ---
    log_path = hazard_filter.FALSE_ALARM_LOG
    lines = log_path.read_text(encoding="utf-8").splitlines() if log_path.exists() else []
    check("HAZ-10 false alarm tercatat", len(lines) >= 4, str(len(lines)))
    check("HAZ-11 log memuat alasan", any("LOW_CONFIDENCE" in line for line in lines))

    # --- cooldown ---
    first = hazard_filter.evaluate({
        "kind": "fire", "camera": "xiaomi_cam2", "site_id": "SITE-001",
        "frames": [{"confidence": 0.9}, {"confidence": 0.9}],
        "now": datetime.datetime(2026, 12, 14, 15, 0),
        "cooldown_minutes": 5,
    })
    check("HAZ-12 fire pertama diterima", first.get("accepted") is True, str(first))
    second = hazard_filter.evaluate({
        "kind": "fire", "camera": "xiaomi_cam2", "site_id": "SITE-001",
        "frames": [{"confidence": 0.9}, {"confidence": 0.9}],
        "now": datetime.datetime(2026, 12, 14, 15, 1),
        "cooldown_minutes": 5,
    })
    check("HAZ-13 cooldown menolak event kedua", second.get("accepted") is False
          and second.get("reason") == "COOLDOWN", str(second))

    # --- pesan darurat ---
    msg = hazard_filter.build_emergency_message({
        "kind": "fire", "camera": "xiaomi_cam1", "site_id": "SITE-001",
    }, now=datetime.datetime(2026, 12, 14, 14, 0))
    check("HAZ-14 pesan memuat judul api", "PERINGATAN DARURAT: API & ASAP TERDETEKSI!" in msg)
    check("HAZ-15 pesan memuat opsi klip", 'klip xiaomi_cam1' in msg and "WITA" in msg)

    # --- kirim darurat ---
    (lu.LOGS_DIR / "hazard_cooldowns.json").write_text("{}", encoding="utf-8")
    access = make_access(tmp_root)
    client = FakeClient()
    snapshot = tmp_root / "snap.jpg"
    snapshot.write_bytes(b"x")
    result = hazard_filter.send_emergency_alert({
        "kind": "fire", "camera": "xiaomi_cam1", "site_id": "SITE-001",
        "frames": [{"confidence": 0.9}, {"confidence": 0.9}], "accepted": True, "alert": True,
    }, client=client, access=access, snapshot_path=snapshot,
       now=datetime.datetime(2026, 12, 14, 14, 0))
    check("HAZ-16 alert terkirim", result.get("ok") is True and result.get("sent", 0) >= 2,
          str(result))
    check("HAZ-17 snapshot terkirim", any(c["method"] == "sendPhoto" for c in client.calls))
    check("HAZ-18 tembusan owner", any(c["chat_id"] == "999" for c in client.calls))

    # --- alias ---
    check("HAZ-19 alias filter_event", hazard_filter.filter_event({
        "kind": "fire", "camera": "xiaomi_cam1", "site_id": "SITE-001",
        "frames": [{"confidence": 0.9}, {"confidence": 0.9}],
        "now": datetime.datetime(2026, 12, 14, 16, 0),
    }).get("accepted") is True)
    check("HAZ-20 is_false_alarm", hazard_filter.is_false_alarm({
        "kind": "fire", "camera": "xiaomi_cam1", "site_id": "SITE-001",
        "frames": [{"confidence": 0.1}, {"confidence": 0.1}],
        "now": datetime.datetime(2026, 12, 14, 16, 1),
    }) is True)

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    print(f"\nRINGKASAN: {passed}/{len(RESULTS)} lulus")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(run_suite())
