"""Event consumer: membaca baris BARU dari logs/ingested_events.jsonl.

Aturan:
- Dry-run default. Tanpa --execute: tidak menyimpan state, tidak menulis antrean/pending.
  Hanya mencatat rencana ke logs/event_consumer.log.
- Aksi yang MEMERLUKAN persetujuan (requires_approval=True): consumer TIDAK pernah menyetujui.
    --execute -> BLOCKED_NEEDS_APPROVAL, baris masuk logs/event_pending.jsonl.
    Persetujuan hanya lewat event_review.py approve --confirm <event_id>.
- Aksi TANPA persetujuan (requires_approval=False, internal-only):
    --execute -> QUEUED_FOR_ACTION, baris masuk logs/action_queue.jsonl.
- Posisi terakhir disimpan di logs/event_consumer_state.json (hanya saat --execute).
- Semua hasil dicatat lewat core.logging_utils.write_log("event_consumer", ...).
- Modul ini TIDAK menjalankan aksi apa pun. Eksekusi ada di action_worker.py.
"""
import argparse
import datetime
import json
from pathlib import Path

from core.guard import BLOCKED_NEEDS_APPROVAL, DRY_RUN, decide
from core.logging_utils import write_log

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_INGEST_LOG = BASE_DIR / "logs" / "ingested_events.jsonl"
DEFAULT_STATE = BASE_DIR / "logs" / "event_consumer_state.json"
DEFAULT_PENDING = BASE_DIR / "logs" / "event_pending.jsonl"
DEFAULT_QUEUE = BASE_DIR / "logs" / "action_queue.jsonl"

# Pemetaan event -> aksi.
#   motion_detected : notifikasi ke pemilik (eksternal, butuh persetujuan)
#   internal_check  : catatan internal saja (tanpa jaringan, tanpa persetujuan)
#   voice_command   : teruskan perintah suara Ebo ke Osso/Ollama lokal (tanpa persetujuan,
#                     karena verifikasi suara sudah dilakukan di Edge Node Laptop HYPE)
ACTIONS = {
    "motion_detected": {"action": "notify_owner", "requires_approval": True},
    "internal_check": {"action": "record_internal_notice", "requires_approval": False},
    "voice_command": {"action": "forward_to_osso", "requires_approval": False},
}
ALLOWED_EVENTS = tuple(ACTIONS)


def load_offset(state_path: Path) -> int:
    if not state_path.exists():
        return 0
    try:
        return int(json.loads(state_path.read_text(encoding="utf-8-sig")).get("offset", 0))
    except (ValueError, OSError):
        return 0


def save_offset(state_path: Path, offset: int) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps({"offset": offset}), encoding="utf-8")


def read_new_lines(ingest_path: Path, offset: int) -> tuple[list[str], int]:
    """Baca baris lengkap (berakhiran newline) mulai dari byte offset. Baris parsial diabaikan."""
    if not ingest_path.exists():
        return [], offset
    size = ingest_path.stat().st_size
    if offset > size:  # file dipotong/dirotasi: mulai dari awal
        offset = 0
    with ingest_path.open("rb") as f:
        f.seek(offset)
        data = f.read()
    last_nl = data.rfind(b"\n")
    if last_nl < 0:
        return [], offset
    complete = data[: last_nl + 1]
    lines = [ln for ln in complete.decode("utf-8").splitlines() if ln.strip()]
    return lines, offset + len(complete)


def process_line(line: str, execute: bool) -> tuple[dict, str]:
    """Kembalikan (entri_log, rute) dengan rute 'none' | 'pending' | 'queue'."""
    try:
        obj = json.loads(line)
    except json.JSONDecodeError:
        return {"status": "INVALID_JSON", "dry_run": not execute}, "none"

    event = obj.get("event")
    entry = {
        "event_id": obj.get("event_id"),
        "camera_id": obj.get("camera_id"),
        "event": event,
        "user": obj.get("user"),
        "text": obj.get("text"),
        "voice_lock": obj.get("voice_lock"),
        "source": obj.get("source"),
        "timestamp": obj.get("timestamp"),
        "dry_run": not execute,
    }
    spec = ACTIONS.get(event)
    if spec is None:
        entry.update(action=None, status="RECORDED_ONLY")
        return entry, "none"

    entry["action"] = spec["action"]
    # Consumer tidak pernah memberi approve: approve=False selalu.
    decision = decide(execute, approve=False, requires_approval=spec["requires_approval"])
    if decision.status == DRY_RUN:
        entry["status"] = "DRY_RUN_ACTION_PLANNED"
        return entry, "none"
    if decision.status == BLOCKED_NEEDS_APPROVAL:
        entry["status"] = BLOCKED_NEEDS_APPROVAL
        return entry, "pending"
    entry["status"] = "QUEUED_FOR_ACTION"
    return entry, "queue"


def run(ingest_path: Path, state_path: Path, pending_path: Path, queue_path: Path, execute: bool) -> dict:
    offset = load_offset(state_path)
    lines, new_offset = read_new_lines(ingest_path, offset)
    counts: dict[str, int] = {}
    for line in lines:
        entry, route = process_line(line, execute)
        write_log("event_consumer", entry)
        counts[entry["status"]] = counts.get(entry["status"], 0) + 1
        if not execute:
            continue
        if route == "pending":
            pending_path.parent.mkdir(parents=True, exist_ok=True)
            with pending_path.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
        elif route == "queue":
            queued = {
                "event_id": entry["event_id"],
                "camera_id": entry["camera_id"],
                "event": entry["event"],
                "user": entry.get("user"),
                "text": entry.get("text"),
                "voice_lock": entry.get("voice_lock"),
                "source": entry.get("source"),
                "timestamp": entry.get("timestamp"),
                "action": entry["action"],
                "status": "QUEUED_FOR_ACTION",
                "queued_at": datetime.datetime.now().isoformat(),
            }
            queue_path.parent.mkdir(parents=True, exist_ok=True)
            with queue_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(queued, ensure_ascii=False) + "\n")
    if execute:
        save_offset(state_path, new_offset)
    return {"new_lines": len(lines), "offset_from": offset, "offset_to": new_offset,
            "saved": execute, "counts": counts}


def main() -> None:
    parser = argparse.ArgumentParser(description="Event consumer untuk ingest STB (dry-run default)")
    parser.add_argument("--ingest-log", type=Path, default=DEFAULT_INGEST_LOG)
    parser.add_argument("--state", type=Path, default=DEFAULT_STATE)
    parser.add_argument("--pending", type=Path, default=DEFAULT_PENDING)
    parser.add_argument("--queue", type=Path, default=DEFAULT_QUEUE)
    parser.add_argument("--execute", action="store_true", help="Simpan state, pending, dan antrean")
    args = parser.parse_args()

    result = run(args.ingest_log, args.state, args.pending, args.queue, args.execute)
    print(f"baris baru: {result['new_lines']} | offset {result['offset_from']} -> {result['offset_to']} "
          f"| state {'disimpan' if result['saved'] else 'tidak disimpan (dry-run)'}")
    for status, n in sorted(result["counts"].items()):
        print(f"  {status}: {n}")


if __name__ == "__main__":
    main()
