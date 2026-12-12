#!/usr/bin/env python3
"""Monitor terpadu (read-only): api + air + pengamanan kamera.

Jalankan via Task Scheduler tiap 2 menit:
  python scripts/unified_monitor.py
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import event_manager as em


def main(argv=None) -> int:
    result = em.run_cycle()
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
