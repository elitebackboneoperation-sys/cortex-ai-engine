"""Pengeksekusi antrean aksi (logs/action_queue.jsonl). Aman secara default.

Aturan per entri (urutan pengecekan, sesuai docs/EXTERNAL_ACTIONS_SPEC.md bagian 2):
1. core.guard.decide(execute, approve, requires_approval=spec.requires_approval)
     tanpa --execute                          -> DRY_RUN_ACTION_PLANNED
     --execute tanpa --approve (perlu appr.)  -> BLOCKED_NEEDS_APPROVAL
2. Aksi eksternal (spec.external=True):
     --confirm-external <event_id> tidak cocok -> BLOCKED_NEEDS_EXTERNAL_CONFIRM
     kill switch mati (config/external_actions.json) -> BLOCKED_KILL_SWITCH (+ alasan)
3. Handler terdaftar di HANDLERS:
     tidak ada handler                        -> NO_HANDLER
     handler berhasil                         -> EXECUTED
     handler mengembalikan "ALREADY_DONE"     -> ALREADY_DONE
     handler melempar exception               -> FAILED (hanya nama exception yang dicatat)

Kill switch (core/external_config.py), fail-closed:
- Dibaca SEKALI per run di awal run(), sehingga perubahan berlaku pada run berikutnya.
- Hanya JSON boolean true yang mengaktifkan. Hilang, rusak, atau bukan true = nonaktif.
- Aksi internal (spec.external=False) tidak terpengaruh kill switch.
- process_entry() tanpa cfg memakai DISABLED (default aman).

- HANDLERS berisi record_internal_notice saja. notify_owner TIDAK terdaftar.
- Aksi tidak dikenal diperlakukan sebagai berdampak tinggi dan eksternal (paling ketat).
- Antrean TIDAK diubah (read-only). Semua hasil dicatat lewat write_log("action_worker").
"""

import argparse
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from core.external_config import DEFAULT_EXTERNAL_CONFIG, DISABLED, ExternalConfig, load_external_config
from core.guard import APPROVED, BLOCKED_NEEDS_APPROVAL, DRY_RUN, decide
from core.handlers_internal import record_internal_notice
from core.voice_reply import process_voice_command
from core.logging_utils import write_log

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_QUEUE = BASE_DIR / "logs" / "action_queue.jsonl"


@dataclass(frozen=True)
class HandlerSpec:
    requires_approval: bool
    external: bool  # True = memanggil jaringan / layanan pihak ketiga


# Spesifikasi aksi yang dikenal. Aksi lain dianggap paling ketat (approval + eksternal).
SPECS: dict[str, HandlerSpec] = {
    "record_internal_notice": HandlerSpec(requires_approval=False, external=False),
    "process_voice_command": HandlerSpec(requires_approval=False, external=False),
    "notify_owner": HandlerSpec(requires_approval=True, external=True),
}
STRICT_SPEC = HandlerSpec(requires_approval=True, external=True)

# Handler aksi. Tiap handler: fungsi(entry) -> None atau "ALREADY_DONE".
# record_internal_notice: internal-only (tanpa jaringan), idempoten. Didaftarkan atas persetujuan user.
# Handler eksternal (notify_owner) TIDAK didaftarkan: belum ada persetujuan dan integrasinya.
HANDLERS: dict[str, Callable[[dict], object]] = {
    "record_internal_notice": record_internal_notice,
    "process_voice_command": process_voice_command,
}


def spec_for(action: str | None) -> HandlerSpec:
    return SPECS.get(action or "", STRICT_SPEC)


def load_queue(queue_path: Path) -> list[dict]:
    if not queue_path.exists():
        return []
    entries = []
    invalid = 0
    for ln in queue_path.read_text(encoding="utf-8").splitlines():
        if not ln.strip():
            continue
        try:
            obj = json.loads(ln)
        except json.JSONDecodeError:
            invalid += 1
            continue
        if obj.get("status") == "QUEUED_FOR_ACTION":
            entries.append(obj)
    if invalid:  # satu catatan per run, bukan per baris
        write_log("action_worker", {"status": "INVALID_JSON", "invalid_lines": invalid, "dry_run": True})
    return entries


def process_entry(entry: dict, execute: bool, approve: bool,
                  external_confirms: frozenset[str] = frozenset(),
                  cfg: ExternalConfig = DISABLED) -> dict:
    action = entry.get("action")
    event_id = entry.get("event_id")
    spec = spec_for(action)
    decision = decide(execute, approve, requires_approval=spec.requires_approval)
    result = {"event_id": event_id, "action": action, "dry_run": not execute}

    if decision.status == DRY_RUN:
        result["status"] = "DRY_RUN_ACTION_PLANNED"
    elif decision.status == BLOCKED_NEEDS_APPROVAL:
        result["status"] = BLOCKED_NEEDS_APPROVAL
    elif decision.status == APPROVED:
        handler = HANDLERS.get(action or "")
        if spec.external and event_id not in external_confirms:
            result["status"] = "BLOCKED_NEEDS_EXTERNAL_CONFIRM"
        elif spec.external and not cfg.enabled:
            result["status"] = "BLOCKED_KILL_SWITCH"
            result["kill_switch_reason"] = cfg.reason
        elif handler is None:
            result["status"] = "NO_HANDLER"
        else:
            try:
                outcome = handler(entry)  # handler boleh mengembalikan "ALREADY_DONE" (idempotensi)
                result["status"] = "ALREADY_DONE" if outcome == "ALREADY_DONE" else "EXECUTED"
            except Exception as exc:  # gagal tidak menghapus antrean; hanya nama exception dicatat
                result["status"] = "FAILED"
                result["error"] = type(exc).__name__
    write_log("action_worker", result)
    return result


def run(queue_path: Path, execute: bool, approve: bool,
        external_confirms: frozenset[str] = frozenset(),
        config_path: Path | None = None) -> dict:
    # Kill switch dibaca sekali per run. DEFAULT_EXTERNAL_CONFIG dibaca saat pemanggilan,
    # sehingga uji bisa mengarahkannya ke berkas sementara.
    path = config_path if config_path is not None else DEFAULT_EXTERNAL_CONFIG
    cfg = load_external_config(path)
    counts: dict[str, int] = {}
    entries = load_queue(queue_path)
    for entry in entries:
        r = process_entry(entry, execute, approve, external_confirms, cfg)
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    return {"entries": len(entries), "counts": counts, "kill_switch": cfg.reason}


def main() -> None:
    parser = argparse.ArgumentParser(description="Eksekutor antrean aksi (dry-run default)")
    parser.add_argument("--queue", type=Path, default=DEFAULT_QUEUE)
    parser.add_argument("--config", type=Path, default=None,
                        help="Berkas kill switch (default: config/external_actions.json)")
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--approve", action="store_true")
    parser.add_argument("--confirm-external", action="append", default=[], metavar="EVENT_ID",
                        help="Konfirmasi per entri untuk aksi eksternal (bisa diulang)")
    args = parser.parse_args()

    result = run(args.queue, args.execute, args.approve, frozenset(args.confirm_external), args.config)
    print(f"entri QUEUED_FOR_ACTION: {result['entries']} | mode: {'execute' if args.execute else 'dry-run'}"
          f" | kill switch: {result['kill_switch']}")
    for status, n in sorted(result["counts"].items()):
        print(f"  {status}: {n}")


if __name__ == "__main__":
    main()
