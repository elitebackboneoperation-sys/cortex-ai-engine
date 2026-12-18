"""Uji terarah modul core/hybrid_recorder.py (offline).

Jalankan: pytest tests/test_hybrid_recorder.py   atau   python tests/test_hybrid_recorder.py
"""

import datetime
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import hybrid_recorder as hr

RESULTS = []


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond), detail))
    print(("PASS " if cond else "FAIL ") + name +
          (f"  [{detail}]" if detail and not cond else ""))


def _tmp_paths():
    d = Path(tempfile.mkdtemp())
    pending = d / "pending.json"
    schedule = d / "schedule.json"
    return d, pending, schedule


def test_default_duration_is_10s():
    assert hr.normalize_duration(None) == hr.DEFAULT_CLIP_SECONDS == 10


def test_normalize_duration_variants():
    assert hr.normalize_duration(15) == 15
    assert hr.normalize_duration("30") == 30
    assert hr.normalize_duration("2 menit") == 120
    assert hr.normalize_duration(0) == 10


def test_classify_clip():
    assert hr.classify_clip(10) == "auto"
    assert hr.classify_clip(20) == "auto"
    assert hr.classify_clip(21) == "pending"
    assert hr.classify_clip(60) == "pending"


def test_auto_approve_le_20s_and_default_10s():
    d, pending, schedule = _tmp_paths()
    r = hr.request_clip("xiaomi_cam1", "user_001", pending_path=pending,
                        schedule_path=schedule)
    assert r["ok"] is True
    assert r["status"] == "AUTO_APPROVED"
    assert r["requires_approval"] is False
    assert r["duration"] == 10

    r2 = hr.request_clip("xiaomi_cam1", "user_001", duration=15,
                         pending_path=pending, schedule_path=schedule)
    assert r2["status"] == "AUTO_APPROVED"
    assert r2["duration"] == 15

    r3 = hr.request_clip("xiaomi_cam1", "user_001", duration=20,
                         pending_path=pending, schedule_path=schedule)
    assert r3["status"] == "AUTO_APPROVED"
    assert r3["duration"] == 20


def test_pending_approval_gt_20s():
    d, pending, schedule = _tmp_paths()
    r = hr.request_clip("xiaomi_cam1", "user_001", duration=25,
                        pending_path=pending, schedule_path=schedule)
    assert r["ok"] is True
    assert r["status"] == "PENDING_APPROVAL"
    assert r["requires_approval"] is True
    assert r["duration"] == 25
    assert r["request_id"]

    pending_list = hr.get_pending(pending_path=pending)
    assert len(pending_list) == 1
    assert pending_list[0]["id"] == r["request_id"]

    # approve
    ar = hr.approve_clip(r["request_id"], pending_path=pending)
    assert ar["ok"] is True
    assert ar["status"] == "APPROVED"

    # reject path
    d2, pending2, schedule2 = _tmp_paths()
    r2 = hr.request_clip("xiaomi_cam1", "user_001", duration=30,
                         pending_path=pending2, schedule_path=schedule2)
    rr = hr.reject_clip(r2["request_id"], pending_path=pending2)
    assert rr["ok"] is True
    assert rr["status"] == "REJECTED"


def test_blocked_schedule():
    d, pending, schedule = _tmp_paths()
    now = datetime.datetime(2026, 12, 14, 23, 30)  # 23:30
    hr.add_cam_schedule("xiaomi_cam1", "22:00", "06:00", path=schedule)
    assert hr.is_camera_blocked("xiaomi_cam1", "user_001", now=now, path=schedule) is True
    assert hr.is_camera_allowed("xiaomi_cam1", "user_001", now=now, path=schedule) is False

    r = hr.request_clip("xiaomi_cam1", "user_001", duration=10, now=now,
                        pending_path=pending, schedule_path=schedule)
    assert r["ok"] is False
    assert r["status"] == "BLOCKED_SCHEDULE"

    # di luar jadwal tidak blokir
    now2 = datetime.datetime(2026, 12, 14, 12, 0)
    assert hr.is_camera_blocked("xiaomi_cam1", "user_001", now=now2, path=schedule) is False


def test_parse_cam_schedule_text():
    p = hr.parse_cam_schedule_text("/cam_schedule xiaomi_cam1 off 22:00-06:00")
    assert p is not None
    assert p["camera_id"] == "xiaomi_cam1"
    assert p["off_start"] == "22:00"
    assert p["off_end"] == "06:00"


def test_cleanup_old_recordings_enough_space():
    d = Path(tempfile.mkdtemp())
    # empty dir -> enough space (disk besar)
    res = hr.cleanup_old_recordings(root=d, threshold=0.01)
    assert res["ok"] is True
    assert res["deleted"] == 0


def run_suite():
    tests = [
        ("default 10s", test_default_duration_is_10s),
        ("normalize variants", test_normalize_duration_variants),
        ("classify", test_classify_clip),
        ("auto approve <=20s", test_auto_approve_le_20s_and_default_10s),
        ("pending >20s", test_pending_approval_gt_20s),
        ("blocked schedule", test_blocked_schedule),
        ("parse cam schedule", test_parse_cam_schedule_text),
        ("cleanup", test_cleanup_old_recordings_enough_space),
    ]
    for name, fn in tests:
        try:
            fn()
            check(name, True)
        except AssertionError as exc:
            check(name, False, str(exc))
        except Exception as exc:  # noqa: BLE001
            check(name, False, type(exc).__name__ + ": " + str(exc))
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    print(f"\nRINGKASAN: {passed}/{len(RESULTS)} lulus")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(run_suite())
