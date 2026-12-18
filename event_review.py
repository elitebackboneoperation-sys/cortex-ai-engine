"""Peninjauan manual event tertunda dan antrean aksi.

Alur aman (tanpa eksekusi aksi nyata):
  logs/event_pending.jsonl  --approve (wajib --confirm <event_id>)-->  logs/action_queue.jsonl
  logs/event_pending.jsonl  --reject-->  dibuang dan dicatat

- list    : tampilkan event pending dan antrean aksi (read-only).
- approve : memindahkan satu event ke antrean aksi dengan status QUEUED_FOR_ACTION.
            Wajib --confirm dengan event_id yang sama persis. Lewat core.guard.decide().
- reject  : membuang event pending dan mencatat penolakan.

Tidak ada perintah yang menjalankan aksi. Eksekusi aksi nyata belum diimplementasikan
dan harus ditambahkan sebagai langkah terpisah dengan persetujuan user.
"""

import argparse
import datetime
import json
import os
from pathlib import Path

from core.guard import APPROVED, decide
from core.logging_utils import write_log
from event_consumer import ACTIONS

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_PENDING = BASE_DIR / "logs" / "event_pending.jsonl"
DEFAULT_QUEUE = BASE_DIR / "logs" / "action_queue.jsonl"


def read_lines(path: Path) -> list[str]:
    if not path.exists():
        return []
    return [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]


def write_lines(path: Path, lines: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="\n") as f:
        for ln in lines:
            f.write(ln + "\n")
    os.replace(tmp, path)


def find_pending(pending_path: Path, event_id: str) -> tuple[int, dict]:
    matches = []
    for i, ln in enumerate(read_lines(pending_path)):
        try:
            obj = json.loads(ln)
        except json.JSONDecodeError:
            continue
        if obj.get("event_id") == event_id:
            matches.append((i, obj))
    if not matches:
        raise SystemExit(f"event_id {event_id} tidak ada di antrean pending.")
    if len(matches) > 1:
        raise SystemExit(f"event_id {event_id} ganda di antrean pending. Dibatalkan.")
    return matches[0]


def cmd_list(pending_path: Path, queue_path: Path) -> None:
    pending = read_lines(pending_path)
    queue = read_lines(queue_path)
    print(f"PENDING (menunggu persetujuan): {len(pending)}")
    for ln in pending:
        o = json.loads(ln)
        print(f"  {o.get('event_id')} | {o.get('camera_id')} | {o.get('event')} | {o.get('received_at')}")
    print(f"ANTREAN AKSI (QUEUED_FOR_ACTION, belum dieksekusi): {len(queue)}")
    for ln in queue:
        o = json.loads(ln)
        print(f"  {o.get('event_id')} | {o.get('action')} | {o.get('approved_at') or o.get('queued_at')}")


def cmd_approve(pending_path: Path, queue_path: Path, event_id: str, confirm: str) -> None:
    if confirm != event_id:
        raise SystemExit("Konfirmasi tidak cocok dengan event_id. Tidak ada perubahan.")
    idx, obj = find_pending(pending_path, event_id)
    spec = ACTIONS.get(obj.get("event"))
    action = spec["action"] if spec else None
    requires = spec["requires_approval"] if spec else False
    decision = decide(execute=True, approve=True, requires_approval=requires)
    if decision.status != APPROVED:
        raise SystemExit(f"Ditolak guard: {decision.status}")

    queued = {
        "event_id": obj.get("event_id"),
        "camera_id": obj.get("camera_id"),
        "event": obj.get("event"),
        "action": action,
        "status": "QUEUED_FOR_ACTION",
        "approved_at": datetime.datetime.now().isoformat(),
    }
    queue_lines = read_lines(queue_path)
    queue_lines.append(json.dumps(queued, ensure_ascii=False))
    write_lines(queue_path, queue_lines)  # tulis antrean dulu, lalu hapus dari pending
    pending = read_lines(pending_path)
    del pending[idx]
    write_lines(pending_path, pending)
    write_log("event_review", {**queued, "decision": "APPROVED_BY_USER", "dry_run": False})
    print(f"{event_id} dipindah ke antrean aksi (QUEUED_FOR_ACTION). Tidak ada aksi yang dijalankan.")


def cmd_reject(pending_path: Path, event_id: str) -> None:
    idx, obj = find_pending(pending_path, event_id)
    pending = read_lines(pending_path)
    del pending[idx]
    write_lines(pending_path, pending)
    write_log("event_review", {"event_id": event_id, "camera_id": obj.get("camera_id"),
                               "event": obj.get("event"), "decision": "REJECTED_BY_USER",
                               "status": "REJECTED", "dry_run": False})
    print(f"{event_id} ditolak dan dibuang dari antrean pending.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Tinjau event pending dan antrean aksi (tanpa eksekusi)")
    parser.add_argument("--pending", type=Path, default=DEFAULT_PENDING)
    parser.add_argument("--queue", type=Path, default=DEFAULT_QUEUE)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    p_app = sub.add_parser("approve")
    p_app.add_argument("event_id")
    p_app.add_argument("--confirm", required=True, help="Ketik ulang event_id sebagai konfirmasi")
    p_rej = sub.add_parser("reject")
    p_rej.add_argument("event_id")
    args = parser.parse_args()

    if args.cmd == "list":
        cmd_list(args.pending, args.queue)
    elif args.cmd == "approve":
        cmd_approve(args.pending, args.queue, args.event_id, args.confirm)
    elif args.cmd == "reject":
        cmd_reject(args.pending, args.event_id)


if __name__ == "__main__":
    main()
