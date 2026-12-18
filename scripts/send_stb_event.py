"""Kirim 1 event uji dari STB ke receiver Mini PC, lalu verifikasi log bertambah.

Dijalankan oleh scripts/Check-Ingest.ps1 -SendTest. Token dibaca dari env CORTEX_INGEST_TOKEN
(diset pemanggil), diteruskan ke STB lewat stdin, dan TIDAK pernah dicetak.
"""

import argparse
import json
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "logs" / "ingested_events.jsonl"
KEY = Path(os.environ.get("USERPROFILE", str(Path.home()))) / ".ssh" / "cortex_stb"
STB = "root@192.168.1.130"


def count_lines() -> int:
    if not LOG.exists():
        return 0
    with LOG.open(encoding="utf-8") as f:
        return sum(1 for _ in f)


def main() -> int:
    parser = argparse.ArgumentParser(description="Kirim 1 event uji dari STB")
    parser.add_argument("--camera-id", default="cam-xiaomi-check")
    parser.add_argument("--event", default="motion_detected", choices=["motion_detected", "internal_check"])
    parser.add_argument("--site-id", default=os.environ.get("CORTEX_SITE_ID", "SITE-MINI-PC"),
                        help="ID lokasi klien untuk STB")
    args = parser.parse_args()

    token = os.environ.get("CORTEX_INGEST_TOKEN", "").strip()
    if not token:
        print("CORTEX_INGEST_TOKEN belum diset di User environment variable.")
        return 1

    before = count_lines()
    remote = (
        "read -r CORTEX_INGEST_TOKEN; export CORTEX_INGEST_TOKEN; "
        "cd /root/cortex-ai-engine && python3 edge_ingest_client.py "
        f"--target-url http://100.108.104.80:8787/ingest --site-id {args.site_id} "
        f"--camera-id {args.camera_id} --event {args.event}"
    )
    result = subprocess.run(
        ["ssh", "-i", str(KEY), "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
         "-o", "ConnectTimeout=10", STB, remote],
        input=(token + "\n").encode("ascii"),
        capture_output=True,
        timeout=90,
    )
    print("client:", result.stdout.decode("utf-8", "replace").strip())
    if result.stderr:
        print("stderr:", result.stderr.decode("utf-8", "replace").strip()[:300])

    after = count_lines()
    print(f"log ingest: {before} -> {after} (+{after - before})")
    if after > before:
        with LOG.open(encoding="utf-8") as f:
            last = json.loads(f.readlines()[-1])
        print(f"baris baru valid: event_id={last.get('event_id')} camera={last.get('camera_id')} status={last.get('status')}")
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
