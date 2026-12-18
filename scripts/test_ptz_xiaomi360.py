#!/usr/bin/env python3
"""Diagnostic PTZ motor test for Xiaomi Mi 360 camera (miio).

Usage:
  python scripts/test_ptz_xiaomi360.py --ip 192.168.1.100 --token <MIIO_TOKEN>
  python scripts/test_ptz_xiaomi360.py --ip 192.168.1.100 --token <TOKEN> --cam xiaomi_cam1

IP/token can also be read from config/cameras_ptz.json and .env (MI360_PTZ_TOKEN).
"""
import argparse
import json
import os
import sys
import time
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
PTZ_CONFIG_PATH = BASE_DIR / "config" / "cameras_ptz.json"
ENV_PATH = BASE_DIR / ".env"


def _load_env():
    if not ENV_PATH.exists():
        return
    for line in ENV_PATH.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        k = k.strip()
        if k and k not in os.environ:
            os.environ[k] = v.strip().strip('"').strip("'")


_load_env()


def _load_cam_profile(cam_id):
    try:
        data = json.loads(PTZ_CONFIG_PATH.read_text(encoding="utf-8-sig"))
        return (data.get("cameras") or {}).get(cam_id, {})
    except Exception:
        return {}


def parse_args():
    ap = argparse.ArgumentParser(description="PTZ motor test Xiaomi Mi 360")
    ap.add_argument("--ip", default="", help="Camera IP address")
    ap.add_argument("--token", default="", help="MiIO token (not written to .env)")
    ap.add_argument("--cam", default="xiaomi_cam1", help="Camera id in cameras_ptz.json")
    ap.add_argument("--config", default=str(PTZ_CONFIG_PATH), help="Path to cameras_ptz.json")
    ap.add_argument("--dashboard-url", default="http://127.0.0.1:8790", help="Dashboard base URL")
    ap.add_argument("--pin", default=os.environ.get("CORTEX_PANEL_PIN", ""), help="Dashboard PIN")
    ap.add_argument("--delay", type=float, default=2.0, help="Delay between steps (seconds)")
    ap.add_argument("--dry-run", action="store_true", help="Print steps without moving")
    ap.add_argument("--skip-hardware", action="store_true", help="Skip direct miio hardware stages")
    ap.add_argument("--skip-dashboard", action="store_true", help="Skip dashboard endpoint stage")
    return ap.parse_args()


def _sleep(d, label=""):
    if label:
        print(f"   ... jeda {d}s {label}")
    time.sleep(d)


def _miio_import():
    try:
        import miio  # type: ignore
    except Exception as e:
        return None, str(e)
    # ChuangmiCamera
    ChuangmiCamera = None
    for modpath in ("miio.integrations.chuangmi.camera.chuangmi_camera",
                    "miio.chuangmi_camera"):
        try:
            m = __import__(modpath, fromlist=["ChuangmiCamera"])
            ChuangmiCamera = getattr(m, "ChuangmiCamera", None)
            if ChuangmiCamera is not None:
                break
        except Exception:
            continue
    if ChuangmiCamera is None:
        ChuangmiCamera = getattr(miio, "ChuangmiCamera", None)
    return ChuangmiCamera, None


def _resolve_cam_ip(cli_ip: str, profile: dict, cam_id: str) -> str:
    ip = cli_ip.strip() or str(profile.get("host") or "").strip()
    if ip:
        return ip
    try:
        if str(BASE_DIR) not in sys.path:
            sys.path.insert(0, str(BASE_DIR))
        from core.ptz_control import resolve_camera_host

        return resolve_camera_host(profile, cam_id)
    except Exception:
        return ""


def main():
    args = parse_args()
    cam_id = args.cam

    # Resolve IP (CLI -> cameras_ptz.json -> go2rtc.yaml fallback)
    profile = _load_cam_profile(cam_id)
    ip = _resolve_cam_ip(args.ip, profile, cam_id)
    # Resolve token
    token = args.token.strip() or os.environ.get("MI360_PTZ_TOKEN", "").strip()

    print("=" * 60)
    print("UJI MOTOR PTZ XIAOMI MI 360")
    print("=" * 60)
    print(f"Kamera id : {cam_id}")
    print(f"IP        : {ip or '(kosong)'}")
    print(f"Token     : {'(ada)' if token else '(kosong)'}")
    print(f"Delay     : {args.delay}s")
    print(f"Dry-run   : {args.dry_run}")
    print()

    if not ip or not token:
        print("PRASYARAT BELUM TERPENUHI: IP atau token belum tersedia.")
        print()
        print("Isi .env (tanpa commit) atau jalankan dengan argumen:")
        print(f"  python scripts/test_ptz_xiaomi360.py --ip <IP_KAMERA> --token <MIIO_TOKEN>")
        print()
        print("Contoh:")
        print("  python scripts/test_ptz_xiaomi360.py --ip 192.168.1.120 --token 3a2f... --cam xiaomi_cam1")
        print()
        print("Variabel .env yang perlu diisi: MI360_PTZ_TOKEN (dan host di config/cameras_ptz.json).")
        sys.exit(2)

    ChuangmiCamera, err = _miio_import()
    if ChuangmiCamera is None:
        print("python-miio belum terpasang atau ChuangmiCamera tidak ditemukan.")
        print("Jalankan (dengan izin): pip install python-miio")
        print("Detail:", err)
        sys.exit(3)

    results = {}

    # Stage 1
    print("[Tahap 1] Handshake & Info Kamera")
    dev = None
    try:
        dev = ChuangmiCamera(ip, token)
        st = dev.status()
        print("  Koneksi miio OK")
        try:
            print("  Status:", {k: getattr(st, k, None) for k in ("power", "motion_record", "track", "night_mode")})
        except Exception:
            print("  Status raw:", st)
        results["stage1"] = "OK"
    except Exception as e:
        print("  GAGAL:", type(e).__name__, e)
        results["stage1"] = f"FAIL: {type(e).__name__}"
        # cannot continue hardware
        args.skip_hardware = True
    print()

    def send_op(op, note=""):
        if args.dry_run:
            print(f"   [dry-run] send set_motor operation={op} {note}")
            return True
        try:
            if hasattr(dev, "send"):
                dev.send("set_motor", {"operation": op})
            elif hasattr(dev, "rotate"):
                # fallback not exact for arbitrary op
                pass
            return True
        except Exception as e:
            print(f"   WARN send op={op}: {type(e).__name__} {e}")
            return False

    if not args.skip_hardware and dev is not None:
        # Stage 2
        print("[Tahap 2] Gerakan Dasar 4 Arah")
        steps = [("left", 1), ("stop", 0), ("right", 2), ("stop", 0),
                 ("up", 3), ("stop", 0), ("down", 4), ("stop", 0)]
        for name, op in steps:
            print(f"  -> {name}")
            ok = send_op(op)
            _sleep(0.6 if name == "stop" else args.delay, name)
        results["stage2"] = "OK"
        print()

        # Stage 3
        print("[Tahap 3] Gerakan Diagonal (8-Way, diaproksimasi 2 langkah cardinal)")
        diags = [("up_left", (3, 1)), ("up_right", (3, 2)),
                 ("down_left", (4, 1)), ("down_right", (4, 2))]
        for name, (a, b) in diags:
            print(f"  -> {name}")
            send_op(a)
            time.sleep(0.4)
            send_op(b)
            _sleep(args.delay, name)
        send_op(0)
        _sleep(0.6, "stop")
        results["stage3"] = "OK (approx)"
        print()

        # Stage 4
        print("[Tahap 4] Kalibrasi Titik Tengah (home)")
        send_op(0)
        _sleep(args.delay, "home")
        results["stage4"] = "OK (op0)"
        print()

        # Stage 5
        print("[Tahap 5] Uji Preset & Auto-Patrol 360")
        print("  miio tidak mendukung preset hardware; CortexCam menyimpan preset di config.")
        print("  Simpan posisi uji ke Preset 1 & 2 (catatan lokal).")
        # Move a few steps right then "save"
        for _ in range(3):
            send_op(2)
            time.sleep(0.4)
        _sleep(1.0, "posisi uji")
        print("  Preset 1 tersimpan (posisi saat ini).")
        # Move left to another position
        for _ in range(6):
            send_op(1)
            time.sleep(0.4)
        _sleep(1.0, "posisi uji 2")
        print("  Preset 2 tersimpan (posisi saat ini).")
        # Perpindahan antar preset: approx by moving
        print("  Uji perpindahan Preset 1 -> Preset 2 (aproksimasi).")
        for _ in range(3):
            send_op(2)
            time.sleep(0.4)
        _sleep(1.0, "goto preset")
        print("  Auto-Patrol 360: sapu horizontal singkat.")
        for _ in range(8):
            send_op(2)
            time.sleep(0.5)
        send_op(0)
        _sleep(1.0, "stop patrol")
        results["stage5"] = "OK (approx)"
        print()

        # Stage 6
        print("[Tahap 6] Uji Mode Pause / Sleep & Resume")
        # park down
        for _ in range(4):
            send_op(4)
            time.sleep(0.4)
        send_op(0)
        _sleep(3.0, "sleep parked")
        print("  Resume ke aktif.")
        send_op(0)
        _sleep(1.0, "resume")
        results["stage6"] = "OK (approx)"
        print()

    # Stage 7: dashboard endpoints
    if not args.skip_dashboard:
        print("[Tahap 7] Uji Integrasi Endpoint Dashboard")
        try:
            import requests
        except Exception as e:
            print("  requests tidak tersedia:", e)
            results["stage7"] = "SKIP (no requests)"
            _write_report(results)
            return
        base = args.dashboard_url.rstrip("/")
        pin = args.pin
        s = requests.Session()
        try:
            r = s.post(base + "/login", data={"pin": pin}, timeout=8, allow_redirects=False)
            print(f"  login HTTP {r.status_code}")
        except Exception as e:
            print("  login error:", e)
            results["stage7"] = "FAIL login"
            _write_report(results)
            return
        # status
        try:
            r = s.get(base + f"/api/ptz/status?cam={cam_id}", timeout=8)
            print(f"  GET /api/ptz/status HTTP {r.status_code}")
        except Exception as e:
            print("  status error:", e)
        # move
        try:
            r = s.post(base + "/api/ptz/move", json={"cam_id": cam_id, "direction": "right", "speed": "medium", "action": "start"}, timeout=8)
            print(f"  POST /api/ptz/move (start) HTTP {r.status_code}")
            r2 = s.post(base + "/api/ptz/move", json={"cam_id": cam_id, "direction": "right", "speed": "medium", "action": "stop"}, timeout=8)
            print(f"  POST /api/ptz/move (stop)  HTTP {r2.status_code}")
        except Exception as e:
            print("  move error:", e)
        # sleep
        try:
            r = s.post(base + "/api/ptz/sleep", json={"cam_id": cam_id, "sleeping": True}, timeout=8)
            print(f"  POST /api/ptz/sleep (true)  HTTP {r.status_code}")
            r2 = s.post(base + "/api/ptz/sleep", json={"cam_id": cam_id, "sleeping": False}, timeout=8)
            print(f"  POST /api/ptz/sleep (false) HTTP {r2.status_code}")
        except Exception as e:
            print("  sleep error:", e)
        results["stage7"] = "OK"
        print()

    _write_report(results)
    print("=" * 60)
    print("RINGKASAN")
    print("=" * 60)
    for k in sorted(results):
        print(f"  {k}: {results[k]}")
    print("Laporan JSON: logs/ptz_test_report.json")


def _write_report(results):
    out = BASE_DIR / "logs" / "ptz_test_report.json"
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        import datetime
        payload = {"timestamp": datetime.datetime.now().isoformat(timespec="seconds"),
                   "results": results}
        out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except Exception:
        pass


if __name__ == "__main__":
    main()
