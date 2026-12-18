"""Diagnostik kesiapan CortexCam untuk deployment di lokasi klien.

Jalankan: python scripts/check_client_readiness.py
Tidak mengubah apa pun. Keluaran 0 jika semua cek kritis lulus, selain itu 1.
"""
import json
import os
import socket
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

RESULTS = []


def check(name, cond, detail="", critical=True):
    RESULTS.append((name, bool(cond), detail, critical))
    tag = "PASS" if cond else ("FAIL" if critical else "WARN")
    print(f"{tag} {name}" + (f"  [{detail}]" if detail and not cond else ""))


def _port_open(host, port, timeout=2.0):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _env(name, default=""):
    return (os.environ.get(name) or default).strip()


def _load_env_file(path):
    vals = {}
    try:
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            vals[k.strip()] = v.strip()
    except OSError:
        pass
    return vals


# muat .env jika ada
_env_path = ROOT / ".env"
_env_vals = _load_env_file(_env_path)
for k, v in _env_vals.items():
    os.environ.setdefault(k, v)


def _http_status(url, timeout=3.0):
    try:
        import urllib.request
        req = urllib.request.Request(url)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status
    except Exception as e:
        return f"err:{type(e).__name__}"


def _rtsp_probe(url, timeout=3.0):
    # extract host/port from rtsp://host:port/...
    host = None
    port = 554
    try:
        u = url.strip()
        if "://" in u:
            u = u.split("://", 1)[1]
        if "/" in u:
            u = u.split("/", 1)[0]
        if "@" in u:
            u = u.split("@", 1)[1]
        if ":" in u:
            host, p = u.rsplit(":", 1)
            port = int(p)
        else:
            host = u
    except Exception:
        return False, "parse_error"
    if not host:
        return False, "no_host"
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True, f"{host}:{port} open"
    except OSError as e:
        return False, f"{host}:{port} {type(e).__name__}"


def check_disk():
    import shutil
    total, used, free = shutil.disk_usage(str(ROOT))
    pct = free / total * 100.0
    check("DISK-1 free space >= 15%", pct >= 15.0, f"{pct:.1f}% free")


def check_ollama():
    if not _port_open("127.0.0.1", 11434):
        check("OLLAMA-1 port 11434 open", False, "not listening")
        return
    check("OLLAMA-1 port 11434 open", True)
    try:
        import urllib.request, json
        with urllib.request.urlopen("http://127.0.0.1:11434/api/tags", timeout=3) as r:
            d = json.loads(r.read().decode())
        names = [m.get("name") for m in d.get("models", [])]
        check("OLLAMA-2 model qwen2.5:1.5b present", "qwen2.5:1.5b" in names, str(names))
    except Exception as e:
        check("OLLAMA-2 model qwen2.5:1.5b present", False, str(e))


def check_autostart():
    # query scheduled tasks via powershell
    try:
        import subprocess
        out = subprocess.check_output(
            ["powershell", "-NoProfile", "-Command",
             "Get-ScheduledTask | Select-Object -ExpandProperty TaskName"],
            text=True, timeout=15, stderr=subprocess.DEVNULL)
        names = set(out.split())
    except Exception as e:
        check("AUTOSTART-1 query tasks", False, str(e))
        return
    required = ["CortexCam-Autostart-Dashboard", "CortexCam-Autostart-IngestReceiver",
                "CortexCam-Autostart-MotionWatcher"]
    for t in required:
        check(f"AUTOSTART {t}", t in names, "missing" if t not in names else "")
    # go2rtc and watchdog (either of two)
    go2 = "go2rtc_svc" in names
    wd = ("CortexCam-Ecosystem-Watchdog" in names) or ("cortex_watchdog" in names)
    check("AUTOSTART go2rtc_svc", go2, "missing" if not go2 else "")
    check("AUTOSTART watchdog", wd, "missing" if not wd else "")


def check_firewall():
    try:
        import subprocess
        out = subprocess.check_output(
            ["powershell", "-NoProfile", "-Command",
             "Get-NetFirewallRule | Where-Object { $_.DisplayName -match 'CortexCam Tailscale' } | Select-Object -ExpandProperty DisplayName"],
            text=True, timeout=15, stderr=subprocess.DEVNULL)
        names = out.split()
        for port in ("8790", "8787", "11434"):
            ok = any(port in n for n in names)
            check(f"FIREWALL Tailscale-only {port}", ok, "missing rule" if not ok else "")
    except Exception as e:
        check("FIREWALL query", False, str(e))


def check_services():
    check("SVC-1 dashboard port 8790", _port_open("127.0.0.1", 8790))
    check("SVC-2 ingest receiver port 8787", _port_open("127.0.0.1", 8787))
    check("SVC-3 go2rtc port 1984", _port_open("127.0.0.1", 1984))


def check_cameras_ptz():
    cfg_path = ROOT / "config" / "cameras_ptz.json"
    try:
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    except Exception as e:
        check("CAM-1 load cameras_ptz.json", False, str(e))
        return
    cams = cfg.get("cameras", cfg if isinstance(cfg, list) else [])
    if isinstance(cfg, dict) and "cameras" not in cfg:
        # maybe dict of cam->config
        cams = list(cfg.keys())
    check("CAM-1 cameras_ptz.json loaded", True, f"{len(cams)} entries")
    # PTZ status for xiaomi_cam1 if present
    try:
        import core.ptz_control as pc
        st = pc.get_status("xiaomi_cam1")
        check("PTZ-1 xiaomi_cam1 status", bool(st.get("configured", False) or st.get("ok", False)),
              str(st)[:120])
    except Exception as e:
        check("PTZ-1 xiaomi_cam1 status", False, str(e))


def check_privacy():
    p = ROOT / "config" / "cctv_schedule.json"
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        check("PRIV-1 cctv_schedule.json valid", True, f"enabled={d.get('enabled')}")
    except Exception as e:
        check("PRIV-1 cctv_schedule.json valid", False, str(e))


def check_rtsp_from_template():
    tpl_path = ROOT / "config" / "client_site_template.json"
    if not tpl_path.exists():
        return
    try:
        tpl = json.loads(tpl_path.read_text(encoding="utf-8"))
    except Exception:
        return
    for cam in tpl.get("cameras", []):
        url_env = cam.get("rtsp_url_env")
        if url_env:
            url = _env(url_env)
            if url:
                ok, detail = _rtsp_probe(url)
                check(f"RTSP {cam.get('id')}", ok, detail)


def main():
    print("=== CortexCam Client Readiness Check ===")
    print(f"Root: {ROOT}")
    print()
    check_disk()
    check_ollama()
    check_services()
    check_autostart()
    check_firewall()
    check_cameras_ptz()
    check_privacy()
    check_rtsp_from_template()
    print()
    crit_fail = [r for r in RESULTS if not r[1] and r[3]]
    warn = [r for r in RESULTS if not r[1] and not r[3]]
    print(f"RINGKASAN: {sum(1 for r in RESULTS if r[1])}/{len(RESULTS)} lulus, "
          f"{len(crit_fail)} kritis gagal, {len(warn)} peringatan")
    if crit_fail:
        print("KEKURANGAN KRITIS:")
        for name, _, detail, _ in crit_fail:
            print(f"  - {name} {detail}")
    return 0 if not crit_fail else 1


if __name__ == "__main__":
    raise SystemExit(main())
