"""Cortex Control Panel di port 8790.

Akses hanya dari 127.0.0.1 dan IP Tailscale Mini PC. Dilindungi PIN dari .env
(CORTEX_PANEL_PIN). Bila PIN belum ada, PIN dibuat otomatis dan disimpan di
config/dashboard_config.json.

Fitur:
- Live snapshot xiaomi_cam1 dan xiaomi_cam2 (proxy go2rtc).
- Status real-time layanan sistem & metrik Mini PC (CPU, RAM, Uptime, AI FPS).
- Watchdog Logs & Motion Events (AI Timeline).
- Pengaturan Jadwal Privasi, Cooldown Alert (detik), dan Sensitivitas AI (%).
- Paula & Owner Bridge (outbox, inbox, antrean revisi) & Persetujuan (Approval Queue).

Pakai: python scripts/cortex_dashboard.py
"""
import ctypes
import datetime
import hashlib
import hmac
import json
import os
import re
import secrets
import socket
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from core import agent_adapter, cctv_control, ptz_control, whatsapp_alerts  # noqa: E402

CONFIG_PATH = BASE_DIR / "config" / "dashboard_config.json"
MOTION_CONFIG = BASE_DIR / "config" / "motion_config.json"
WATCHDOG_LOG = BASE_DIR / "logs" / "watchdog.log"
MOTION_LOG = BASE_DIR / "logs" / "motion_watcher.log"
MOTION_HEARTBEAT = BASE_DIR / "logs" / "motion_heartbeat.txt"
EVENT_MANAGER_LOG = BASE_DIR / "logs" / "event_manager.log"
ENV_PATH = BASE_DIR / ".env"
GO2RTC = "http://127.0.0.1:1984"
COOKIE = "cortex_auth"
BRIDGE_QUEUE = Path(r"C:\buffy-bridge\logs\revision_queue.jsonl")
BRIDGE_DIR = Path(r"C:\buffy-bridge")
BRIDGE_INBOX = BRIDGE_DIR / "inbox" / "paula_correction.json"
BRIDGE_OUTBOX = BRIDGE_DIR / "outbox" / "latest_result.md"
CAMERAS = ("xiaomi_cam1", "xiaomi_cam2")
START_TIME = time.time()

_CPU_LOCK = threading.Lock()
_LAST_CPU_TIMES = None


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


def _port_open(port: int, host: str = "127.0.0.1", timeout: float = 0.35) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _file_age_seconds(path: Path) -> float | None:
    try:
        if not path.exists():
            return None
        return max(0.0, time.time() - path.stat().st_mtime)
    except OSError:
        return None


def _service_checks(wd_svc: dict, motion_cfg: dict) -> list:
    """Bangun daftar status layanan real-time untuk panel Status Layanan."""
    recv_ok = wd_svc.get("receiver") == "ok" or _port_open(8787)
    hb_age = _file_age_seconds(MOTION_HEARTBEAT)
    motion_ok = wd_svc.get("motion") == "ok" or (hb_age is not None and hb_age < 180)
    em_age = _file_age_seconds(EVENT_MANAGER_LOG)
    unified_ok = em_age is not None and em_age < 3600 * 24
    ai_ok = (wd_svc.get("ollama") == "ok" or wd_svc.get("go2rtc") == "ok") and bool(motion_cfg.get("enabled", True))
    go2rtc_ok = wd_svc.get("go2rtc") == "ok" or _port_open(1984)

    return [
        {
            "key": "dashboard",
            "name": "Dashboard Web",
            "detail": f"Port {PORT}",
            "status": "ok",
            "label": "Online",
        },
        {
            "key": "receiver",
            "name": "Ingest Receiver",
            "detail": "Port 8787",
            "status": "ok" if recv_ok else "bad",
            "label": "Online" if recv_ok else "Offline",
        },
        {
            "key": "motion",
            "name": "Motion Watcher",
            "detail": f"HB {int(hb_age)}s" if hb_age is not None else "No HB",
            "status": "ok" if motion_ok else "warn",
            "label": "Running" if motion_ok else "Stale",
        },
        {
            "key": "unified",
            "name": "Unified Monitor",
            "detail": "Event Manager",
            "status": "ok" if unified_ok else "warn",
            "label": "Active" if unified_ok else "Idle",
        },
        {
            "key": "ai",
            "name": "AI Inference Engine (YOLOv8)",
            "detail": "go2rtc + Vision" if go2rtc_ok else "Offline",
            "status": "ok" if ai_ok else "warn",
            "label": "Ready" if ai_ok else "Standby",
        },
    ]


class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


class _FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", ctypes.c_ulong), ("dwHighDateTime", ctypes.c_ulong)]


def _ft_to_int(ft: _FILETIME) -> int:
    return (ft.dwHighDateTime << 32) | ft.dwLowDateTime


def _cpu_percent() -> float:
    global _LAST_CPU_TIMES
    if os.name != "nt":
        return 0.0
    try:
        idle, kernel, user = _FILETIME(), _FILETIME(), _FILETIME()
        if not ctypes.windll.kernel32.GetSystemTimes(
            ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)
        ):
            return 0.0
        cur = (_ft_to_int(idle), _ft_to_int(kernel), _ft_to_int(user))
        with _CPU_LOCK:
            prev = _LAST_CPU_TIMES
            _LAST_CPU_TIMES = cur
        if prev is None:
            return 0.0
        d_idle = cur[0] - prev[0]
        d_total = (cur[1] - prev[1]) + (cur[2] - prev[2])
        if d_total <= 0:
            return 0.0
        pct = (1.0 - (d_idle / d_total)) * 100.0
        return round(max(0.0, min(100.0, pct)), 1)
    except Exception:  # noqa: BLE001
        return 0.0


def _system_metrics(motion_cfg: dict) -> dict:
    ram_total_gb = 8.0
    ram_used_gb = 0.0
    ram_pct = 0
    uptime_str = "-"
    if os.name == "nt":
        try:
            mem = _MEMORYSTATUSEX()
            mem.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(mem)):
                ram_total_gb = round(mem.ullTotalPhys / (1024 ** 3), 1)
                used = mem.ullTotalPhys - mem.ullAvailPhys
                ram_used_gb = round(used / (1024 ** 3), 1)
                ram_pct = int(mem.dwMemoryLoad)
        except Exception:  # noqa: BLE001
            pass
        try:
            ms = ctypes.windll.kernel32.GetTickCount64()
            secs = int(ms // 1000)
            days, rem = divmod(secs, 86400)
            hours, rem = divmod(rem, 3600)
            mins, _ = divmod(rem, 60)
            uptime_str = f"{days}d {hours}h {mins}m" if days else f"{hours}h {mins}m"
        except Exception:  # noqa: BLE001
            pass
    else:
        secs = int(time.time() - START_TIME)
        hours, rem = divmod(secs, 3600)
        mins, _ = divmod(rem, 60)
        uptime_str = f"{hours}h {mins}m"

    poll_sec = float(motion_cfg.get("poll_interval_seconds") or 2.0)
    ai_fps = round(1.0 / max(0.1, poll_sec), 1)
    tailscale_online = any(h.startswith("100.") for h in HOSTS)
    bridge_ok = BRIDGE_DIR.exists()
    bridge_pending = BRIDGE_INBOX.exists()

    return {
        "cpu_percent": _cpu_percent(),
        "ram_used_gb": ram_used_gb,
        "ram_total_gb": ram_total_gb,
        "ram_percent": ram_pct,
        "ai_fps": ai_fps,
        "uptime": uptime_str,
        "tailscale_online": tailscale_online,
        "bridge_status": "Pending" if bridge_pending else ("Online" if bridge_ok else "Offline"),
        "bridge_online": bridge_ok,
    }


def _streams_info() -> tuple[list, dict]:
    try:
        with urllib.request.urlopen(f"{GO2RTC}/api/streams", timeout=2.5) as r:
            data = json.loads(r.read().decode("utf-8"))
        if not isinstance(data, dict):
            return [], {}
        meta = {}
        for name, info in data.items():
            producers = info.get("producers") if isinstance(info, dict) else []
            active_prod = 0
            if isinstance(producers, list):
                active_prod = sum(1 for p in producers if isinstance(p, dict) and p.get("medias"))
            meta[name] = {
                "producers": len(producers) if isinstance(producers, list) else 0,
                "active": active_prod > 0 or bool(producers),
            }
        return list(data.keys()), meta
    except Exception:  # noqa: BLE001
        return [], {}


def _motion_cfg() -> dict:
    try:
        data = json.loads(MOTION_CONFIG.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_motion_cfg(cfg: dict) -> None:
    MOTION_CONFIG.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n",
                             encoding="utf-8")


def _sensitivity_from_cfg(cfg: dict) -> int:
    if "ai_sensitivity" in cfg:
        try:
            return max(10, min(100, int(cfg["ai_sensitivity"])))
        except (TypeError, ValueError):
            pass
    diff = float(cfg.get("diff_mean_threshold", 8.0) or 8.0)
    # diff 2.0 -> 95%, diff 8.0 -> 70%, diff 20.0 -> 20%
    return max(10, min(100, int(round(103.0 - (diff * 4.15)))))


def _parse_motion_events(limit: int = 12) -> list:
    events = []
    for line in reversed(_tail(MOTION_LOG, limit * 2)):
        ts = ""
        msg = line
        try:
            obj = json.loads(line)
            if isinstance(obj, dict):
                ts = str(obj.get("ts") or "")
                msg = str(obj.get("msg") or "")
        except ValueError:
            pass
        cam = None
        for c in CAMERAS:
            if c in msg:
                cam = c
                break
        if msg == "watcher_start":
            kind = "system"
            title = "Motion Watcher Started"
            detail = "Engine monitoring aktif"
        elif msg.startswith("alert "):
            kind = "alert"
            title = f"Deteksi Gerakan ({cam or 'kamera'})"
            detail = msg
        else:
            kind = "info"
            title = cam or "Motion Event"
            detail = msg
        events.append({
            "ts": ts,
            "camera": cam,
            "kind": kind,
            "title": title,
            "detail": detail,
            "thumbnail": f"/snapshot?cam={cam}" if cam else "",
        })
        if len(events) >= limit:
            break
    return events


LOGIN_HTML = r"""<!doctype html>
<html lang="id">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Cortex Control Panel - Login</title>
<style>
*{box-sizing:border-box}
body{margin:0;min-height:100vh;display:grid;place-items:center;background:#0B111E;color:#F8FAFC;font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
.login-card{width:100%;max-width:380px;background:#111927;border:1px solid #1E293B;border-radius:12px;padding:28px;box-shadow:0 20px 50px rgba(0,0,0,.45)}
.brand{display:flex;align-items:center;gap:10px;margin-bottom:6px}
.dot{width:10px;height:10px;border-radius:50%;background:#06B6D4;box-shadow:0 0 12px #06B6D4}
h2{margin:0;font-size:18px;letter-spacing:.04em}
.sub{color:#94A3B8;font-size:12px;margin-bottom:20px}
input{width:100%;padding:11px 12px;border-radius:8px;border:1px solid #283548;background:#182234;color:#F8FAFC;font-size:15px;outline:none;margin-bottom:14px}
input:focus{border-color:#06B6D4}
button{width:100%;padding:11px;border-radius:8px;border:0;background:#06B6D4;color:#06121E;font-weight:700;font-size:14px;cursor:pointer}
button:hover{background:#38BDF8}
</style>
</head>
<body>
<form class="login-card" method="POST" action="/login">
  <div class="brand"><span class="dot"></span><h2>CORTEX CONTROL PANEL</h2></div>
  <div class="sub">AI-Powered Security &amp; Automation • Mini PC (100.108.104.80)</div>
  <input name="pin" type="password" placeholder="Masukkan PIN Akses" autofocus required>
  <button type="submit">Masuk Dashboard</button>
</form>
</body>
</html>"""

DASH_HTML = r"""<!doctype html>
<html lang="id">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>CORTEX CONTROL PANEL</title>
<style>
:root{
  --bg:#0B111E;
  --card:#111927;
  --border:#1E293B;
  --sub:#182234;
  --sub-border:#283548;
  --cyan:#06B6D4;
  --cyan-hi:#38BDF8;
  --green:#10B981;
  --indigo:#6366F1;
  --red:#EF4444;
  --amber:#F59E0B;
  --text:#F8FAFC;
  --muted:#94A3B8;
}
*{box-sizing:border-box}
html,body{margin:0;padding:0;background:var(--bg);color:var(--text);font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;font-size:13px;line-height:1.45}
::-webkit-scrollbar{width:6px;height:6px}
::-webkit-scrollbar-track{background:var(--bg)}
::-webkit-scrollbar-thumb{background:#283548;border-radius:3px}

.app{max-width:1680px;margin:0 auto;padding:12px 16px 20px}

/* TOP BAR */
.topbar{
  display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;
  background:var(--card);border:1px solid var(--border);border-radius:10px;
  padding:10px 16px;margin-bottom:14px;
}
.brand-box{display:flex;align-items:center;gap:12px}
.brand-logo{
  width:34px;height:34px;border-radius:8px;background:rgba(6,182,212,.14);
  border:1px solid rgba(6,182,212,.35);display:grid;place-items:center;color:var(--cyan-hi);flex-shrink:0
}
.brand-title{font-size:15px;font-weight:700;letter-spacing:.05em;color:var(--text)}
.brand-sub{font-size:11px;color:var(--muted);margin-top:1px}

.status-pills{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.stat-pill{
  display:inline-flex;align-items:center;gap:6px;padding:5px 10px;border-radius:999px;
  background:var(--sub);border:1px solid var(--sub-border);font-size:11.5px;color:var(--text);white-space:nowrap
}
.stat-pill .lbl{color:var(--muted)}
.dot{width:7px;height:7px;border-radius:50%;display:inline-block;flex-shrink:0}
.dot.ok{background:var(--green);box-shadow:0 0 8px rgba(16,185,129,.7)}
.dot.cyan{background:var(--cyan-hi);box-shadow:0 0 8px rgba(56,189,248,.6)}
.dot.indigo{background:var(--indigo);box-shadow:0 0 8px rgba(99,102,241,.6)}
.dot.warn{background:var(--amber)}
.dot.bad{background:var(--red)}

.top-actions{display:flex;align-items:center;gap:8px}
.icon-btn{
  position:relative;width:32px;height:32px;border-radius:8px;background:var(--sub);
  border:1px solid var(--sub-border);color:var(--muted);display:grid;place-items:center;cursor:pointer
}
.icon-btn:hover{color:var(--text);border-color:var(--cyan)}
.notif-count{
  position:absolute;top:-5px;right:-5px;min-width:16px;height:16px;padding:0 4px;border-radius:999px;
  background:var(--red);color:#fff;font-size:10px;font-weight:700;display:none;align-items:center;justify-content:center
}
.conn-pill{
  display:inline-flex;align-items:center;gap:6px;padding:5px 11px;border-radius:999px;
  background:rgba(16,185,129,.12);border:1px solid rgba(16,185,129,.35);color:#6EE7B7;font-size:11.5px;font-weight:600
}
.conn-pill.offline{background:rgba(239,68,68,.12);border-color:rgba(239,68,68,.35);color:#FCA5A5}

.banner{
  display:none;background:rgba(239,68,68,.14);border:1px solid rgba(239,68,68,.4);
  color:#FECACA;padding:9px 14px;border-radius:10px;margin-bottom:12px;font-size:12.5px
}

/* 3-COLUMN GRID */
.main-grid{display:grid;grid-template-columns:1.12fr 1fr 1fr;gap:14px;align-items:start}
@media(max-width:1200px){.main-grid{grid-template-columns:1fr 1fr}}
@media(max-width:820px){.main-grid{grid-template-columns:1fr}}
.col{display:flex;flex-direction:column;gap:14px;min-width:0}

/* CARDS */
.card{
  background:var(--card);border:1px solid var(--border);border-radius:10px;padding:14px;min-width:0
}
.card-head{display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:11px}
.card-title{font-size:13.5px;font-weight:600;color:var(--text);display:flex;align-items:center;gap:7px;margin:0}
.card-sub{font-size:11px;color:var(--muted)}

/* CAMERA PANELS */
.cam-box{
  position:relative;aspect-ratio:16/9;background:#05080F;border-radius:8px;overflow:hidden;
  border:1px solid var(--sub-border)
}
.cam-box img{width:100%;height:100%;object-fit:cover;display:block}
.cam-top-overlay{
  position:absolute;top:8px;left:8px;right:8px;display:flex;justify-content:space-between;align-items:center;pointer-events:none
}
.live-tag{
  display:inline-flex;align-items:center;gap:5px;padding:3px 8px;border-radius:6px;
  background:rgba(11,17,30,.78);border:1px solid rgba(255,255,255,.12);font-size:11px;font-weight:600;color:#F8FAFC
}
.cam-ts{
  padding:3px 8px;border-radius:6px;background:rgba(11,17,30,.78);border:1px solid rgba(255,255,255,.12);
  font-family:ui-monospace,Consolas,monospace;font-size:11px;color:#CBD5E1
}
.ai-overlay-box{
  position:absolute;left:12%;top:22%;width:32%;height:48%;border:1.5px dashed rgba(6,182,212,.75);
  border-radius:6px;pointer-events:none;display:flex;align-items:flex-start;justify-content:flex-start
}
.ai-overlay-tag{
  background:rgba(6,182,212,.88);color:#04121D;font-size:10px;font-weight:700;padding:1px 6px;border-radius:4px 0 4px 0
}
.cam-bottom-overlay{
  position:absolute;left:8px;right:8px;bottom:8px;display:flex;justify-content:space-between;align-items:center;pointer-events:none
}
.cam-badge{
  padding:3px 8px;border-radius:6px;background:rgba(11,17,30,.82);font-size:11px;color:#E2E8F0;
  border:1px solid rgba(255,255,255,.1)
}
.cam-controls{display:flex;align-items:center;justify-content:space-between;gap:6px;margin-top:9px;flex-wrap:wrap}
.btn-group{display:flex;align-items:center;gap:6px;flex-wrap:wrap}

/* BUTTONS & INPUTS */
button,.btn{
  display:inline-flex;align-items:center;gap:5px;padding:6px 11px;border-radius:7px;
  border:1px solid var(--sub-border);background:var(--sub);color:var(--text);
  font-size:12px;font-weight:500;cursor:pointer;transition:border-color .15s,background .15s
}
button:hover{border-color:var(--cyan);background:#1E2A3F}
.btn-cyan{background:var(--cyan);border-color:var(--cyan);color:#04121D;font-weight:600}
.btn-cyan:hover{background:var(--cyan-hi);border-color:var(--cyan-hi)}
.btn-green{background:var(--green);border-color:var(--green);color:#041E14;font-weight:600}
.btn-green:hover{background:#34D399;border-color:#34D399}
.btn-indigo{background:var(--indigo);border-color:var(--indigo);color:#fff;font-weight:600}
.btn-indigo:hover{background:#818CF8;border-color:#818CF8}
.btn-red{background:rgba(239,68,68,.16);border-color:rgba(239,68,68,.45);color:#FCA5A5;font-weight:600}
.btn-red:hover{background:var(--red);border-color:var(--red);color:#fff}
.btn-sm{padding:4px 9px;font-size:11.5px}

input,select,textarea{
  background:var(--sub);border:1px solid var(--sub-border);border-radius:7px;
  color:var(--text);padding:6px 9px;font-size:12.5px;outline:none;font-family:inherit
}
input:focus,select:focus,textarea:focus{border-color:var(--cyan)}
textarea{width:100%;resize:vertical}

/* SYSTEM SERVICES LIST */
.svc-list{display:flex;flex-direction:column;gap:7px}
.svc-row{
  display:flex;align-items:center;justify-content:space-between;gap:8px;
  padding:8px 10px;border-radius:8px;background:var(--sub);border:1px solid var(--sub-border)
}
.svc-name{font-weight:500;color:var(--text);font-size:12.5px}
.svc-meta{font-size:11px;color:var(--muted)}
.tag{
  display:inline-flex;align-items:center;gap:5px;padding:2px 8px;border-radius:999px;font-size:11px;font-weight:600
}
.tag.ok{background:rgba(16,185,129,.14);color:#6EE7B7;border:1px solid rgba(16,185,129,.35)}
.tag.warn{background:rgba(245,158,11,.14);color:#FCD34D;border:1px solid rgba(245,158,11,.35)}
.tag.bad{background:rgba(239,68,68,.14);color:#FCA5A5;border:1px solid rgba(239,68,68,.35)}
.tag.indigo{background:rgba(99,102,241,.16);color:#C7D2FE;border:1px solid rgba(99,102,241,.4)}

/* TERMINAL LOGS */
.terminal{
  font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:11.5px;line-height:1.5;
  background:#070B14;border:1px solid var(--sub-border);border-radius:8px;padding:9px 10px;
  max-height:190px;overflow-y:auto;color:#CBD5E1;white-space:pre-wrap;word-break:break-word
}

/* MOTION TIMELINE */
.timeline{display:flex;flex-direction:column;gap:8px;max-height:260px;overflow-y:auto}
.event-item{
  display:flex;align-items:center;gap:10px;padding:7px 9px;border-radius:8px;
  background:var(--sub);border:1px solid var(--sub-border)
}
.event-thumb{
  width:58px;height:36px;border-radius:5px;object-fit:cover;background:#070B14;
  border:1px solid var(--sub-border);flex-shrink:0;display:grid;place-items:center;color:var(--muted);font-size:10px
}
.event-body{min-width:0;flex:1}
.event-title{font-size:12px;font-weight:600;color:var(--text);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.event-meta{font-size:11px;color:var(--muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}

/* PRIVACY & CONTROLS */
.form-row{display:flex;align-items:center;justify-content:space-between;gap:10px;padding:7px 0;border-bottom:1px solid rgba(30,41,59,.7)}
.form-row:last-child{border-bottom:0}
.switch{position:relative;display:inline-block;width:40px;height:22px;flex-shrink:0}
.switch input{opacity:0;width:0;height:0}
.slider-sw{
  position:absolute;cursor:pointer;inset:0;background:#283548;border-radius:999px;transition:.2s
}
.slider-sw:before{
  content:"";position:absolute;height:16px;width:16px;left:3px;bottom:3px;background:#F8FAFC;border-radius:50%;transition:.2s
}
.switch input:checked + .slider-sw{background:var(--green)}
.switch input:checked + .slider-sw:before{transform:translateX(18px)}
.grid-2{display:grid;grid-template-columns:1fr 1fr;gap:8px}
.field-lbl{font-size:11px;color:var(--muted);margin-bottom:4px;display:block}
input[type=range]{width:100%;accent-color:var(--cyan);padding:0;border:0;background:transparent}

/* BRIDGE */
.outbox-pre{
  font-family:ui-monospace,Consolas,monospace;font-size:11.5px;background:#070B14;
  border:1px solid var(--sub-border);border-radius:8px;padding:8px 10px;max-height:110px;overflow:auto;
  color:#E2E8F0;white-space:pre-wrap;margin:6px 0 10px
}
.queue-list{display:flex;flex-direction:column;gap:6px;max-height:140px;overflow-y:auto;margin-top:6px}
.queue-item{
  display:flex;align-items:center;justify-content:space-between;gap:8px;padding:6px 9px;
  border-radius:7px;background:var(--sub);border:1px solid var(--sub-border);font-size:11.5px
}

/* TABLES */
table{width:100%;border-collapse:collapse;font-size:12px}
th,td{padding:7px 6px;border-bottom:1px solid var(--border);text-align:left}
th{color:var(--muted);font-weight:600;font-size:11px;text-transform:uppercase;letter-spacing:.04em}

/* MODAL */
.modal-bg{
  position:fixed;inset:0;background:rgba(5,8,15,.72);display:none;align-items:center;justify-content:center;z-index:50;padding:16px
}
.modal-box{
  width:100%;max-width:420px;background:var(--card);border:1px solid var(--border);border-radius:10px;padding:16px
}

/* PTZ 360 CONTROL WIDGET */
.ptz-card:focus{outline:1px solid var(--cyan)}
.ptz-body{display:grid;grid-template-columns:156px 1fr 1fr;gap:12px;align-items:center}
@media(max-width:680px){.ptz-body{grid-template-columns:1fr}}
.dpad{
  position:relative;width:148px;height:148px;border-radius:50%;
  background:radial-gradient(circle at center,#182234 0%,#0E1624 72%);
  border:1px solid var(--sub-border);margin:0 auto;user-select:none;touch-action:none
}
.dpad-btn{
  position:absolute;width:30px;height:30px;padding:0;border-radius:50%;
  display:grid;place-items:center;font-size:11px;background:#182234;border:1px solid #283548;color:var(--text)
}
.dpad-btn:hover:not(:disabled){border-color:var(--cyan);color:var(--cyan-hi)}
.dpad-btn:active:not(:disabled){background:rgba(6,182,212,.22)}
.dpad-btn:disabled{opacity:.4;cursor:not-allowed}
.dpad-home{
  position:absolute;left:50%;top:50%;transform:translate(-50%,-50%);
  width:46px;height:46px;border-radius:50%;font-size:10px;font-weight:700;letter-spacing:.03em;
  background:rgba(6,182,212,.14);border:1px solid rgba(6,182,212,.5);color:var(--cyan-hi);padding:0;display:grid;place-items:center
}
.dpad-home:disabled{opacity:.35;cursor:not-allowed;border-color:#283548;color:var(--muted)}
.ptz-mid{display:flex;flex-direction:column;gap:8px}
.angle-grid{display:grid;grid-template-columns:1fr 1fr;gap:6px}
.angle-box{
  background:var(--sub);border:1px solid var(--sub-border);border-radius:7px;padding:6px 8px;text-align:center
}
.angle-box .lbl{font-size:10px;color:var(--muted);text-transform:uppercase}
.angle-box .val{font-size:14px;font-weight:700;color:var(--cyan-hi);font-family:ui-monospace,Consolas,monospace}
.ptz-right{display:flex;flex-direction:column;gap:8px}
.sleep-btn{
  display:flex;align-items:center;justify-content:center;gap:6px;width:100%;padding:7px 10px;
  border-radius:7px;background:var(--sub);border:1px solid var(--sub-border);color:var(--text);font-weight:600
}
.sleep-btn.active{
  background:rgba(245,158,11,.15);border:1.5px solid var(--amber);color:#FCD34D;
  box-shadow:0 0 12px rgba(245,158,11,.22)
}
.preset-row{display:grid;grid-template-columns:repeat(3,1fr);gap:6px}
.preset-btn{justify-content:center;padding:6px 4px;font-size:11px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
</style>
</head>
<body>
<div class="app">

  <!-- TOP BAR -->
  <header class="topbar">
    <div class="brand-box">
      <div class="brand-logo">
        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
          <path d="M12 2L3 7v6c0 5.55 3.84 10.74 9 12 5.16-1.26 9-6.45 9-12V7l-9-5z"/>
          <circle cx="12" cy="12" r="3"/>
        </svg>
      </div>
      <div>
        <div class="brand-title">CORTEX CONTROL PANEL</div>
        <div class="brand-sub">AI-Powered Security &amp; Automation • Mini PC (100.108.104.80)</div>
      </div>
    </div>

    <div class="status-pills">
      <div class="stat-pill"><span id="dotTailscale" class="dot ok"></span><span class="lbl">Tailscale</span><strong id="valTailscale">Online</strong></div>
      <div class="stat-pill"><span id="dotBridge" class="dot indigo"></span><span class="lbl">Paula AI Bridge</span><strong id="valBridge">Online</strong></div>
      <div class="stat-pill"><span class="lbl">CPU</span><strong id="valCpu">-</strong></div>
      <div class="stat-pill"><span class="lbl">RAM</span><strong id="valRam">-</strong></div>
      <div class="stat-pill"><span class="lbl">AI FPS</span><strong id="valFps">-</strong></div>
      <div class="stat-pill"><span class="lbl">Uptime</span><strong id="valUptime">-</strong></div>
    </div>

    <div class="top-actions">
      <button class="icon-btn" title="Notifikasi" onclick="scrollToCard('cardApproval')">
        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
          <path d="M18 8A6 6 0 0 0 6 8c0 7-3 9-3 9h18s-3-2-3-9"/><path d="M13.73 21a2 2 0 0 1-3.46 0"/>
        </svg>
        <span id="notifBadge" class="notif-count">0</span>
      </button>
      <button class="icon-btn" title="Pengaturan" onclick="openSettings()">
        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
          <circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9c.26.604.852.997 1.51 1H21a2 2 0 0 1 0 4h-.09c-.658.003-1.25.396-1.51 1z"/>
        </svg>
      </button>
      <div id="connPill" class="conn-pill"><span class="dot ok"></span><span id="connText">Connected</span></div>
    </div>
  </header>

  <div id="banner" class="banner">Peringatan: salah satu stream kamera mengalami packet loss atau gagal dimuat berulang.</div>

  <!-- 3-COLUMN LAYOUT -->
  <div class="main-grid">

    <!-- KOLOM KIRI: KAMERA LIVE -->
    <div class="col">
      <div class="card" id="camCard-xiaomi_cam1">
        <div class="card-head">
          <h3 class="card-title"><span class="dot cyan"></span>xiaomi_cam1 <span class="card-sub">• Carport / Halaman Depan</span></h3>
          <span id="camPriv-xiaomi_cam1" class="tag ok">Public</span>
        </div>
        <div class="cam-box" id="camWrap-xiaomi_cam1">
          <img id="img-xiaomi_cam1" alt="xiaomi_cam1">
          <div class="cam-top-overlay">
            <span class="live-tag"><span id="liveDot-xiaomi_cam1" class="dot ok"></span><span id="liveTxt-xiaomi_cam1">LIVE • 1080p • 1 FPS</span></span>
            <span class="cam-ts" id="ts-xiaomi_cam1">--:--:--</span>
          </div>
          <div class="ai-overlay-box" id="aiBox-xiaomi_cam1">
            <span class="ai-overlay-tag">YOLOv8 AI: STANDBY</span>
          </div>
          <div class="cam-bottom-overlay">
            <span id="st-xiaomi_cam1" class="cam-badge">Connecting...</span>
            <span id="sig-xiaomi_cam1" class="cam-badge">Signal: -</span>
          </div>
        </div>
        <div class="cam-controls">
          <div class="btn-group">
            <button class="btn-sm" onclick="takeSnapshot('xiaomi_cam1')">Snapshot</button>
            <button class="btn-sm" id="playBtn-xiaomi_cam1" onclick="togglePlay('xiaomi_cam1')">Pause</button>
            <button class="btn-sm" onclick="goFullscreen('camWrap-xiaomi_cam1')">Fullscreen</button>
          </div>
          <button class="btn-sm btn-cyan" id="aiBtn-xiaomi_cam1" onclick="toggleAI('xiaomi_cam1')">AI: ON</button>
        </div>
      </div>

      <div class="card" id="camCard-xiaomi_cam2">
        <div class="card-head">
          <h3 class="card-title"><span class="dot cyan"></span>xiaomi_cam2 <span class="card-sub">• Ruang Tamu / Entrance</span></h3>
          <span id="camPriv-xiaomi_cam2" class="tag ok">Public</span>
        </div>
        <div class="cam-box" id="camWrap-xiaomi_cam2">
          <img id="img-xiaomi_cam2" alt="xiaomi_cam2">
          <div class="cam-top-overlay">
            <span class="live-tag"><span id="liveDot-xiaomi_cam2" class="dot ok"></span><span id="liveTxt-xiaomi_cam2">LIVE • 1080p • 1 FPS</span></span>
            <span class="cam-ts" id="ts-xiaomi_cam2">--:--:--</span>
          </div>
          <div class="ai-overlay-box" id="aiBox-xiaomi_cam2">
            <span class="ai-overlay-tag">YOLOv8 AI: STANDBY</span>
          </div>
          <div class="cam-bottom-overlay">
            <span id="st-xiaomi_cam2" class="cam-badge">Connecting...</span>
            <span id="sig-xiaomi_cam2" class="cam-badge">Signal: -</span>
          </div>
        </div>
        <div class="cam-controls">
          <div class="btn-group">
            <button class="btn-sm" onclick="takeSnapshot('xiaomi_cam2')">Snapshot</button>
            <button class="btn-sm" id="playBtn-xiaomi_cam2" onclick="togglePlay('xiaomi_cam2')">Pause</button>
            <button class="btn-sm" onclick="goFullscreen('camWrap-xiaomi_cam2')">Fullscreen</button>
          </div>
          <button class="btn-sm btn-cyan" id="aiBtn-xiaomi_cam2" onclick="toggleAI('xiaomi_cam2')">AI: ON</button>
        </div>
      </div>

      <!-- PTZ 360 CAMERA CONTROL WIDGET -->
      <div class="card ptz-card" id="ptzCard" tabindex="0">
        <div class="card-head">
          <h3 class="card-title"><span class="dot cyan"></span>PTZ 360 Camera Control</h3>
          <div style="display:flex;align-items:center;gap:6px">
            <span id="ptzStateTag" class="tag ok">Ready</span>
            <select id="ptzCamSel" onchange="loadPtzStatus()" style="padding:3px 7px;font-size:11.5px">
              <option value="xiaomi_cam1">xiaomi_cam1</option>
              <option value="xiaomi_cam2">xiaomi_cam2</option>
            </select>
          </div>
        </div>

        <div class="ptz-body">
          <!-- Kiri: Circular 8-way D-Pad + HOME -->
          <div class="dpad" aria-label="PTZ 8-way directional pad">
            <button class="dpad-btn" style="left:59px;top:6px" title="Atas" onpointerdown="ptzMove('up','start')" onpointerup="ptzMove('up','stop')" onpointerleave="ptzMove('up','stop')" onpointercancel="ptzMove('up','stop')">▲</button>
            <button class="dpad-btn" style="left:99px;top:21px" title="Kanan Atas" onpointerdown="ptzMove('up_right','start')" onpointerup="ptzMove('up_right','stop')" onpointerleave="ptzMove('up_right','stop')" onpointercancel="ptzMove('up_right','stop')">↗</button>
            <button class="dpad-btn" style="left:112px;top:59px" title="Kanan" onpointerdown="ptzMove('right','start')" onpointerup="ptzMove('right','stop')" onpointerleave="ptzMove('right','stop')" onpointercancel="ptzMove('right','stop')">▶</button>
            <button class="dpad-btn" style="left:99px;top:97px" title="Kanan Bawah" onpointerdown="ptzMove('down_right','start')" onpointerup="ptzMove('down_right','stop')" onpointerleave="ptzMove('down_right','stop')" onpointercancel="ptzMove('down_right','stop')">↘</button>
            <button class="dpad-btn" style="left:59px;top:112px" title="Bawah" onpointerdown="ptzMove('down','start')" onpointerup="ptzMove('down','stop')" onpointerleave="ptzMove('down','stop')" onpointercancel="ptzMove('down','stop')">▼</button>
            <button class="dpad-btn" style="left:19px;top:97px" title="Kiri Bawah" onpointerdown="ptzMove('down_left','start')" onpointerup="ptzMove('down_left','stop')" onpointerleave="ptzMove('down_left','stop')" onpointercancel="ptzMove('down_left','stop')">↙</button>
            <button class="dpad-btn" style="left:6px;top:59px" title="Kiri" onpointerdown="ptzMove('left','start')" onpointerup="ptzMove('left','stop')" onpointerleave="ptzMove('left','stop')" onpointercancel="ptzMove('left','stop')">◀</button>
            <button class="dpad-btn" style="left:19px;top:21px" title="Kiri Atas" onpointerdown="ptzMove('up_left','start')" onpointerup="ptzMove('up_left','stop')" onpointerleave="ptzMove('up_left','stop')" onpointercancel="ptzMove('up_left','stop')">↖</button>
            <button class="dpad-home" id="ptzHomeBtn" onclick="ptzMove('home','start')">HOME</button>
          </div>

          <!-- Tengah: Pan/Tilt Angles, Zoom, Speed -->
          <div class="ptz-mid">
            <div class="angle-grid">
              <div class="angle-box"><div class="lbl">Pan (0°-360°)</div><div class="val" id="ptzPan">180°</div></div>
              <div class="angle-box"><div class="lbl">Tilt (-15°..+90°)</div><div class="val" id="ptzTilt">+10°</div></div>
            </div>
            <div class="grid-2">
              <button class="btn-sm" style="justify-content:center" onpointerdown="ptzZoom('out','start')" onpointerup="ptzZoom('out','stop')" onpointerleave="ptzZoom('out','stop')">- Zoom Out</button>
              <button class="btn-sm" style="justify-content:center" onpointerdown="ptzZoom('in','start')" onpointerup="ptzZoom('in','stop')" onpointerleave="ptzZoom('in','stop')">+ Zoom In</button>
            </div>
            <div>
              <span class="field-lbl">Kecepatan PTZ</span>
              <select id="ptzSpeed" style="width:100%">
                <option value="slow">Lambat</option>
                <option value="medium" selected>Sedang</option>
                <option value="fast">Cepat</option>
              </select>
            </div>
          </div>

          <!-- Kanan: Auto-Patrol, Pause/Sleep, Presets 1-3 -->
          <div class="ptz-right">
            <div class="form-row" style="padding:4px 0">
              <span style="font-size:12px;font-weight:500">Auto-Patrol 360°</span>
              <label class="switch">
                <input type="checkbox" id="ptzPatrol" onchange="ptzTogglePatrol()">
                <span class="slider-sw"></span>
              </label>
            </div>

            <button class="sleep-btn" id="ptzSleepBtn" onclick="ptzToggleSleep()">
              <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                <rect x="6" y="4" width="4" height="16" rx="1"/><path d="M19 12.5A6.5 6.5 0 0 1 13.5 19c2.5-1 3.5-3.5 3.5-6.5s-1-5.5-3.5-6.5A6.5 6.5 0 0 1 19 12.5z"/>
              </svg>
              <span id="ptzSleepTxt">Pause / Sleep</span>
            </button>

            <div>
              <span class="field-lbl">Preset (Klik: Pindah • Klik Kanan/Tahan: Simpan)</span>
              <div class="preset-row">
                <button class="preset-btn" id="presetBtn1" onclick="ptzPreset(1,'goto')" oncontextmenu="event.preventDefault();ptzPreset(1,'save')">Preset 1</button>
                <button class="preset-btn" id="presetBtn2" onclick="ptzPreset(2,'goto')" oncontextmenu="event.preventDefault();ptzPreset(2,'save')">Preset 2</button>
                <button class="preset-btn" id="presetBtn3" onclick="ptzPreset(3,'goto')" oncontextmenu="event.preventDefault();ptzPreset(3,'save')">Preset 3</button>
              </div>
            </div>
            <div class="card-sub" id="ptzInfoMsg" style="min-height:15px">Gunakan tombol panah keyboard saat fokus</div>
          </div>
        </div>
      </div>
    </div>

    <!-- KOLOM TENGAH: SERVICES, WATCHDOG LOGS, MOTION EVENTS -->
    <div class="col">
      <div class="card">
        <div class="card-head">
          <h3 class="card-title">Status Layanan (System Services)</h3>
          <span class="card-sub" id="svcUpdated">-</span>
        </div>
        <div class="svc-list" id="svcList">
          <div class="card-sub">Memuat status layanan...</div>
        </div>
      </div>

      <div class="card">
        <div class="card-head">
          <h3 class="card-title">Watchdog Logs</h3>
          <span class="card-sub">logs/watchdog.log</span>
        </div>
        <div id="wdLogs" class="terminal">-</div>
      </div>

      <div class="card">
        <div class="card-head">
          <h3 class="card-title">Motion Events (AI Timeline)</h3>
          <span class="card-sub">Real-time Detection</span>
        </div>
        <div id="motionTimeline" class="timeline">
          <div class="card-sub">Belum ada event deteksi.</div>
        </div>
      </div>
    </div>

    <!-- KOLOM KANAN: PRIVASI & COOLDOWN, PAULA BRIDGE, APPROVAL QUEUE -->
    <div class="col">
      <div class="card" id="cardPrivacy">
        <div class="card-head">
          <h3 class="card-title">Jadwal Privasi &amp; Cooldown</h3>
          <span id="privStatusPill" class="tag warn">Nonaktif</span>
        </div>

        <div class="form-row">
          <div>
            <div style="font-weight:500">Mode Privasi (Malam)</div>
            <div class="card-sub">Nonaktifkan kamera sesuai jam jadwal</div>
          </div>
          <label class="switch">
            <input type="checkbox" id="privEnabled" onchange="togglePrivacyEnabled()">
            <span class="slider-sw"></span>
          </label>
        </div>

        <div style="margin-top:10px">
          <span class="field-lbl">Jadwal Nonaktif Kamera Spesifik (Per-User)</span>
          <div class="grid-2" style="margin-bottom:8px">
            <select id="privUser" onchange="onPrivUserChange()">
              <option value="">Global (Semua User)</option>
              <option value="Ebo">User: Ebo</option>
              <option value="Owner">User: Owner</option>
              <option value="Paula">User: Paula</option>
            </select>
            <select id="privCam">
              <option value="xiaomi_cam1">xiaomi_cam1 (Carport)</option>
              <option value="xiaomi_cam2">xiaomi_cam2 (Ruang Tamu)</option>
            </select>
          </div>
          <div class="grid-2" style="margin-bottom:8px">
            <div><span class="field-lbl">Jam Mulai</span><input type="time" id="privStart" style="width:100%"></div>
            <div><span class="field-lbl">Jam Selesai</span><input type="time" id="privEnd" style="width:100%"></div>
          </div>
          <button class="btn-green" style="width:100%" onclick="saveSchedule()">Simpan Jadwal</button>
        </div>

        <div style="margin-top:12px;padding-top:10px;border-top:1px solid var(--border)">
          <span class="field-lbl">Cooldown alert (seconds) — <span id="cdCurrent">0s</span></span>
          <div style="display:flex;gap:8px">
            <input type="number" id="cooldownSec" min="60" max="86400" placeholder="43200" style="flex:1">
            <button class="btn-green" onclick="saveCooldown()">Simpan</button>
          </div>
        </div>

        <div style="margin-top:12px;padding-top:10px;border-top:1px solid var(--border)">
          <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:4px">
            <span class="field-lbl" style="margin:0">Sensitivitas AI (%)</span>
            <strong id="sensVal" style="color:var(--cyan-hi);font-size:12px">70%</strong>
          </div>
          <div style="display:flex;align-items:center;gap:8px">
            <input type="range" id="sensSlider" min="10" max="100" value="70" oninput="document.getElementById('sensVal').textContent=this.value+'%'" onchange="saveSensitivity()">
          </div>
        </div>
      </div>

      <div class="card">
        <div class="card-head">
          <h3 class="card-title"><span class="dot indigo"></span>Paula &amp; Owner Bridge</h3>
          <span id="bridgeBadge" class="tag indigo">Online</span>
        </div>
        <div style="display:flex;justify-content:space-between;align-items:center">
          <span class="card-sub">outbox/latest_result.md: <strong id="outboxTime">-</strong></span>
          <button class="btn-sm" onclick="refreshBridge()">Refresh</button>
        </div>
        <pre id="bridgeOutbox" class="outbox-pre">-</pre>

        <span class="field-lbl">Perintah ke Buffy (Inbox)</span>
        <textarea id="bridgeInput" rows="2" placeholder="Tulis instruksi atau JSON revisi untuk Buffy..."></textarea>
        <div style="display:flex;justify-content:space-between;align-items:center;margin-top:6px">
          <span id="bridgeSendStatus" class="card-sub"></span>
          <button class="btn-indigo" onclick="sendBridge()">Kirim ke Inbox</button>
        </div>

        <div style="margin-top:10px;padding-top:8px;border-top:1px solid var(--border)">
          <span class="field-lbl">Antrean Revisi / Tasks</span>
          <div id="bridgeQueueList" class="queue-list">
            <div class="card-sub">Kosong</div>
          </div>
        </div>
      </div>

      <div class="card" id="cardApproval">
        <div class="card-head">
          <h3 class="card-title">Persetujuan (Approval Queue)</h3>
          <span id="pendCount" class="tag warn">0</span>
        </div>
        <table>
          <thead><tr><th>Task ID</th><th>Status</th><th>Aksi</th></tr></thead>
          <tbody id="pendTbl"><tr><td colspan="3" class="card-sub">Kosong</td></tr></tbody>
        </table>
      </div>
    </div>

  </div>
</div>

<!-- SETTINGS MODAL -->
<div id="settingsModal" class="modal-bg" onclick="if(event.target===this)closeSettings()">
  <div class="modal-box">
    <div class="card-head">
      <h3 class="card-title">Pengaturan Control Panel</h3>
      <button class="btn-sm" onclick="closeSettings()">Tutup</button>
    </div>
    <div class="card-sub" style="margin-bottom:10px">Konfigurasi koneksi lokal dan preferensi tampilan dashboard.</div>
    <div class="form-row">
      <span>Interval Refresh Stream</span>
      <select id="cfgInterval" onchange="setCamInterval(this.value)">
        <option value="1000" selected>1.0 detik (1 FPS)</option>
        <option value="2000">2.0 detik (Hemat CPU)</option>
        <option value="500">0.5 detik (2 FPS)</option>
      </select>
    </div>
    <div class="form-row">
      <span>Endpoint Backend</span>
      <span class="card-sub">http://100.108.104.80:8790</span>
    </div>
    <div class="form-row">
      <span>Engine Video</span>
      <span class="card-sub">go2rtc Proxy (127.0.0.1:1984)</span>
    </div>
  </div>
</div>

<script>
const CAMS = ["xiaomi_cam1", "xiaomi_cam2"];
const camFail = {xiaomi_cam1: 0, xiaomi_cam2: 0};
const camPaused = {xiaomi_cam1: false, xiaomi_cam2: false};
const camAI = {xiaomi_cam1: true, xiaomi_cam2: true};
let camTimerMs = 1000;
let camTimerId = null;
let scheduleLoaded = false;
let lastScheduleObj = {};

async function j(url, opts){
  const res = await fetch(url, opts);
  if(res.status === 401){ location.reload(); throw new Error("unauthorized"); }
  return res.json();
}

function fmtClock(){
  const d = new Date();
  return d.toTimeString().slice(0,8);
}

function updateBanner(){
  const show = CAMS.some(c => camFail[c] >= 3 && !camPaused[c]);
  document.getElementById("banner").style.display = show ? "block" : "none";
}

function setCamStatus(cam, text, cls){
  const el = document.getElementById("st-" + cam);
  const dot = document.getElementById("liveDot-" + cam);
  if(el) el.textContent = text;
  if(dot) dot.className = "dot " + (cls === "ok" ? "ok" : (cls === "warn" ? "warn" : "bad"));
}

function refreshCam(cam){
  if(camPaused[cam]) return;
  const img = document.getElementById("img-" + cam);
  const ts = document.getElementById("ts-" + cam);
  if(ts) ts.textContent = fmtClock();
  const url = "/snapshot?cam=" + cam + "&t=" + Date.now();
  img.onload = function(){
    camFail[cam] = 0;
    setCamStatus(cam, "Live", "ok");
    document.getElementById("sig-" + cam).textContent = "Signal: OK";
    updateBanner();
  };
  img.onerror = function(){
    camFail[cam]++;
    setCamStatus(cam, "Reconnecting...", "warn");
    document.getElementById("sig-" + cam).textContent = "Signal: Weak";
    updateBanner();
  };
  img.src = url;
}

function startCamLoop(){
  if(camTimerId) clearInterval(camTimerId);
  CAMS.forEach(c => refreshCam(c));
  camTimerId = setInterval(() => CAMS.forEach(c => refreshCam(c)), camTimerMs);
}

function setCamInterval(ms){
  camTimerMs = Number(ms) || 1000;
  const fps = (1000 / camTimerMs).toFixed(1).replace(".0","");
  CAMS.forEach(c => {
    const el = document.getElementById("liveTxt-" + c);
    if(el) el.textContent = "LIVE • 1080p • " + fps + " FPS";
  });
  startCamLoop();
}

function togglePlay(cam){
  camPaused[cam] = !camPaused[cam];
  const btn = document.getElementById("playBtn-" + cam);
  btn.textContent = camPaused[cam] ? "Play" : "Pause";
  if(camPaused[cam]){
    setCamStatus(cam, "Paused", "warn");
  }else{
    refreshCam(cam);
  }
}

function takeSnapshot(cam){
  const a = document.createElement("a");
  a.href = "/snapshot?cam=" + cam + "&t=" + Date.now();
  a.download = cam + "_" + new Date().toISOString().replace(/[:.]/g,"-").slice(0,19) + ".jpg";
  document.body.appendChild(a);
  a.click();
  a.remove();
}

function goFullscreen(id){
  const el = document.getElementById(id);
  if(!el) return;
  if(document.fullscreenElement){ document.exitFullscreen(); }
  else if(el.requestFullscreen){ el.requestFullscreen(); }
}

function toggleAI(cam){
  camAI[cam] = !camAI[cam];
  const box = document.getElementById("aiBox-" + cam);
  const btn = document.getElementById("aiBtn-" + cam);
  if(box) box.style.display = camAI[cam] ? "flex" : "none";
  if(btn){
    btn.textContent = camAI[cam] ? "AI: ON" : "AI: OFF";
    btn.className = camAI[cam] ? "btn-sm btn-cyan" : "btn-sm";
  }
}

function openSettings(){ document.getElementById("settingsModal").style.display = "flex"; }
function closeSettings(){ document.getElementById("settingsModal").style.display = "none"; }
function scrollToCard(id){ const el = document.getElementById(id); if(el) el.scrollIntoView({behavior:"smooth"}); }

function esc(s){
  return String(s||"").replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;");
}

async function refresh(){
  try{
    const s = await j("/api/status");
    const cp = document.getElementById("connPill");
    cp.className = "conn-pill";
    document.getElementById("connText").textContent = "Connected";

    // Top bar metrics
    const sys = s.system || {};
    document.getElementById("valTailscale").textContent = sys.tailscale_online ? "Online" : "Offline";
    document.getElementById("dotTailscale").className = "dot " + (sys.tailscale_online ? "ok" : "bad");
    document.getElementById("valBridge").textContent = sys.bridge_status || "Online";
    document.getElementById("dotBridge").className = "dot " + (sys.bridge_online ? "indigo" : "warn");
    document.getElementById("valCpu").textContent = (sys.cpu_percent ?? 0) + "%";
    document.getElementById("valRam").textContent = (sys.ram_used_gb ?? 0) + "/" + (sys.ram_total_gb ?? 8) + "GB (" + (sys.ram_percent ?? 0) + "%)";
    document.getElementById("valFps").textContent = (sys.ai_fps ?? 0.5) + " FPS";
    document.getElementById("valUptime").textContent = sys.uptime || "-";

    // Privacy badges on cameras
    const privList = s.private || [];
    CAMS.forEach(c => {
      const badge = document.getElementById("camPriv-" + c);
      if(!badge) return;
      const isPriv = privList.includes(c);
      badge.textContent = isPriv ? "Privacy Active" : "Public";
      badge.className = "tag " + (isPriv ? "warn" : "ok");
    });

    // Services
    const checks = s.service_checks || [];
    document.getElementById("svcUpdated").textContent = fmtClock();
    document.getElementById("svcList").innerHTML = checks.length ? checks.map(c =>
      `<div class="svc-row">
        <div><div class="svc-name">${esc(c.name)}</div><div class="svc-meta">${esc(c.detail)}</div></div>
        <span class="tag ${esc(c.status)}">${esc(c.label)}</span>
      </div>`
    ).join("") : '<div class="card-sub">-</div>';

    // Watchdog Logs with auto-scroll
    const wdEl = document.getElementById("wdLogs");
    const wasBottom = wdEl.scrollHeight - wdEl.scrollTop - wdEl.clientHeight < 24;
    wdEl.textContent = (s.watchdog || []).join("\n") || "-";
    if(wasBottom) wdEl.scrollTop = wdEl.scrollHeight;

    // Motion Events Timeline
    const events = s.motion_events || [];
    document.getElementById("motionTimeline").innerHTML = events.length ? events.map(ev => {
      const thumb = ev.thumbnail
        ? `<img class="event-thumb" src="${esc(ev.thumbnail)}&t=${Math.floor(Date.now()/10000)}" alt="cam">`
        : `<div class="event-thumb">SYS</div>`;
      return `<div class="event-item">
        ${thumb}
        <div class="event-body">
          <div class="event-title">${esc(ev.title)}</div>
          <div class="event-meta">${esc(ev.ts)} • ${esc(ev.detail)}</div>
        </div>
      </div>`;
    }).join("") : '<div class="card-sub">Belum ada event deteksi.</div>';

    // Schedule & Cooldown & Sensitivity
    const sch = s.schedule || {};
    lastScheduleObj = sch;
    const selUser = document.getElementById("privUser").value;
    const activeSch = selUser && sch.user_schedules && sch.user_schedules[selUser] ? sch.user_schedules[selUser] : sch;
    const enabled = !!activeSch.enabled;
    const privPill = document.getElementById("privStatusPill");
    privPill.textContent = enabled ? "Aktif" : "Nonaktif";
    privPill.className = "tag " + (enabled ? "ok" : "warn");
    document.getElementById("privEnabled").checked = enabled;
    if(!scheduleLoaded){
      if(activeSch.camera) document.getElementById("privCam").value = activeSch.camera;
      if(activeSch.disable_start) document.getElementById("privStart").value = activeSch.disable_start;
      if(activeSch.disable_end) document.getElementById("privEnd").value = activeSch.disable_end;
      if(s.cooldown_seconds !== undefined) document.getElementById("cooldownSec").value = s.cooldown_seconds;
      if(s.ai_sensitivity !== undefined){
        document.getElementById("sensSlider").value = s.ai_sensitivity;
        document.getElementById("sensVal").textContent = s.ai_sensitivity + "%";
      }
      scheduleLoaded = true;
    }
    document.getElementById("cdCurrent").textContent = (s.cooldown_seconds || 0) + "s";

    // Approval Queue (/api/pending)
    const p = await j("/api/pending");
    document.getElementById("pendCount").textContent = p.length;
    const nb = document.getElementById("notifBadge");
    if(p.length > 0){ nb.textContent = p.length; nb.style.display = "flex"; }
    else{ nb.style.display = "none"; }

    document.getElementById("pendTbl").innerHTML = p.length ? p.map(x =>
      `<tr>
        <td><strong>${esc(x.id)}</strong></td>
        <td><span class="tag warn">pending</span></td>
        <td>
          <button class="btn-sm btn-green" onclick="decide('${esc(x.id)}','approve')">Setujui</button>
          <button class="btn-sm btn-red" onclick="decide('${esc(x.id)}','reject')">Tolak</button>
        </td>
      </tr>`
    ).join("") : '<tr><td colspan="3" class="card-sub">Tidak ada antrean persetujuan</td></tr>';

    await refreshBridge();
  }catch(e){
    const cp = document.getElementById("connPill");
    cp.className = "conn-pill offline";
    document.getElementById("connText").textContent = "Reconnecting";
  }
}

function onPrivUserChange(){
  const selUser = document.getElementById("privUser").value;
  const activeSch = selUser && lastScheduleObj.user_schedules && lastScheduleObj.user_schedules[selUser]
    ? lastScheduleObj.user_schedules[selUser] : lastScheduleObj;
  document.getElementById("privEnabled").checked = !!activeSch.enabled;
  if(activeSch.camera) document.getElementById("privCam").value = activeSch.camera;
  if(activeSch.disable_start) document.getElementById("privStart").value = activeSch.disable_start;
  if(activeSch.disable_end) document.getElementById("privEnd").value = activeSch.disable_end;
}

async function togglePrivacyEnabled(){
  const enabled = document.getElementById("privEnabled").checked;
  const user = document.getElementById("privUser").value;
  await j("/api/schedule", {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({enabled, user})});
  refresh();
}

async function saveSchedule(){
  const payload = {
    user: document.getElementById("privUser").value,
    enabled: document.getElementById("privEnabled").checked,
    camera: document.getElementById("privCam").value,
    start: document.getElementById("privStart").value,
    end: document.getElementById("privEnd").value
  };
  await j("/api/schedule", {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(payload)});
  refresh();
}

async function saveCooldown(){
  const seconds = Number(document.getElementById("cooldownSec").value);
  await j("/api/alert_cooldown", {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({seconds})});
  refresh();
}

async function saveSensitivity(){
  const sensitivity = Number(document.getElementById("sensSlider").value);
  await j("/api/motion_settings", {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({ai_sensitivity: sensitivity})});
}

async function decide(id, action){
  await j("/api/approve", {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({id, action})});
  refresh();
}

async function refreshBridge(){
  const o = await j("/api/bridge/outbox");
  document.getElementById("bridgeOutbox").textContent = o.content || "-";
  document.getElementById("outboxTime").textContent = o.updated_at || "-";
  const q = await j("/api/bridge/queue");
  const qEl = document.getElementById("bridgeQueueList");
  if(!q.length){
    qEl.innerHTML = '<div class="card-sub">Antrean revisi kosong</div>';
    return;
  }
  qEl.innerHTML = q.slice(-8).reverse().map(x => {
    const st = x.queue_status || x.status || "queued";
    const cls = st.includes("approved") ? "ok" : (st.includes("held") ? "warn" : "indigo");
    const btn = st === "held_for_approval"
      ? `<button class="btn-sm btn-green" onclick="approveBridge('${esc(x.task_id)}')">Setujui</button>`
      : `<span class="tag ${cls}">${esc(st)}</span>`;
    return `<div class="queue-item"><span><strong>${esc(x.task_id)}</strong></span>${btn}</div>`;
  }).join("");
}

async function sendBridge(){
  const inputEl = document.getElementById("bridgeInput");
  const text = inputEl.value.trim();
  if(!text) return;
  const r = await j("/api/bridge/send", {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({input:text})});
  document.getElementById("bridgeSendStatus").textContent = r.ok ? "Terkirim ke inbox (" + r.mode + ")" : ("Gagal: " + (r.reason || ""));
  if(r.ok) inputEl.value = "";
  refreshBridge();
}

async function approveBridge(id){
  const r=await j("/api/bridge/approve",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({task_id:id})});
  document.getElementById("bridgeSendStatus").textContent=r.ok?("Task "+id+" disetujui"):("Gagal: "+(r.reason||""));
  refreshBridge();
}

// PTZ 360 CONTROL
let ptzMovingKey = null;
let ptzSleepingState = false;

function renderPtz(res){
  if(!res) return;
  const st = res.state || {};
  ptzSleepingState = !!st.sleeping;
  document.getElementById("ptzPan").textContent = Math.round(st.pan ?? 180) + "°";
  const t = Math.round(st.tilt ?? 10);
  document.getElementById("ptzTilt").textContent = (t >= 0 ? "+" : "") + t + "°";
  document.getElementById("ptzPatrol").checked = !!st.auto_patrol;
  document.getElementById("ptzHomeBtn").disabled = ptzSleepingState;
  const sb = document.getElementById("ptzSleepBtn");
  sb.className = "sleep-btn" + (ptzSleepingState ? " active" : "");
  document.getElementById("ptzSleepTxt").textContent = ptzSleepingState ? "Sleep Aktif (Resume)" : "Pause / Sleep";
  const isUnsupported = (res.supported === false) || !!res.unsupported || (typeof res.hardware_info === "string" && res.hardware_info.includes("unsupported")) || (typeof res.reason === "string" && res.reason.includes("unsupported"));
  const tag = document.getElementById("ptzStateTag");
  if(res.unconfigured){ tag.textContent = "Unconfigured"; tag.className = "tag warn"; }
  else if(isUnsupported){ tag.textContent = "Info"; tag.className = "tag indigo"; }
  else if(ptzSleepingState){ tag.textContent = "Sleep Mode"; tag.className = "tag warn"; }
  else if(st.auto_patrol){ tag.textContent = "Patrol 360°"; tag.className = "tag indigo"; }
  else{ tag.textContent = "Ready"; tag.className = "tag ok"; }
  const info = document.getElementById("ptzInfoMsg");
  info.style.color = "";
  if(isUnsupported){
    info.textContent = "Info: " + (res.info_message || res.message || "Fitur ini tidak didukung pada kamera ini.");
    info.style.color = "var(--cyan)";
  } else if(res.unconfigured){
    info.textContent = (res.protocol === "miio")
      ? "Mode simulasi (IP/MI360_PTZ_TOKEN belum lengkap di go2rtc/.env)"
      : "Mode simulasi (kredensial ONVIF belum diisi di .env)";
  } else if(res.ok === false && res.reason === "sleep_mode_active"){
    info.textContent = "Info: Kamera sedang Sleep Mode. Klik Resume untuk mengaktifkan.";
  } else {
    info.textContent = "Last: " + (st.last_action || "idle");
  }
  const presets = res.presets || {};
  [1,2,3].forEach(i => {
    const b = document.getElementById("presetBtn" + i);
    if(b && presets[String(i)]) b.title = presets[String(i)].label || ("Preset " + i);
  });
}

async function loadPtzStatus(){
  const cam = document.getElementById("ptzCamSel").value;
  const res = await j("/api/ptz/status?cam=" + encodeURIComponent(cam));
  renderPtz(res);
}

async function ptzMove(direction, action){
  const cam_id = document.getElementById("ptzCamSel").value;
  const speed = document.getElementById("ptzSpeed").value;
  const res = await j("/api/ptz/move", {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({cam_id, direction, speed, action})});
  renderPtz(res);
}

async function ptzZoom(direction, action){
  const cam_id = document.getElementById("ptzCamSel").value;
  const res = await j("/api/ptz/zoom", {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({cam_id, direction, action})});
  renderPtz(res);
}

async function ptzPreset(preset_id, mode){
  const cam_id = document.getElementById("ptzCamSel").value;
  const res = await j("/api/ptz/preset", {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({cam_id, preset_id, mode})});
  renderPtz(res);
  if(mode === "save") document.getElementById("ptzInfoMsg").textContent = "Preset " + preset_id + " tersimpan!";
}

async function ptzTogglePatrol(){
  const cam_id = document.getElementById("ptzCamSel").value;
  const enabled = document.getElementById("ptzPatrol").checked;
  const res = await j("/api/ptz/patrol", {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({cam_id, enabled})});
  renderPtz(res);
}

async function ptzToggleSleep(){
  const cam_id = document.getElementById("ptzCamSel").value;
  const res = await j("/api/ptz/sleep", {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({cam_id, sleeping: !ptzSleepingState})});
  renderPtz(res);
}

const PTZ_KEY_MAP = {ArrowUp:"up", ArrowDown:"down", ArrowLeft:"left", ArrowRight:"right"};
document.getElementById("ptzCard").addEventListener("keydown", e => {
  const dir = PTZ_KEY_MAP[e.key];
  if(!dir) return;
  e.preventDefault();
  if(ptzMovingKey === dir) return;
  ptzMovingKey = dir;
  ptzMove(dir, "start");
});
document.getElementById("ptzCard").addEventListener("keyup", e => {
  const dir = PTZ_KEY_MAP[e.key];
  if(!dir) return;
  e.preventDefault();
  ptzMovingKey = null;
  ptzMove(dir, "stop");
});

startCamLoop();
refresh();
loadPtzStatus();
setInterval(refresh, 3000);
</script>
</body>
</html>"""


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
            mcfg = _motion_cfg()
            cooldown_sec = int(mcfg.get("cooldown_seconds", 0) or 0)
            wd_svc = _services()
            streams, stream_meta = _streams_info()
            self._json({
                "streams": streams,
                "stream_meta": stream_meta,
                "schedule": cctv_control.load_schedule(),
                "services": wd_svc,
                "service_checks": _service_checks(wd_svc, mcfg),
                "system": _system_metrics(mcfg),
                "private": [c for c in CAMERAS if cctv_control.is_private_now(c)],
                "watchdog": _tail(WATCHDOG_LOG, 20),
                "motion": _tail(MOTION_LOG, 8),
                "motion_events": _parse_motion_events(12),
                "cooldown_seconds": cooldown_sec,
                "cooldown_minutes": cooldown_sec // 60,
                "ai_sensitivity": _sensitivity_from_cfg(mcfg),
            })
            return
        if path == "/api/pending":
            self._json(BRIDGE.list_pending())
            return
        if path == "/api/bridge/outbox":
            try:
                content = BRIDGE_OUTBOX.read_text(encoding="utf-8") if BRIDGE_OUTBOX.exists() else ""
                updated_at = ""
                if BRIDGE_OUTBOX.exists():
                    dt = datetime.datetime.fromtimestamp(BRIDGE_OUTBOX.stat().st_mtime)
                    updated_at = dt.strftime("%Y-%m-%d %H:%M:%S")
            except OSError as exc:
                self._json({"ok": False, "reason": type(exc).__name__}, 500)
                return
            self._json({"ok": True, "path": str(BRIDGE_OUTBOX), "updated_at": updated_at, "content": content})
            return
        if path == "/api/bridge/queue":
            items = []
            try:
                if BRIDGE_QUEUE.exists():
                    for line in BRIDGE_QUEUE.read_text(encoding="utf-8").splitlines():
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            items.append(json.loads(line))
                        except json.JSONDecodeError:
                            continue
            except OSError as exc:
                self._json({"ok": False, "reason": type(exc).__name__}, 500)
                return
            self._json(items)
            return
        if path == "/api/ptz/status":
            cam = (parse_qs(parsed.query).get("cam") or [CAMERAS[0]])[0]
            self._json(ptz_control.get_status(cam))
            return
        if path == "/api/whatsapp/status":
            self._json({"ok": True, "channels": whatsapp_alerts.channel_status_summary()})
            return
        if path == "/api/whatsapp/pending":
            self._json({"ok": True, "items": whatsapp_alerts.pending_summary()})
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
        if path == "/api/revise":
            if self.client_address[0] not in ("127.0.0.1", "::1"):
                self._json({"ok": False, "reason": "local_only"}, 403)
                return
            body = self._read_json()
            task_id = str(body.get("task_id") or "").strip()
            if not task_id:
                self._json({"ok": False, "reason": "task_id_required"}, 400)
                return
            held = bool(body.get("requires_user_approval", True)) and not bool(body.get("approved_by_user", False))
            status = "held_for_approval" if held else "queued_for_buffy"
            record = dict(body)
            record["received_at"] = datetime.datetime.now().isoformat(timespec="seconds")
            record["queue_status"] = status
            try:
                BRIDGE_QUEUE.parent.mkdir(parents=True, exist_ok=True)
                with BRIDGE_QUEUE.open("a", encoding="utf-8") as q:
                    q.write(json.dumps(record, ensure_ascii=False) + "\n")
            except OSError as exc:
                self._json({"ok": False, "reason": "queue_write_failed", "error": type(exc).__name__}, 500)
                return
            self._json({"ok": True, "task_id": task_id, "status": status,
                        "executed": False, "external_action": False})
            return
        if not self._authed():
            self._json({"error": "unauthorized"}, 401)
            return
        if path == "/api/bridge/send":
            body = self._read_json()
            raw_input = str(body.get("input") or body.get("text") or "").strip()
            if not raw_input:
                self._json({"ok": False, "reason": "input_required"}, 400)
                return
            mode = "wrapped"
            payload = None
            try:
                parsed = json.loads(raw_input)
                if isinstance(parsed, (dict, list)):
                    payload = parsed
                    mode = "json"
            except json.JSONDecodeError:
                payload = None
            if payload is None:
                timestamp = datetime.datetime.now().strftime("%Y%m%d%H%M%S")
                payload = {
                    "task_id": f"manual-{timestamp}",
                    "status": "needs_revision",
                    "user_direction": raw_input,
                    "paula_audit": "Dikirim via Dashboard 8790",
                    "revision_instructions": [raw_input],
                    "requires_user_approval": True,
                }
            try:
                BRIDGE_INBOX.parent.mkdir(parents=True, exist_ok=True)
                BRIDGE_INBOX.resolve().relative_to(BRIDGE_DIR)
                BRIDGE_INBOX.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            except (OSError, ValueError) as exc:
                self._json({"ok": False, "reason": type(exc).__name__}, 500)
                return
            self._json({"ok": True, "mode": mode, "path": str(BRIDGE_INBOX)})
            return
        if path == "/api/bridge/approve":
            body = self._read_json()
            task_id = str(body.get("task_id") or "").strip()
            if not task_id:
                self._json({"ok": False, "reason": "task_id_required"}, 400)
                return
            record = None
            try:
                if BRIDGE_QUEUE.exists():
                    for line in BRIDGE_QUEUE.read_text(encoding="utf-8").splitlines():
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            item = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        if str(item.get("task_id") or "") == task_id:
                            record = item
            except OSError:
                record = None
            if record is None:
                record = {"task_id": task_id, "status": "needs_revision", "user_direction": "Disetujui Owner via dashboard"}
            record["task_id"] = task_id
            record["status"] = "needs_revision"
            record["requires_user_approval"] = True
            record["approved_by_user"] = True
            record["revision_instructions"] = record.get("revision_instructions") or ["Disetujui Owner via dashboard"]
            record.setdefault("user_direction", "Disetujui Owner via dashboard")
            record.setdefault("paula_audit", "Disetujui manual")
            try:
                BRIDGE_INBOX.parent.mkdir(parents=True, exist_ok=True)
                BRIDGE_INBOX.resolve().relative_to(BRIDGE_DIR)
                BRIDGE_INBOX.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                approved_record = dict(record)
                approved_record["received_at"] = datetime.datetime.now().isoformat(timespec="seconds")
                approved_record["queue_status"] = "approved_by_owner"
                BRIDGE_QUEUE.parent.mkdir(parents=True, exist_ok=True)
                with BRIDGE_QUEUE.open("a", encoding="utf-8") as q:
                    q.write(json.dumps(approved_record, ensure_ascii=False) + "\n")
            except (OSError, ValueError) as exc:
                self._json({"ok": False, "reason": type(exc).__name__}, 500)
                return
            self._json({"ok": True, "task_id": task_id, "status": "approved"})
            return
        if path == "/api/schedule":
            body = self._read_json()
            cfg = cctv_control.load_schedule()
            user = str(body.get("user") or "").strip()
            target = cfg
            if user and user.lower() not in ("all", "global"):
                user_schedules = cfg.get("user_schedules")
                if not isinstance(user_schedules, dict):
                    user_schedules = {}
                    cfg["user_schedules"] = user_schedules
                target = user_schedules.get(user)
                if not isinstance(target, dict):
                    target = {
                        "enabled": bool(cfg.get("enabled", False)),
                        "camera": cfg.get("camera", CAMERAS[0]),
                        "disable_start": cfg.get("disable_start", "22:00"),
                        "disable_end": cfg.get("disable_end", "06:00"),
                    }
                    user_schedules[user] = target
            if "enabled" in body:
                target["enabled"] = bool(body["enabled"])
            if body.get("camera") in CAMERAS:
                target["camera"] = body["camera"]
            for key in ("start", "end"):
                val = str(body.get(key) or "").strip()
                if re.fullmatch(r"\d{1,2}:\d{2}", val):
                    sh, sm = val.split(":")
                    target["disable_start" if key == "start" else "disable_end"] = \
                        f"{int(sh):02d}:{int(sm):02d}"
            cctv_control.save_schedule(cfg)
            applied = cctv_control.apply_now()
            self._json({"ok": True, "user": user or "global",
                        "schedule": cctv_control.load_schedule(),
                        "applied": applied.get("applied", {})})
            return
        if path == "/api/alert_cooldown":
            body = self._read_json()
            if "seconds" in body:
                try:
                    seconds = int(body.get("seconds", 0))
                except (TypeError, ValueError):
                    seconds = 0
                if not 60 <= seconds <= 86400:
                    self._json({"ok": False, "reason": "seconds_60_86400"}, 400)
                    return
            else:
                try:
                    minutes = int(body.get("minutes", 0))
                except (TypeError, ValueError):
                    minutes = 0
                if not 1 <= minutes <= 1440:
                    self._json({"ok": False, "reason": "minutes_1_1440"}, 400)
                    return
                seconds = minutes * 60
            cfg = _motion_cfg()
            cfg["cooldown_seconds"] = seconds
            _save_motion_cfg(cfg)
            self._json({"ok": True, "cooldown_seconds": seconds, "cooldown_minutes": seconds // 60})
            return
        if path == "/api/motion_settings":
            body = self._read_json()
            try:
                sens = int(body.get("ai_sensitivity", 70))
            except (TypeError, ValueError):
                sens = 70
            sens = max(10, min(100, sens))
            cfg = _motion_cfg()
            cfg["ai_sensitivity"] = sens
            cfg["diff_mean_threshold"] = round(max(2.0, min(22.0, (103.0 - sens) / 4.15)), 1)
            _save_motion_cfg(cfg)
            self._json({"ok": True, "ai_sensitivity": sens, "diff_mean_threshold": cfg["diff_mean_threshold"]})
            return
        if path == "/api/ptz/move":
            body = self._read_json()
            res = ptz_control.move_ptz(
                str(body.get("cam_id") or CAMERAS[0]),
                str(body.get("direction") or ""),
                body.get("speed", "medium"),
                str(body.get("action") or "start"),
            )
            self._json(res)
            return
        if path == "/api/ptz/zoom":
            body = self._read_json()
            res = ptz_control.zoom_ptz(
                str(body.get("cam_id") or CAMERAS[0]),
                str(body.get("direction") or "in"),
                str(body.get("action") or "start"),
            )
            self._json(res)
            return
        if path == "/api/ptz/preset":
            body = self._read_json()
            cam_id = str(body.get("cam_id") or CAMERAS[0])
            preset_id = body.get("preset_id", "1")
            mode = str(body.get("mode") or "goto").lower()
            if mode == "save":
                res = ptz_control.save_preset(cam_id, preset_id, str(body.get("label") or ""))
            else:
                res = ptz_control.goto_preset(cam_id, preset_id)
            self._json(res)
            return
        if path == "/api/ptz/patrol":
            body = self._read_json()
            res = ptz_control.set_auto_patrol(
                str(body.get("cam_id") or CAMERAS[0]),
                bool(body.get("enabled", False)),
            )
            self._json(res)
            return
        if path == "/api/ptz/sleep":
            body = self._read_json()
            res = ptz_control.set_sleep_mode(
                str(body.get("cam_id") or CAMERAS[0]),
                bool(body.get("sleeping", False)),
            )
            self._json(res)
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
