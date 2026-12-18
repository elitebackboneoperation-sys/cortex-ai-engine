import datetime
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
import sys
sys.path.insert(0, str(ROOT))

from core import oyyo_media

def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (("  [" + detail + "]") if detail and not cond else ""))
    return bool(cond)

ok = True
req = oyyo_media.parse_request("minta klip kamera 1 tanggal 13 Desember 2026 jam 07.15 malam")
ok &= check("parse kind", req["kind"] == "clip")
ok &= check("parse clock", req["clock"] == "19:15", str(req))
ok &= check("parse date", req["date"] == "2026-12-13", str(req))
ok &= check("parse camera", req["camera_number"] == "xiaomi_cam1")

# fuzzy camera
r = oyyo_media.resolve_camera({"text": "xiamoi_cam1"}, ["xiaomi_cam1", "xiaomi_cam2"], aliases={})
ok &= check("fuzzy camera", r == "xiaomi_cam1", str(r))

# isolation: camera not allowed
d = oyyo_media.plan({"kind": "photo", "camera_number": "xiaomi_cam2", "text": "kamera 2"},
                    ["xiaomi_cam1"], now=datetime.datetime(2026, 12, 14, 14, 0),
                    aliases={}, privacy_fn=lambda *a, **k: False)
ok &= check("isolation", d["reason"] == "CAMERA_NOT_ALLOWED", str(d))

# archive missing fallback includes nearest
tmp = Path(tempfile.mkdtemp())
arch = tmp / "archive"
arch.mkdir()
(arch / "xiaomi_cam1_20261213_190000.mp4").write_bytes(b"x")
old = oyyo_media.plan({"kind": "photo", "camera_number": "xiaomi_cam1", "clock": "20:00",
                       "date": "2026-12-13", "text": "x"}, ["xiaomi_cam1"],
                      now=datetime.datetime(2026, 12, 13, 21, 0), aliases={},
                      privacy_fn=lambda *a, **k: False, archive_dir=arch)
ok &= check("archive nearest", old["reason"] == "ARCHIVE_READY", str(old))

print("RESULT:", "PASS" if ok else "FAIL")
raise SystemExit(0 if ok else 1)
PY