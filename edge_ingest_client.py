"""Edge STB -> Mini PC ingest client.

Mengirim event kamera dari STB Armbian ke receiver Mini PC (port 8787) lewat Tailscale.

Fitur:
- site_id wajib (env CORTEX_SITE_ID atau --site-id) untuk identifikasi lokasi klien.
- Token lewat header X-Ingest-Token (tidak pernah dicetak).
- Antrean offline tahan restart, tulis atomik, toleran baris korup, lock anti-tumpang-tindih.
- Mode --daemon: kirim ulang antrean otomatis dengan backoff, tanpa crash saat link putus.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import signal
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

try:
    from core.ingest_auth import TOKEN_HEADER, load_ingest_token
except ImportError:
    sys.exit("GAGAL: core/ingest_auth.py tidak ditemukan. Jalankan dari root paket CortexCam STB.")

BASE_DIR = Path(__file__).resolve().parent
QUEUE_FILE = BASE_DIR / "logs" / "offline_queue.jsonl"
BAD_FILE = BASE_DIR / "logs" / "offline_queue.bad"
LOCK_FILE = BASE_DIR / "logs" / "offline_queue.lock"
ENDPOINTS_PATH = BASE_DIR / "config" / "endpoints.json"
FALLBACK_TARGET_URL = "http://127.0.0.1:8787/ingest"
DEFAULT_NODE_ID = "stb-zte-b860h-armbian"
QUEUE_MAX = int(os.environ.get("CORTEX_QUEUE_MAX", "5000") or "5000")


def load_target_url() -> str:
    env_url = os.environ.get("CORTEX_TARGET_URL", "").strip()
    if env_url:
        return env_url
    try:
        cfg = json.loads(ENDPOINTS_PATH.read_text(encoding="utf-8-sig"))
        return cfg["ingest"]["target_url"]
    except (OSError, ValueError, KeyError):
        return FALLBACK_TARGET_URL


def resolve_site_id(cli_value: str = "") -> str:
    return (cli_value or os.environ.get("CORTEX_SITE_ID", "")).strip()


class _QueueLock:
    """Lock file: cegah dua proses menulis antrean bersamaan."""

    def __enter__(self):
        LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
        self._fh = open(LOCK_FILE, "a+b")
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self._fh.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl
                fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX)
        except OSError:
            pass
        return self

    def __exit__(self, *exc):
        try:
            if os.name == "nt":
                import msvcrt
                self._fh.seek(0)
                msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        self._fh.close()
        return False


def _queue_lines() -> list:
    if not QUEUE_FILE.exists():
        return []
    return [ln.strip() for ln in QUEUE_FILE.read_text(encoding="utf-8-sig").splitlines() if ln.strip()]


def _rewrite_queue(items: list) -> None:
    """Tulis antrean atomik (temp + rename) agar tidak korup saat listrik putus."""
    QUEUE_FILE.parent.mkdir(parents=True, exist_ok=True)
    body = "".join(json.dumps(i, ensure_ascii=False) + "\n" for i in items)
    fd, tmp = tempfile.mkstemp(prefix=".queue_", dir=str(QUEUE_FILE.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(body)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, QUEUE_FILE)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def _quarantine(lines: list) -> None:
    if not lines:
        return
    BAD_FILE.parent.mkdir(parents=True, exist_ok=True)
    with BAD_FILE.open("a", encoding="utf-8") as f:
        for ln in lines:
            f.write(ln + "\n")


def _read_queue():
    items, bad = [], []
    for ln in _queue_lines():
        try:
            obj = json.loads(ln)
        except json.JSONDecodeError:
            bad.append(ln)
            continue
        (items.append(obj) if isinstance(obj, dict) else bad.append(ln))
    _quarantine(bad)
    return items, bad


def enqueue_event(payload: dict) -> None:
    payload["status"] = "queued"
    with _QueueLock():
        items, _bad = _read_queue()
        items.append(payload)
        if QUEUE_MAX > 0 and len(items) > QUEUE_MAX:
            items = items[-QUEUE_MAX:]
        _rewrite_queue(items)


def post_event(target_url: str, payload: dict, token: str = "", timeout: float = 10.0) -> bool:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if token:
        headers[TOKEN_HEADER] = token
    req = urllib.request.Request(target_url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return 200 <= resp.status < 300
    except (urllib.error.URLError, TimeoutError, ValueError, OSError):
        return False


def flush_queue(target_url: str, token: str = "", timeout: float = 10.0) -> tuple:
    """Kirim antrean berurutan. Berhenti di kegagalan pertama agar urutan tetap."""
    if not QUEUE_FILE.exists():
        return (0, 0)
    with _QueueLock():
        items, _bad = _read_queue()
        if not items:
            _rewrite_queue([])
            return (0, 0)
        sent = 0
        remaining = []
        for idx, item in enumerate(items):
            current = dict(item)
            current["status"] = "sending"
            if post_event(target_url, current, token, timeout):
                sent += 1
                continue
            current["status"] = "queued"
            remaining.append(current)
            for rest in items[idx + 1:]:
                rest = dict(rest)
                rest["status"] = "queued"
                remaining.append(rest)
            break
        _rewrite_queue(remaining)
        return (sent, len(remaining))


def build_payload(site_id: str, camera_id: str, event: str, source_node: str,
                  snapshot_ref: str = "") -> dict:
    return {
        "event_id": str(uuid.uuid4()),
        "site_id": site_id,
        "timestamp": datetime.datetime.now().isoformat(),
        "source_node": source_node,
        "camera_id": camera_id,
        "event": event,
        "snapshot_ref": snapshot_ref or f"clips/{camera_id}_latest.jpg",
        "status": "queued",
    }


def _sleep_interruptible(seconds: float, stop: dict) -> None:
    end = time.time() + max(0.0, seconds)
    while time.time() < end and not stop["flag"]:
        time.sleep(min(1.0, max(0.0, end - time.time())))


def run_daemon(target_url, token, site_id, camera_id, source_node,
               interval, max_backoff, heartbeat, timeout) -> int:
    stop = {"flag": False}

    def _handle(*_a):
        stop["flag"] = True

    for sig in (getattr(signal, "SIGTERM", None), getattr(signal, "SIGINT", None)):
        if sig is not None:
            try:
                signal.signal(sig, _handle)
            except (ValueError, OSError):
                pass

    print(f"[DAEMON] target={target_url} site_id={site_id} interval={interval}s", flush=True)
    backoff = interval
    next_beat = time.time() if heartbeat > 0 else None
    while not stop["flag"]:
        if heartbeat > 0 and next_beat is not None and time.time() >= next_beat:
            enqueue_event(build_payload(site_id, camera_id, "internal_check", source_node))
            next_beat = time.time() + heartbeat
        try:
            sent, left = flush_queue(target_url, token, timeout)
        except Exception as exc:
            print(f"[ERROR] flush gagal: {type(exc).__name__}", flush=True)
            sent, left = 0, -1
        if sent:
            print(f"[SENT] {sent} event terkirim", flush=True)
        if left != 0:
            print(f"[OFFLINE] antrean {left} event, coba lagi dalam {backoff}s", flush=True)
            _sleep_interruptible(backoff, stop)
            backoff = min(max(backoff * 2, interval), max_backoff)
        else:
            backoff = interval
            _sleep_interruptible(interval, stop)
    print("[DAEMON] berhenti rapi", flush=True)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Edge STB -> Mini PC Event Ingest Client")
    parser.add_argument("--camera-id", default="cam-01", help="ID kamera")
    parser.add_argument("--event", default="motion_detected", help="Jenis event")
    parser.add_argument("--target-url", default=load_target_url(),
                        help="URL receiver (default env CORTEX_TARGET_URL / config/endpoints.json)")
    parser.add_argument("--site-id", default="", help="ID lokasi klien (default env CORTEX_SITE_ID)")
    parser.add_argument("--source-node", default=os.environ.get("CORTEX_NODE_ID", DEFAULT_NODE_ID),
                        help="Nama node pengirim")
    parser.add_argument("--snapshot-ref", default="", help="Path klip lokal (referensi saja)")
    parser.add_argument("--timeout", type=float, default=10.0, help="Timeout HTTP per kiriman (detik)")
    parser.add_argument("--flush-only", action="store_true", help="Hanya kirim ulang antrean")
    parser.add_argument("--daemon", action="store_true", help="Mode service: flush berulang + backoff")
    parser.add_argument("--interval", type=float, default=15.0, help="Jeda antar flush (detik)")
    parser.add_argument("--max-backoff", type=float, default=300.0, help="Batas backoff (detik)")
    parser.add_argument("--heartbeat", type=float, default=0.0,
                        help="Kirim event internal_check tiap N detik (0 = mati)")
    args = parser.parse_args()

    site_id = resolve_site_id(args.site_id)
    if not site_id:
        print("GAGAL: site_id kosong. Set CORTEX_SITE_ID di /opt/cortexcam/.env atau pakai --site-id.")
        return 2

    token = load_ingest_token()

    if args.daemon:
        return run_daemon(args.target_url, token, site_id, args.camera_id, args.source_node,
                          max(2.0, args.interval), max(args.max_backoff, args.interval),
                          max(0.0, args.heartbeat), args.timeout)

    if args.flush_only:
        sent, left = flush_queue(args.target_url, token, args.timeout)
        print(f"Flush selesai -> terkirim: {sent}, tersisa di queue: {left}")
        return 0 if left == 0 else 1

    payload = build_payload(site_id, args.camera_id, args.event, args.source_node, args.snapshot_ref)
    if not token:
        print("PERINGATAN: token ingest kosong (CORTEX_INGEST_TOKEN). Receiver akan menolak (401).")

    if post_event(args.target_url, payload, token, args.timeout):
        print(f"[SENT] Event {payload['event_id']} site={site_id} kamera={args.camera_id} terkirim.")
        return 0

    enqueue_event(payload)
    print(f"[QUEUED] Server belum terjangkau. Event {payload['event_id']} site={site_id} di antrean offline.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
