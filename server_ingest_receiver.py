"""Mini PC Ingest Receiver.

Menerima event (motion, internal_check, voice_command) dari Edge STB / laptop,
menyimpan ke logs/ingested_events.jsonl, lalu (khusus voice_command) memproses
pipeline consumer+worker di background. Endpoint GET /voice_reply?event_id=...

Autentikasi:
- Header X-Ingest-Token (dibandingkan waktu konstan).
- site_id wajib bila config 'require_site_id' true; site tak dikenal ditolak 403.
- Token khusus per site bila config 'sites' punya token_env yang terisi.
"""
import argparse
import datetime
import json
import os
import subprocess
import sys
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from core.ingest_auth import (
    TOKEN_HEADER,
    is_authorized,
    known_sites,
    load_ingest_token,
    load_site_tokens,
    require_site_id,
)

BASE_DIR = Path(__file__).resolve().parent
RECEIVED_LOG = BASE_DIR / "logs" / "ingested_events.jsonl"
OSO_LOG = BASE_DIR / "logs" / "osso_voice.log"
ENDPOINTS_PATH = BASE_DIR / "config" / "endpoints.json"
MAX_BODY_BYTES = 64 * 1024

_PIPELINE_LOCK = threading.Lock()


def load_ingest_config() -> dict:
    fallback = {"bind_host": "127.0.0.1", "port": 8787}
    try:
        cfg = json.loads(ENDPOINTS_PATH.read_text(encoding="utf-8-sig"))["ingest"]
        host = cfg.get("bind_host", fallback["bind_host"])
        port = int(cfg.get("port", fallback["port"]))
    except (OSError, ValueError, KeyError):
        host, port = fallback["bind_host"], fallback["port"]
    host = os.environ.get("CORTEX_BIND_HOST", host).strip() or host
    try:
        port = int(os.environ.get("CORTEX_PORT", port))
    except (TypeError, ValueError):
        pass
    return {"bind_host": host, "port": port}


NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def _run_pipeline() -> None:
    with _PIPELINE_LOCK:
        try:
            subprocess.run(
                [sys.executable, str(BASE_DIR / "event_consumer.py"), "--execute"],
                cwd=str(BASE_DIR),
                creationflags=NO_WINDOW,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception:
            pass
        try:
            subprocess.run(
                [sys.executable, str(BASE_DIR / "action_worker.py"), "--execute"],
                cwd=str(BASE_DIR),
                creationflags=NO_WINDOW,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception:
            pass


def _auto_trigger_if_voice(payload: dict) -> None:
    ptype = payload.get("type") or payload.get("event")
    if ptype != "voice_command":
        return
    t = threading.Thread(target=_run_pipeline, daemon=True)
    t.start()


def _find_voice_reply(event_id: str):
    if not OSO_LOG.exists():
        return None
    for line in OSO_LOG.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if obj.get("event_id") == event_id and obj.get("status") in ("FORWARDED", "RECORDED", "ALREADY_DONE"):
            return obj
    return None


class IngestHandler(BaseHTTPRequestHandler):
    def _send_json(self, status: int, body: dict) -> None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path != "/voice_reply":
            self.send_response(404)
            self.end_headers()
            return

        expected = self.server.ingest_token
        if not expected:
            self._send_json(503, {"error": "token not configured"})
            return
        if not is_authorized(expected, self.headers.get(TOKEN_HEADER)):
            self._send_json(401, {"error": "unauthorized"})
            return

        params = parse_qs(parsed.query)
        event_id = (params.get("event_id") or [""])[0].strip()
        if not event_id:
            self._send_json(400, {"error": "missing event_id"})
            return

        obj = _find_voice_reply(event_id)
        if obj is None:
            self._send_json(200, {"ok": True, "ready": False})
            return
        self._send_json(200, {
            "ok": True,
            "ready": True,
            "reply": obj.get("reply", ""),
            "ai_route": obj.get("ai_route", ""),
            "status": obj.get("status"),
        })

    def do_POST(self) -> None:
        if self.path != "/ingest":
            self.send_response(404)
            self.end_headers()
            return

        if not self.server.ingest_token:
            self._send_json(503, {"error": "token not configured"})
            return

        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._send_json(400, {"error": "invalid content-length"})
            return
        if length < 0 or length > MAX_BODY_BYTES:
            self._send_json(413, {"error": "payload too large"})
            return
        raw = self.rfile.read(length)
        try:
            payload = json.loads(raw.decode("utf-8-sig"))
        except json.JSONDecodeError:
            self._send_json(400, {"error": "invalid json"})
            return
        if not isinstance(payload, dict):
            self._send_json(400, {"error": "payload must be object"})
            return

        # Identifikasi lokasi klien (site_id).
        site_raw = payload.get("site_id")
        site_id = site_raw.strip() if isinstance(site_raw, str) else ""
        if not site_id and require_site_id():
            self._send_json(400, {"error": "missing site_id"})
            return
        sites = known_sites()
        if sites and site_id not in sites:
            self._send_json(403, {"error": "unknown site_id"})
            return

        # Token global, atau token khusus site ini bila sudah dikonfigurasi.
        expected = load_site_tokens().get(site_id, self.server.ingest_token)
        if not is_authorized(expected, self.headers.get(TOKEN_HEADER)):
            self._send_json(401, {"error": "unauthorized"})
            return

        payload["site_id"] = site_id

        if "event" not in payload and "type" in payload:
            payload["event"] = payload["type"]

        event_id = payload.get("event_id")
        if not event_id:
            event_id = uuid.uuid4().hex[:16]
            payload["event_id"] = event_id

        payload["received_at"] = datetime.datetime.now().isoformat()
        payload["status"] = "sent"
        RECEIVED_LOG.parent.mkdir(parents=True, exist_ok=True)
        with RECEIVED_LOG.open("a", encoding="utf-8") as f:
            f.write(json.dumps(payload, ensure_ascii=False) + "\n")

        if (payload.get("type") or payload.get("event")) == "voice_command":
            _auto_trigger_if_voice(payload)

        self._send_json(200, {"ok": True, "status": "sent", "event_id": event_id, "site_id": site_id})

    def log_message(self, format: str, *args) -> None:
        return


def main() -> None:
    parser = argparse.ArgumentParser(description="Mini PC Ingest Receiver")
    ingest_cfg = load_ingest_config()
    parser.add_argument("--host", default=ingest_cfg["bind_host"], help="Bind host (default config/endpoints.json)")
    parser.add_argument("--port", type=int, default=ingest_cfg["port"], help="Bind port (default config/endpoints.json)")
    args = parser.parse_args()

    server = ThreadingHTTPServer((args.host, args.port), IngestHandler)
    server.ingest_token = load_ingest_token()
    if not server.ingest_token:
        print("PERINGATAN: token belum dikonfigurasi (set CORTEX_INGEST_TOKEN). Semua request ditolak (503).")
    strict = require_site_id()
    sites = sorted(known_sites())
    print(f"CortexCam Receiver aktif di http://{args.host}:{args.port}/ingest")
    print(f"site_id wajib: {'YA' if strict else 'TIDAK'} | site terdaftar: {', '.join(sites) if sites else '-'}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nReceiver dihentikan.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
