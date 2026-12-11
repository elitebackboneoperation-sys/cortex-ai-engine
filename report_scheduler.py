"""Penjadwal laporan pagi dan rekap malam.

Contoh:
  python3 report_scheduler.py --kind morning_report --dry-run
  python3 report_scheduler.py --kind night_recap --emit --probe

Aturan:
- Jendela jam dari config/client_reporting.json. Di luar jendela: ditolak,
  kecuali --force untuk uji.
- --emit menulis berkas ke reports/outbox/. Tidak mengirim ke klien.
- --probe memeriksa port perangkat. Tanpa --probe, status perangkat = BELUM DIPERIKSA.
"""

import argparse
import datetime
import json
import socket
from pathlib import Path

from core import daily_report, log_format, report_policy
import report_delivery

BASE_DIR = Path(__file__).resolve().parent
OUTBOX = BASE_DIR / "reports" / "outbox"
DEFAULT_LOCATION = "Lokasi utama"
PROBES = [("recorder", "192.168.1.132", 80), ("stb", "192.168.1.130", 8554)]


def probe_port(host, port, timeout=2.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def probe_devices(check=None) -> dict:
    """Cek port DVR dan STB. Kembalikan status singkat."""
    check = check or probe_port
    out = {}
    for name, host, port in PROBES:
        out[name] = "OK" if check(host, port) else "TIDAK MERESPONS"
    return out


def collect_facts(probe=False, location=DEFAULT_LOCATION, state_path=None,
                  check=None) -> dict:
    """Susun fakta dari berkas lokal. Tanpa jaringan kecuali probe=True."""
    events = {"total": 0, "new": 0, "pending": 0}
    media = {"clips": 0, "frames": 0}
    state = Path(state_path or BASE_DIR / "logs" / "report_state.json")
    if state.exists():
        try:
            data = json.loads(state.read_text(encoding="utf-8-sig"))
            if isinstance(data.get("events"), dict):
                for key in events:
                    value = data["events"].get(key)
                    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                        events[key] = value
        except (OSError, ValueError):
            pass
    media["clips"] = len(list((BASE_DIR / "reports" / "clips").glob("*.mp4")))
    media["frames"] = len(list((BASE_DIR / "reports" / "frames").glob("*.jpg")))

    if probe:
        devices = probe_devices(check)
        devices["cameras"] = {"alive": 0, "total": 0}
        if "recorder" in devices and "dvr" not in devices:
            devices["dvr"] = devices["recorder"]
    else:
        devices = {"recorder": "BELUM DIPERIKSA", "dvr": "BELUM DIPERIKSA",
                   "stb": "BELUM DIPERIKSA",
                   "cameras": {"alive": 0, "total": 0}}
    return {"location": location, "devices": devices, "events": events,
            "media": media, "notes": []}


def run(kind, facts=None, now=None, emit=False, out_dir=None, force=False,
        writer=None, send=False, approve_send=False, cleanup=False) -> dict:
    """Susun satu laporan. Gagal-tertutup pada jendela jam dan fakta."""
    stamp = now or datetime.datetime.now()
    window = report_policy.check_schedule(kind, stamp.strftime("%H:%M"))
    if not window["ok"] and not force:
        return {"ok": False, "reason": window["reason"], "written": None}

    report = daily_report.compose(kind, facts if facts is not None else collect_facts(),
                                  now=stamp)
    written = None
    if emit:
        folder = Path(out_dir) if out_dir else OUTBOX
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / f"{kind}-{stamp.strftime('%Y%m%d-%H%M')}.md"
        target.write_text(report["text"] + "\n", encoding="utf-8")
        written = str(target)

    status = "REPORT_READY" if not emit else "REPORT_WRITTEN"
    write = writer or log_format.write_status
    line = write(status, "hermes", "daily-report", daily_report.summary_line(report),
                 extra={"kind": kind, "file": written or "-"})
    delivery = None
    retention_days = 7
    policy = None
    try:
        policy = report_policy.load_policy()
        retention_days = int(policy["media"]["retention_days"])
    except Exception:
        policy = None
    cleanup_result = None
    if send or cleanup:
        if send:
            delivery = report_delivery.send_text(report["text"], approved=approve_send)
            if isinstance(delivery, dict) and delivery.get("sent") is True and "message_id" in delivery:
                report_delivery.record_sent_message(
                    delivery["message_id"], kind=kind,
                    sent_at=stamp.isoformat(timespec="seconds"))
        cleanup_result = report_delivery.cleanup_old_messages(
            days=retention_days, approved=approve_send, policy=policy,
            now=stamp)
    return {"ok": True, "reason": status, "report": report, "written": written,
            "line": line, "delivery": delivery, "cleanup": cleanup_result}


def main() -> int:
    parser = argparse.ArgumentParser(description="Penjadwal laporan pagi & rekap malam")
    parser.add_argument("--kind", required=True, choices=sorted(daily_report.KINDS))
    parser.add_argument("--emit", action="store_true", help="Tulis berkas ke reports/outbox")
    parser.add_argument("--probe", action="store_true", help="Cek port DVR dan STB")
    parser.add_argument("--force", action="store_true", help="Abaikan jendela jam (uji)")
    parser.add_argument("--location", default=DEFAULT_LOCATION)
    parser.add_argument("--out-dir", default=None)
    parser.add_argument("--dry-run", action="store_true", help="Tidak menulis berkas")
    parser.add_argument("--send", action="store_true", help="Kirim laporan ke Telegram (butuh izin)")
    parser.add_argument("--approve-send", action="store_true", help="Izin eksplisit untuk kirim")
    parser.add_argument("--cleanup", action="store_true", help="Hapus pesan Telegram yang lebih dari 7 hari")
    args = parser.parse_args()

    facts = collect_facts(probe=args.probe, location=args.location)
    result = run(args.kind, facts=facts, emit=args.emit and not args.dry_run,
                 out_dir=args.out_dir, force=args.force,
                 send=args.send, approve_send=args.approve_send,
                 cleanup=args.cleanup)
    if not result["ok"]:
        print(f"DITOLAK: {result['reason']}")
        return 1
    print(result["report"]["text"])
    if result["written"]:
        print(f"\nBerkas: {result['written']}")
    if args.send:
        print(f"Pengiriman: {result.get('delivery')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
