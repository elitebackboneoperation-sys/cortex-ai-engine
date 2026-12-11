import argparse
import datetime
import json
import os
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from core.ingest_auth import TOKEN_HEADER, load_ingest_token

BASE_DIR = Path(__file__).resolve().parent
QUEUE_FILE = BASE_DIR / "logs" / "offline_queue.jsonl"
ENDPOINTS_PATH = BASE_DIR / "config" / "endpoints.json"
FALLBACK_TARGET_URL = "http://127.0.0.1:8787/ingest"


def load_target_url() -> str:
    env_url = os.environ.get("CORTEX_TARGET_URL", "").strip()
    if env_url:
        return env_url
    try:
        cfg = json.loads(ENDPOINTS_PATH.read_text(encoding="utf-8-sig"))
        return cfg["ingest"]["target_url"]
    except (OSError, ValueError, KeyError):
        return FALLBACK_TARGET_URL


def enqueue_event(payload: dict) -> None:
    QUEUE_FILE.parent.mkdir(parents=True, exist_ok=True)
    payload["status"] = "queued"
    with QUEUE_FILE.open("a", encoding="utf-8") as f:
        f.write(json.dumps(payload, ensure_ascii=False) + "\n")


def post_event(target_url: str, payload: dict, token: str = "", timeout: float = 2.0) -> bool:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if token:
        headers[TOKEN_HEADER] = token
    req = urllib.request.Request(
        target_url,
        data=data,
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return 200 <= resp.status < 300
    except (urllib.error.URLError, TimeoutError, ValueError):
        return False


def flush_queue(target_url: str, token: str = "") -> tuple[int, int]:
    if not QUEUE_FILE.exists():
        return (0, 0)
    lines = [ln.strip() for ln in QUEUE_FILE.read_text(encoding="utf-8-sig").splitlines() if ln.strip()]
    remaining = []
    sent_count = 0
    for ln in lines:
        item = json.loads(ln)
        item["status"] = "sending"
        if post_event(target_url, item, token):
            item["status"] = "sent"
            sent_count += 1
        else:
            item["status"] = "queued"
            remaining.append(json.dumps(item, ensure_ascii=False))
    QUEUE_FILE.write_text("\n".join(remaining) + ("\n" if remaining else ""), encoding="utf-8")
    return (sent_count, len(remaining))


def main() -> None:
    parser = argparse.ArgumentParser(description="Edge STB -> Mini PC Event Ingest Client")
    parser.add_argument("--camera-id", default="cam-01", help="ID kamera")
    parser.add_argument("--event", default="motion_detected", help="Jenis event")
    parser.add_argument(
        "--target-url",
        default=load_target_url(),
        help="URL endpoint receiver Mini PC (default dari config/endpoints.json)",
    )
    parser.add_argument(
        "--flush-only",
        action="store_true",
        help="Hanya kirim ulang antrean yang berstatus queued",
    )
    args = parser.parse_args()

    token = load_ingest_token()
    if args.flush_only:
        sent, left = flush_queue(args.target_url, token)
        print(f"Flush selesai -> terkirim: {sent}, tersisa di queue: {left}")
        return

    payload = {
        "event_id": str(uuid.uuid4()),
        "timestamp": datetime.datetime.now().isoformat(),
        "source_node": "stb-zte-b860h-armbian",
        "camera_id": args.camera_id,
        "event": args.event,
        "snapshot_ref": f"clips/{args.camera_id}_latest.jpg",
        "status": "queued",
    }

    if post_event(args.target_url, payload, token):
        payload["status"] = "sent"
        print(f"[SENT] Event {payload['event_id']} dari {args.camera_id} terkirim ke server.")
    else:
        enqueue_event(payload)
        print(f"[QUEUED] Server belum terjangkau. Event {payload['event_id']} disimpan ke antrean offline.")


if __name__ == "__main__":
    main()
