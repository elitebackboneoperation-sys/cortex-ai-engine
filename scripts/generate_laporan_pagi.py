"""Generator Laporan Pagi (read-only). Output ke stdout saja.

Tidak menulis file, tidak membuat event uji, tidak menjalankan --execute/--approve,
tidak mengubah Scheduled Task, tidak membaca .env atau nilai secret/token/nomor.
Jalankan: python -B scripts/generate_laporan_pagi.py [--ingest-log PATH] [--pending PATH] [--queue PATH]
"""

import argparse
import datetime
import json
import socket
import subprocess
import sys
import urllib.request
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

TASK_NAME = "CortexCam-IngestReceiver"
RECEIVER_PORT = 8787
OLLAMA_TAGS_URL = "http://127.0.0.1:11434/api/tags"
FALLBACK_MODEL = "qwen2.5:1.5b"
DEVICE_PORTS = (80, 554, 8000)
DEVICES = [
    ("DVR Hikvision", "192.168.1.132", DEVICE_PORTS),
    ("Kamera Xiaomi", "192.168.1.66", DEVICE_PORTS),
    ("STB ZTE B860H", "192.168.1.130", ()),  # hanya ping
]
OFFLINE = "PERANGKAT MATI / OFFLINE - PERLU DICEK LAGI"
UNAVAILABLE = "TIDAK TERSEDIA"


def run_ps(command: str) -> str:
    proc = subprocess.run(["powershell", "-NoProfile", "-Command", command],
                          capture_output=True, text=True, timeout=30)
    return proc.stdout.strip()


def receiver_status() -> str:
    out = run_ps("Get-NetTCPConnection -LocalPort 8787 -State Listen -ErrorAction SilentlyContinue "
                 "| Select-Object -First 1 -ExpandProperty OwningProcess")
    return f"LISTEN (PID {out})" if out.isdigit() else OFFLINE


def task_status() -> str:
    cmd = (f"$t = Get-ScheduledTask -TaskName '{TASK_NAME}' -ErrorAction SilentlyContinue; "
           f"if (-not $t) {{ 'NOT_FOUND' }} else {{ $i = Get-ScheduledTaskInfo -TaskName '{TASK_NAME}'; "
           f"\"$($t.State)|$($i.LastRunTime)|$($i.LastTaskResult)|$($i.NextRunTime)\" }}")
    out = run_ps(cmd)
    if not out or out == "NOT_FOUND":
        return UNAVAILABLE
    try:
        state, last, result, nxt = out.split("|")
        return f"{state} | last run {last} | result 0x{int(result) & 0xFFFFFFFF:08X} | next {nxt}"
    except ValueError:
        return UNAVAILABLE


def count_lines(path: Path) -> int | None:
    if not path.exists():
        return None
    with path.open("r", encoding="utf-8", errors="replace") as f:
        return sum(1 for ln in f if ln.strip())


def consumer_offset(state_path: Path) -> str:
    if not state_path.exists():
        return UNAVAILABLE
    try:
        return str(json.loads(state_path.read_text(encoding="utf-8-sig")).get("offset", 0))
    except (ValueError, OSError):
        return UNAVAILABLE


def ollama_models() -> list[str] | None:
    try:
        with urllib.request.urlopen(OLLAMA_TAGS_URL, timeout=3) as r:
            data = json.load(r)
    except Exception:
        return None
    return [str(m.get("name", "")) for m in data.get("models", [])]


def tier4_model() -> str:
    try:
        tiers = json.loads((BASE_DIR / "config" / "routing_tiers.json").read_text(encoding="utf-8-sig"))["tiers"]
        return next(t["model"] for t in tiers if t.get("tier") == 4)
    except (OSError, ValueError, KeyError, StopIteration):
        return UNAVAILABLE


def port_open(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=2):
            return True
    except OSError:
        return False


def ping_ok(host: str) -> bool:
    try:
        r = subprocess.run(["ping", "-n", "1", "-w", "1000", host],
                           capture_output=True, text=True, timeout=5)
        return r.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def device_line(name: str, host: str, ports: tuple) -> str:
    ping = "ping OK" if ping_ok(host) else "ping gagal"
    open_ports = [p for p in ports if port_open(host, p)]
    if ports and not open_ports:
        return f"  - {name} {host}: {OFFLINE} ({ping}, port {','.join(map(str, ports))} tertutup)"
    if not ports:
        status = "HIDUP" if ping.endswith("OK") else OFFLINE
        return f"  - {name} {host}: {status} ({ping})"
    note = " | stream video belum terkonfirmasi" if name.startswith("DVR") else ""
    return f"  - {name} {host}: HIDUP (port terbuka: {','.join(map(str, open_ports))}, {ping}){note}"


def guardrail() -> str:
    try:
        cfg = json.loads((BASE_DIR / "config" / "external_actions.json").read_text(encoding="utf-8-sig"))
        recipients = cfg.get("recipients", [])
        n = len(recipients) if isinstance(recipients, list) else UNAVAILABLE
        return (f"external_actions_enabled={cfg.get('external_actions_enabled')} | recipients={n} "
                f"| skrip ini tidak menjalankan --approve/--execute")
    except (OSError, ValueError):
        return UNAVAILABLE


def executive_info() -> str:
    try:
        from core import consistency as cs, external_config as ec, notify_limits as nl, executive_status as es
        import action_worker as aw
        config = json.loads((BASE_DIR / "config" / "external_actions.json").read_text(encoding="utf-8-sig"))
        layers = cs.build_layers(config, ec.load_external_config(), nl.NotifyLedger(),
                                 datetime.datetime.now(), dict(aw.HANDLERS), None)
        ex = es.executive_status(layers)
        return f"{ex['status']} | decision {ex['decision']} | notify_owner_aktif {ex['notify_owner_active']}"
    except Exception:
        return UNAVAILABLE


def main() -> int:
    ap = argparse.ArgumentParser(description="Laporan Pagi read-only (stdout)")
    ap.add_argument("--ingest-log", type=Path, default=BASE_DIR / "logs" / "ingested_events.jsonl")
    ap.add_argument("--pending", type=Path, default=BASE_DIR / "logs" / "event_pending.jsonl")
    ap.add_argument("--queue", type=Path, default=BASE_DIR / "logs" / "action_queue.jsonl")
    ap.add_argument("--out", type=Path, default=None,
                    help="Simpan laporan ke docs/<nama>.md. Hanya jika diminta eksplisit; tidak menimpa.")
    args = ap.parse_args()

    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    models = ollama_models()
    if models is None:
        ollama_line = f"Ollama 127.0.0.1:11434: {OFFLINE}"
    else:
        has = "ADA" if FALLBACK_MODEL in models else "TIDAK ADA"
        ollama_line = f"Ollama 127.0.0.1:11434: HIDUP, model terpasang {len(models)} | {FALLBACK_MODEL}: {has}"

    def or_unavail(v):
        return UNAVAILABLE if v is None else str(v)

    lines = [
        f"LAPORAN PAGI — {now}",
        "Mode: read-only, output stdout. Tidak ada file yang ditulis.",
        f"Status executive (info saja, bukan syarat Prioritas 1): {executive_info()}",
        f"Receiver port {RECEIVER_PORT}: {receiver_status()}",
        f"Task {TASK_NAME}: {task_status()}",
        f"Event masuk (log): total baris {or_unavail(count_lines(args.ingest_log))} | offset consumer {consumer_offset(BASE_DIR / 'logs' / 'event_consumer_state.json')}",
        f"Pending: {or_unavail(count_lines(args.pending))} | Antrean aksi: {or_unavail(count_lines(args.queue))}",
        ollama_line,
        f"Fallback tier 4 (config): {tier4_model()}",
        f"Guardrail: {guardrail()}",
        "Perangkat:",
    ]
    lines += [device_line(n, h, p) for n, h, p in DEVICES]
    lines.append("Catatan: nilai 'TIDAK TERSEDIA' berarti sumber tidak bisa dibaca; laporan tetap dibuat.")
    report = "\n".join(lines)
    print(report)

    if args.out is not None:
        # Hanya jika diminta eksplisit. Tujuan dikunci ke docs/, tidak menimpa file yang sudah ada.
        target = args.out.resolve()
        docs_dir = (BASE_DIR / "docs").resolve()
        if target.parent != docs_dir:
            print(f"--out ditolak: tujuan harus langsung di folder docs/ ({docs_dir.name}/). Tidak ada file ditulis.")
            return 2
        if target.exists():
            print("--out ditolak: file sudah ada. Tidak menimpa. Tidak ada file ditulis.")
            return 2
        target.write_text(report + "\n", encoding="utf-8")
        print(f"Laporan disimpan: docs/{target.name}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as e:  # gagal terlihat, bukan diam-diam
        print(f"GAGAL membuat laporan: {type(e).__name__}")
        raise SystemExit(1)
