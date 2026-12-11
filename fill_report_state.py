"""Pengisi logs/report_state.json untuk angka event laporan.

Sumber:
- total   : jumlah baris valid di logs/ingested_events.jsonl
- pending : jumlah baris di logs/event_pending.jsonl
- new     : selisih total sejak pengisian terakhir (0 bila tidak ada perubahan)

Tidak membuka jaringan. Tidak mengirim. Hanya menulis berkas lokal.

Contoh:
  python3 fill_report_state.py
  python3 fill_report_state.py --dry-run
  python3 fill_report_state.py --ingest-log logs/ingested_events.jsonl --pending logs/event_pending.jsonl
"""

import argparse
import datetime
import json
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_INGEST = BASE_DIR / "logs" / "ingested_events.jsonl"
DEFAULT_PENDING = BASE_DIR / "logs" / "event_pending.jsonl"
DEFAULT_STATE = BASE_DIR / "logs" / "report_state.json"


def count_lines(path: Path) -> int:
    if not path.exists():
        return 0
    n = 0
    for ln in path.read_text(encoding="utf-8-sig").splitlines():
        if ln.strip():
            n += 1
    return n


def count_valid_events(path: Path) -> int:
    if not path.exists():
        return 0
    n = 0
    for ln in path.read_text(encoding="utf-8-sig").splitlines():
        if not ln.strip():
            continue
        try:
            obj = json.loads(ln)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            n += 1
    return n


def load_previous(state_path: Path) -> dict:
    if not state_path.exists():
        return {}
    try:
        data = json.loads(state_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def build_state(ingest_path: Path, pending_path: Path, state_path: Path) -> dict:
    total = count_valid_events(ingest_path)
    pending = count_lines(pending_path)
    prev = load_previous(state_path)
    prev_events = prev.get("events") if isinstance(prev.get("events"), dict) else {}
    prev_total = prev_events.get("total") if isinstance(prev_events.get("total"), int) else 0
    new = total - prev_total
    if new < 0:
        new = 0
    return {
        "events": {"total": total, "new": new, "pending": pending},
        "updated_at": datetime.datetime.now().isoformat(),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Isi logs/report_state.json dari log event")
    parser.add_argument("--ingest-log", type=Path, default=DEFAULT_INGEST)
    parser.add_argument("--pending", type=Path, default=DEFAULT_PENDING)
    parser.add_argument("--state", type=Path, default=DEFAULT_STATE)
    parser.add_argument("--dry-run", action="store_true", help="Tampilkan, tidak menulis")
    args = parser.parse_args()

    state = build_state(args.ingest_log, args.pending, args.state)
    text = json.dumps(state, ensure_ascii=False, indent=2)
    if args.dry_run:
        print(text)
        return 0
    args.state.parent.mkdir(parents=True, exist_ok=True)
    args.state.write_text(text + "\n", encoding="utf-8")
    print(f"TERTULIS {args.state}: total={state['events']['total']} "
          f"baru={state['events']['new']} pending={state['events']['pending']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
