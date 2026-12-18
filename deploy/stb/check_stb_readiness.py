"""Cek kesiapan STB Edge Node CortexCam (Armbian/Debian).

Jalankan di STB:  python3 check_stb_readiness.py [--send-test]

Tidak mengubah apa pun kecuali --send-test (mengirim 1 event uji ke Mini PC).
Keluaran 0 bila semua cek kritis lulus, 1 bila ada yang gagal.
"""
from __future__ import annotations

import argparse
import json
import shutil
import socket
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlparse

APP_DIR = Path("/opt/cortexcam/app")
DEST = Path("/opt/cortexcam")
ENV_FILE = DEST / ".env"
RESULTS = []


def check(name, cond, detail="", critical=True):
    RESULTS.append((name, bool(cond), detail, critical))
    tag = "PASS" if cond else ("FAIL" if critical else "WARN")
    print(f"{tag} {name}" + (f"  [{detail}]" if detail and not cond else ""))


def env_vals(path: Path) -> dict:
    out = {}
    try:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    except OSError:
        pass
    return out


def port_open(host, port, timeout=3.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def tcp_target(url: str):
    """Ambil (host, port) dari rtsp://user:pass@host:port/path."""
    u = url.strip()
    if "://" in u:
        u = u.split("://", 1)[1]
    if "/" in u:
        u = u.split("/", 1)[0]
    if "@" in u:
        u = u.split("@", 1)[1]
    host, port = u, 554
    if ":" in u:
        host, p = u.rsplit(":", 1)
        try:
            port = int(p)
        except ValueError:
            port = 554
    return host, port


def systemctl_active(unit: str) -> str:
    try:
        r = subprocess.run(["systemctl", "is-active", unit], capture_output=True, text=True, timeout=10)
        return r.stdout.strip() or "unknown"
    except Exception as e:
        return f"err:{type(e).__name__}"


def systemctl_enabled(unit: str) -> bool:
    try:
        r = subprocess.run(["systemctl", "is-enabled", unit], capture_output=True, text=True, timeout=10)
        return r.stdout.strip() == "enabled"
    except Exception:
        return False


def check_files():
    check("FILE-1 app edge_ingest_client.py", (APP_DIR / "edge_ingest_client.py").is_file())
    check("FILE-2 core/ingest_auth.py", (APP_DIR / "core" / "ingest_auth.py").is_file())
    check("FILE-3 config/endpoints.json", (APP_DIR / "config" / "endpoints.json").is_file())
    try:
        cfg = json.loads((APP_DIR / "config" / "endpoints.json").read_text(encoding="utf-8-sig"))
        check("FILE-4 endpoints.json valid", "ingest" in cfg, str(cfg)[:80])
    except Exception as e:
        check("FILE-4 endpoints.json valid", False, type(e).__name__)


def check_env(env):
    check("ENV-1 /opt/cortexcam/.env ada", ENV_FILE.is_file())
    if ENV_FILE.is_file():
        mode = ENV_FILE.stat().st_mode & 0o777
        check("ENV-2 izin .env 600", mode == 0o600, f"mode {oct(mode)}", critical=False)
    check("ENV-3 CORTEX_SITE_ID terisi", bool(env.get("CORTEX_SITE_ID")))
    check("ENV-4 CORTEX_TARGET_URL terisi", bool(env.get("CORTEX_TARGET_URL")),
          env.get("CORTEX_TARGET_URL", ""))
    check("ENV-5 CORTEX_INGEST_TOKEN terisi", len(env.get("CORTEX_INGEST_TOKEN", "")) >= 16,
          "token kosong/pendek")
    target = env.get("CORTEX_TARGET_URL", "")
    check("ENV-6 target pakai port 8787", target.endswith(":8787/ingest"), target)


def check_services():
    check("SVC-1 cortexcam-ingest aktif", systemctl_active("cortexcam-ingest") == "active",
          systemctl_active("cortexcam-ingest"))
    check("SVC-2 cortexcam-ingest enabled", systemctl_enabled("cortexcam-ingest"))
    check("SVC-3 cortexcam-go2rtc aktif", systemctl_active("cortexcam-go2rtc") == "active",
          systemctl_active("cortexcam-go2rtc"), critical=False)
    check("SVC-4 cortexcam-go2rtc enabled", systemctl_enabled("cortexcam-go2rtc"), critical=False)
    check("SVC-5 port go2rtc 1984", port_open("127.0.0.1", 1984), critical=False)


def check_network(env):
    target = urlparse(env.get("CORTEX_TARGET_URL", "") or "http://127.0.0.1:8787/ingest")
    host, port = target.hostname, target.port or 80
    check("NET-1 receiver Mini PC terjangkau", port_open(host, port, 5.0), f"{host}:{port}")
    ts = shutil.which("tailscale")
    check("NET-2 perintah tailscale ada", bool(ts), "tailscale tidak terpasang")
    if ts:
        try:
            r = subprocess.run(["tailscale", "ip", "-4"], capture_output=True, text=True, timeout=10)
            ip = (r.stdout or "").strip().splitlines()
            check("NET-3 Tailscale IP ada", bool(ip), "belum connect")
        except Exception:
            check("NET-3 Tailscale IP ada", False, "tailscale error")


def check_cameras(env):
    found = 0
    for i in (1, 2, 3, 4):
        url = env.get(f"CAM{i}_RTSP_URL", "").strip()
        if not url:
            continue
        found += 1
        host, port = tcp_target(url)
        check(f"CAM-{i} RTSP {host}:{port} terbuka", port_open(host, port, 4.0),
              "port RTSP tidak terbuka", critical=False)
    check("CAM-0 ada minimal 1 URL RTSP", found > 0, "semua CAM*_RTSP_URL kosong", critical=False)


def check_disk_queue():
    try:
        total, used, free = shutil.disk_usage(str(DEST))
        pct = free / total * 100.0
        check("DISK-1 sisa disk >= 15%", pct >= 15.0, f"{pct:.1f}%")
    except OSError:
        check("DISK-1 sisa disk >= 15%", False, "path tidak ada")
    q = APP_DIR / "logs" / "offline_queue.jsonl"
    try:
        n = sum(1 for _ in q.open(encoding="utf-8"))
    except OSError:
        n = 0
    check("QUEUE-1 antrean offline wajar (<1000)", n < 1000, f"{n} event menunggu", critical=False)


def run_send_test():
    try:
        r = subprocess.run([sys.executable, str(APP_DIR / "edge_ingest_client.py"),
                            "--camera-id", "readiness-check", "--event", "internal_check"],
                           capture_output=True, text=True, timeout=90, cwd=str(APP_DIR))
        ok = r.returncode == 0
        detail = (r.stdout or r.stderr or "").strip().splitlines()[-1:] or [""]
        check("TEST-1 kirim 1 event ke receiver", ok, detail[0][:120])
    except Exception as e:
        check("TEST-1 kirim 1 event ke receiver", False, type(e).__name__)


def main() -> int:
    parser = argparse.ArgumentParser(description="Cek kesiapan STB Edge Node CortexCam")
    parser.add_argument("--send-test", action="store_true", help="Kirim 1 event uji ke Mini PC")
    args = parser.parse_args()

    print("=== CortexCam STB Readiness Check ===")
    print(f"Host: {socket.gethostname()} | App: {APP_DIR}")
    print()
    env = env_vals(ENV_FILE)
    check_files()
    check_env(env)
    check_services()
    check_network(env)
    check_cameras(env)
    check_disk_queue()
    if args.send_test:
        run_send_test()

    print()
    total = len(RESULTS)
    passed = sum(1 for r in RESULTS if r[1])
    crit = [r for r in RESULTS if not r[1] and r[3]]
    warn = [r for r in RESULTS if not r[1] and not r[3]]
    pct = (passed / total * 100.0) if total else 0.0
    print(f"RINGKASAN: {passed}/{total} lulus ({pct:.0f}%), {len(crit)} kritis gagal, {len(warn)} peringatan")
    if crit:
        print("KEKURANGAN KRITIS:")
        for name, _, detail, _ in crit:
            print(f"  - {name} {detail}")
    return 0 if not crit else 1


if __name__ == "__main__":
    raise SystemExit(main())
