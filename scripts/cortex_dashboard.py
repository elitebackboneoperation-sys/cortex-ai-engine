"""Cortex Control Panel di port 8790.

Akses hanya dari 127.0.0.1 dan IP Tailscale Mini PC. Dilindungi PIN dari .env
(CORTEX_PANEL_PIN). Bila PIN belum ada, PIN dibuat otomatis dan disimpan di
config/dashboard_config.json.

Fitur:
- Live snapshot xiaomi_cam1 dan xiaomi_cam2 (proxy go2rtc).
- Status semua service dari baris terakhir logs/watchdog.log.
- Tombol cepat jadwal privasi CCTV (aktif/nonaktif, kamera, jam mulai/selesai).
- Tombol cepat cooldown alert gerakan (menit).
- Antrean pending_approval: Setujui / Tolak.

Pakai: python scripts/cortex_dashboard.py
"""
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from core import agent_adapter, cctv_control  # noqa: E402

CONFIG_PATH = BASE_DIR / "config" / "dashboard_config.json"
MOTION_CONFIG = BASE_DIR / "config" / "motion_config.json"
WATCHDOG_LOG = BASE_DIR / "logs" / "watchdog.log"
MOTION_LOG = BASE_DIR / "logs" / "motion_watcher.log"
ENV_PATH = BASE_DIR / ".env"
GO2RTC = "http://127.0.0.1:1984"
COOKIE = "cortex_auth"
CAMERAS = ("xiaomi_cam1", "xiaomi_cam2")


def _load_env() -> None:
    if not ENV_PATH.exists():
        return
    try:
        for line in ENV_PATH.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            if key and key not in os.environ:
                os.environ[key] = value.strip().strip('"').strip("'")
    except OSError:
        pass


_load_env()


def _load_config() -> dict:
    try:
        cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        cfg = {}
    if not isinstance(cfg, dict):
        cfg = {}
    changed = False
    env_pin = (os.environ.get("CORTEX_PANEL_PIN") or "").strip()
    if env_pin:
        cfg["pin_source"] = "env"
    elif not cfg.get("pin"):
        cfg["pin"] = "".join(secrets.choice("0123456789") for _ in range(6))
        cfg["pin_source"] = "generated"
        changed = True
    if not cfg.get("salt"):
        cfg["salt"] = secrets.token_hex(8)
        changed = True
    cfg.setdefault("port", 8790)
    if changed:
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        CONFIG_PATH.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    return cfg


CFG = _load_config()
PIN = (os.environ.get("CORTEX_PANEL_PIN") or "").strip() or str(CFG.get("pin", ""))
SALT = str(CFG["salt"])
PORT = int(CFG.get("port", 8790))
HOSTS = [h.strip() for h in (os.environ.get("CORTEX_PANEL_HOSTS")
                             or "127.0.0.1,100.108.104.80").split(",") if h.strip()]


def _token() -> str:
    return hmac.new(SALT.encode(), PIN.encode(), hashlib.sha256).hexdigest()


AUTH_TOKEN = _token()
BRIDGE = agent_adapter.AgentBridge()


def _client_allowed(ip: str) -> bool:
    return ip in ("127.0.0.1", "::1") or ip.startswith("100.")


def _host_allowed(host: str) -> bool:
    name = (host or "").split(":")[0].lower()
    return name in ("localhost", "127.0.0.1") or name.startswith("100.")


def _tail(path: Path, n: int = 5):
    try:
        lines = [l for l in path.read_text(encoding="utf-8", errors="replace").splitlines() if l.strip()]
        return lines[-n:]
    except OSError:
        return []


def _services() -> dict:
    """Baca baris CHECK terakhir dari watchdog.log menjadi status per service."""
    for line in reversed(_tail(WATCHDOG_LOG, 40)):
        idx = line.find("CHECK ")
        if idx < 0:
            continue
        raw = line[idx + len("CHECK "):].strip()
        try:
            data = json.loads(raw.replace("'", '"'))
        except ValueError:
            continue
        if isinstance(data, dict):
            return {str(k): str(v) for k, v in data.items()}
    return {}


def _streams() -> list:
    try:
        with urllib.request.urlopen(f"{GO2RTC}/api/streams", timeout=3) as r:
            data = json.loads(r.read().decode("utf-8"))
        return list(data.keys()) if isinstance(data, dict) else []
    except Exception:  # noqa: BLE001
        return []


def _motion_cfg() -> dict:
    try:
        data = json.loads(MOTION_CONFIG.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_motion_cfg(cfg: dict) -> None:
    MOTION_CONFIG.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n",
                             encoding="utf-8")


LOGIN_HTML = """<!doctype html><html><body style="font-family:sans-serif;background:#0f172a;color:#e2e8f0;display:grid;place-items:center;height:100vh">
<form method="POST" action="/login" style="background:#1e293b;padding:24px;border-radius:12px">
<h2>CortexCam Dashboard</h2><input name="pin" type="password" placeholder="PIN" autofocus style="padding:8px;font-size:16px"><button style="padding:8px 16px;font-size:16px">Masuk</button></form></body></html>"""

DASH_HTML = """<!doctype html><html><head><meta charset="utf-8"><title>CortexCam</title>
<style>body{font-family:sans-serif;background:#0f172a;color:#e2e8f0;margin:0;padding:16px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:16px}
.card{background:#1e293b;border-radius:12px;padding:14px}h3{margin:0 0 8px}
img{width:100%;border-radius:8px;background:#000;min-height:120px}
button{padding:6px 12px;margin:2px;border:0;border-radius:6px;cursor:pointer}
.on{background:#22c55e;color:#000}.off{background:#ef4444;color:#fff}
input,select{padding:6px;border-radius:6px;border:0;margin:2px}
pre{white-space:pre-wrap;font-size:12px}.ok{color:#22c55e}.bad{color:#f97316}</style></head><body>
<h2>Cortex Control Panel</h2><div class="grid">
<div class="card"><h3>Snapshot Kamera</h3><div id="snaps"></div></div>
<div class="card"><h3>Service</h3><div id="svc">-</div><h3>Watchdog</h3><pre id="wd">-</pre><h3>Motion</h3><pre id="mo">-</pre></div>
<div class="card"><h3>Jadwal Privasi</h3><div id="sch">-</div>
<select id="cam"><option value="xiaomi_cam1">cam1</option><option value="xiaomi_cam2">cam2</option></select>
<input id="start" placeholder="22:00" size="6"><input id="end" placeholder="06:00" size="6">
<button class="on" onclick="sched(true)">Aktifkan</button><button class="off" onclick="sched(false)">Matikan</button></div>
<div class="card"><h3>Cooldown Alert</h3><div id="cd">-</div>
<input id="minutes" placeholder="720" size="6"><button class="on" onclick="cooldown()">Simpan</button></div>
<div class="card"><h3>Persetujuan</h3><pre id="pend">-</pre><div id="pbtns"></div></div>
</div><script>
async function j(u,o){const r=await fetch(u,o);return r.json()}
function sched(on){j('/api/schedule',{method:'POST',headers:{'Content-Type':'application/json'},
 body:JSON.stringify({enabled:on,camera:document.getElementById('cam').value,
 start:document.getElementById('start').value,end:document.getElementById('end').value})}).then(refresh)}
function cooldown(){j('/api/alert_cooldown',{method:'POST',headers:{'Content-Type':'application/json'},
 body:JSON.stringify({minutes:Number(document.getElementById('minutes').value)})}).then(refresh)}
function decide(id,a){j('/api/approve',{method:'POST',headers:{'Content-Type':'application/json'},
 body:JSON.stringify({id:id,action:a})}).then(refresh)}
async function refresh(){
 const s=await j('/api/status');
 document.getElementById('wd').textContent=s.watchdog.join('\\n')||'-';
 document.getElementById('mo').textContent=s.motion.join('\\n')||'-';
 document.getElementById('svc').innerHTML=Object.entries(s.services||{}).map(([k,v])=>
   `<div>${k}: <span class="${v==='ok'?'ok':'bad'}">${v}</span></div>`).join('')||'-';
 document.getElementById('sch').textContent=JSON.stringify(s.schedule,null,1);
 document.getElementById('cd').textContent='cooldown '+(s.cooldown_minutes||0)+' menit';
 const priv=s.private||[];
 document.getElementById('snaps').innerHTML=s.streams.map(c=>
   priv.includes(c)?`<div><b>${c}</b><br>kamera privat (jadwal aktif)</div>`:
   `<div><b>${c}</b><br><img src="/snapshot?cam=${c}&t=${Date.now()}"></div>`).join('')||'-';
 const p=await j('/api/pending');
 document.getElementById('pend').textContent=p.length?JSON.stringify(p,null,1):'kosong';
 document.getElementById('pbtns').innerHTML=p.map(x=>
   `<div>${x.id}: ${(x.text||'').slice(0,60)} <button class="on" onclick="decide('${x.id}','approve')">Setujui</button><button class="off" onclick="decide('${x.id}','reject')">Tolak</button></div>`).join('');
}
setInterval(refresh,3000);refresh();
</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def _authed(self) -> bool:
        cookie = self.headers.get("Cookie", "")
        for part in cookie.split(";"):
            key, _, val = part.strip().partition("=")
            if key == COOKIE and hmac.compare_digest(val, AUTH_TOKEN):
                return True
        return False

    def _guard(self) -> bool:
        if not _client_allowed(self.client_address[0]) or not _host_allowed(self.headers.get("Host", "")):
            self._send(403, b"forbidden", "text/plain")
            return False
        return True

    def _send(self, status: int, body: bytes, ctype: str, extra=None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, status=200):
        self._send(status, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json")

    def _read_json(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length", "0"))
            data = json.loads(self.rfile.read(length).decode("utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:  # noqa: BLE001
            return {}

    def do_GET(self):
        if not self._guard():
            return
        parsed = urlparse(self.path)
        path = parsed.path
        if path == "/":
            if not self._authed():
                self._send(200, LOGIN_HTML.encode(), "text/html; charset=utf-8")
                return
            self._send(200, DASH_HTML.encode(), "text/html; charset=utf-8")
            return
        if not self._authed():
            self._json({"error": "unauthorized"}, 401)
            return
        if path == "/api/status":
            cooldown = int(_motion_cfg().get("cooldown_seconds", 0) or 0) // 60
            self._json({
                "streams": _streams(),
                "schedule": cctv_control.load_schedule(),
                "services": _services(),
                "private": [c for c in CAMERAS if cctv_control.is_private_now(c)],
                "watchdog": _tail(WATCHDOG_LOG, 2),
                "motion": _tail(MOTION_LOG, 4),
                "cooldown_minutes": cooldown,
            })
            return
        if path == "/api/pending":
            self._json(BRIDGE.list_pending())
            return
        if path == "/snapshot":
            cam = (parse_qs(parsed.query).get("cam") or ["xiaomi_cam1"])[0]
            if cam not in CAMERAS:
                self._send(400, b"bad cam", "text/plain")
                return
            if cctv_control.is_private_now(cam):
                self._send(403, b"kamera privat (jadwal privasi aktif)", "text/plain")
                return
            try:
                with urllib.request.urlopen(f"{GO2RTC}/api/frame.jpeg?src={cam}", timeout=8) as r:
                    data = r.read()
                self._send(200, data, "image/jpeg", {"Cache-Control": "no-store"})
            except Exception:  # noqa: BLE001
                self._send(502, b"no frame", "text/plain")
            return
        self._send(404, b"not found", "text/plain")

    def do_POST(self):
        if not self._guard():
            return
        path = urlparse(self.path).path
        if path == "/login":
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length).decode("utf-8", errors="replace")
            pin = (parse_qs(raw).get("pin") or [""])[0]
            if PIN and hmac.compare_digest(pin, PIN):
                self._send(303, b"", "text/plain", {"Location": "/",
                          "Set-Cookie": f"{COOKIE}={AUTH_TOKEN}; HttpOnly; SameSite=Strict; Path=/"})
            else:
                self._send(401, b"PIN salah", "text/plain")
            return
        if not self._authed():
            self._json({"error": "unauthorized"}, 401)
            return
        if path == "/api/schedule":
            body = self._read_json()
            cfg = cctv_control.load_schedule()
            if "enabled" in body:
                cfg["enabled"] = bool(body["enabled"])
            if body.get("camera") in CAMERAS:
                cfg["camera"] = body["camera"]
            for key in ("start", "end"):
                val = str(body.get(key) or "").strip()
                if re.fullmatch(r"\d{1,2}:\d{2}", val):
                    sh, sm = val.split(":")
                    cfg["disable_start" if key == "start" else "disable_end"] = \
                        f"{int(sh):02d}:{int(sm):02d}"
            cctv_control.save_schedule(cfg)
            applied = cctv_control.apply_now()
            self._json({"ok": True, "schedule": cctv_control.load_schedule(),
                        "applied": applied.get("applied", {})})
            return
        if path == "/api/alert_cooldown":
            body = self._read_json()
            try:
                minutes = int(body.get("minutes", 0))
            except (TypeError, ValueError):
                minutes = 0
            if not 1 <= minutes <= 1440:
                self._json({"ok": False, "reason": "minutes_1_1440"}, 400)
                return
            cfg = _motion_cfg()
            cfg["cooldown_seconds"] = minutes * 60
            _save_motion_cfg(cfg)
            self._json({"ok": True, "cooldown_minutes": minutes})
            return
        if path == "/api/approve":
            body = self._read_json()
            entry_id = str(body.get("id", ""))
            action = body.get("action")
            if action == "approve":
                self._json(BRIDGE.approve(entry_id))
            elif action == "reject":
                self._json(BRIDGE.reject(entry_id))
            else:
                self._json({"ok": False, "reason": "bad_action"}, 400)
            return
        self._send(404, b"not found", "text/plain")

    def log_message(self, fmt, *args):
        return


def main():
    servers = []
    for host in HOSTS:
        try:
            srv = ThreadingHTTPServer((host, PORT), Handler)
        except OSError as exc:
            print(f"bind {host}:{PORT} gagal: {type(exc).__name__}")
            continue
        servers.append(srv)
        print(f"CortexCam dashboard aktif di http://{host}:{PORT} (PIN aktif)")
    if not servers:
        raise SystemExit("tidak ada alamat yang bisa dipakai")
    for srv in servers[1:]:
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    servers[0].serve_forever()


if __name__ == "__main__":
    main()
