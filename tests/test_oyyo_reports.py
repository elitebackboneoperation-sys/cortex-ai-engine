import datetime, sys, tempfile
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from core import oyyo_reports as R

def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    return cond

ok = True
# due_jobs new times
sun = datetime.datetime(2026,12,13,13,35,tzinfo=R.WITA)
ok &= check("weekly due sunday 13:30", "weekly" in R.due_jobs(sun, {}))
mon = datetime.datetime(2026,12,14,13,35,tzinfo=R.WITA)
ok &= check("no weekly monday", "weekly" not in R.due_jobs(mon, {}))
morning = datetime.datetime(2026,12,14,7,5,tzinfo=R.WITA)
ok &= check("morning due", "morning" in R.due_jobs(morning, {}))
night = datetime.datetime(2026,12,14,19,5,tzinfo=R.WITA)
ok &= check("night due", "night" in R.due_jobs(night, {}))

# build_message
msg_id = R.build_message("morning", name="Pak Andi", site="SITE-001", lang="id")
ok &= check("id has Kamera Utama", "Kamera Utama (1–5):" in msg_id)
ok &= check("id has footnote", R.FOOTNOTE_ID in msg_id and R.FOOTNOTE_EN in msg_id)
ok &= check("id has camera 1", "1. Kamera 1 — \u2705 Aman" in msg_id)
msg_en = R.build_message("morning", name="John", site="VILLA", lang="en")
ok &= check("en has Priority Cameras", "Priority Cameras Status (1–5):" in msg_en)
ok &= check("en has Good Morning", "Good Morning, John" in msg_en)

weekly = R.build_weekly(name="Pak Andi", site="SITE-001", lang="id")
ok &= check("weekly has closing", "Jangan pernah sungkan" in weekly)
ok &= check("weekly has footnote", R.FOOTNOTE_EN in weekly)

# parse language
ok &= check("parse lang en", R.parse_language_request("Oyyo use English") == "en")
ok &= check("parse lang id", R.parse_language_request("kembali ke bahasa Indonesia") == "id")
print("ALL OK" if ok else "FAILURES")
raise SystemExit(0 if ok else 1)