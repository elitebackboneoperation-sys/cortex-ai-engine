#!/usr/bin/env python3
"""Testbed deteksi api (read-only).

Pakai:
  python scripts/fire_detection_testbed.py --source path/atau/rtsp --dry-run
  python scripts/fire_detection_testbed.py --source path/atau/rtsp --execute

Default --once dan --dry-run. Tidak ada alert eksternal yang dikirim.
"""

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import fire_detection as fd


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Testbed deteksi api CortexCam")
    parser.add_argument("--source", default=None, help="Gambar, folder frame, atau video/RTSP lokal")
    parser.add_argument("--once", action="store_true", default=True, help="Satu putaran lalu keluar (default)")
    parser.add_argument("--frames", type=int, default=None, help="Jumlah frame, maksimal 3")
    parser.add_argument("--dry-run", dest="dry_run", action="store_true", default=True,
                        help="Analisis saja, tanpa menyimpan (default)")
    parser.add_argument("--execute", action="store_true", default=False,
                        help="Simpan kandidat, log, dan pending")
    parser.add_argument("--approve", action="store_true", default=False,
                        help="Izin eksplisit (tidak mengirim alert eksternal)")
    args = parser.parse_args(argv)

    if args.source is None:
        print(json.dumps({"ok": False, "reason": "SOURCE_MISSING"}, ensure_ascii=False, indent=2))
        return 2

    dry_run = bool(args.dry_run) and not bool(args.execute)
    result = fd.run_detection(
        source=args.source,
        max_frames=args.frames,
        dry_run=dry_run,
        execute=bool(args.execute),
        approve=bool(args.approve),
    )
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
