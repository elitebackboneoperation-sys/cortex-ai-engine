#!/usr/bin/env python3
"""Pembaca antrean insiden pending (read-only).

Menampilkan ringkasan insiden yang menunggu persetujuan admin.
Tidak mengubah berkas dan tidak mengirim apa pun.
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

PENDING_PATH = ROOT / "logs" / "incident_pending.json"


def main() -> int:
    if not PENDING_PATH.exists():
        print("Tidak ada antrean insiden pending.")
        return 0
    try:
        data = json.loads(PENDING_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        print("Antrean insiden tidak dapat dibaca.")
        return 1
    incidents = data.get("incidents", []) if isinstance(data, dict) else []
    if not incidents:
        print("Tidak ada antrean insiden pending.")
        return 0
    print(f"Menunggu persetujuan: {len(incidents)} insiden")
    for i, inc in enumerate(incidents, 1):
        print(f"{i}. {inc.get('trigger_type')} | {inc.get('level')} | "
              f"kamera={inc.get('camera')} | lokasi={inc.get('location')} | "
              f"waktu={inc.get('timestamp')} | status={inc.get('guard_status')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
