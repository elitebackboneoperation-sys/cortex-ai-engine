"""Watcher deteksi gerakan super ringan untuk CortexCam.

Cara kerja:
- Ambil snapshot JPEG dari go2rtc (http://127.0.0.1:1984/api/frame.jpeg?src=...)
  tiap POLL_INTERVAL detik. Tidak membuka RTSP penuh terus-menerus.
- Bandingkan frame grayscale kecil (160x90) dengan frame sebelumnya memakai
  Pillow. Gerakan nyata = rata-rata selisih dan luas area perubahan melewati
  ambang. Noise cahaya kecil diabaikan.
- Hormati config/cctv_schedule.json: kamera yang sedang dinonaktifkan jadwal
  privasi dilewati.
- Kirim foto snapshot + timestamp + nama kamera ke Telegram chat Ebo yang
  terkunci. Cooldown 60 detik per kamera.
- Aktif/nonaktif alert lewat config/motion_config.json atau perintah Telegram
  /alert_on dan /alert_off.

Pakai:
  python scripts/cortex_motion_watcher.py            (loop)
  python scripts/cortex_motion_watcher.py --once     (satu putaran)
  python scripts/cortex_motion_watcher.py --test     (kirim 1 alert uji)
"""
import argparse
import base64
import datetime
import io
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from PIL import Image, ImageChops, ImageStat

BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = BASE_DIR / "config" / "motion_config.json"
SCHEDULE_PATH = BASE_DIR / "config" / "cctv_schedule.json"
LOG_PATH = BASE_DIR / "logs" / "motion_watcher.log"
STATE_PATH = BASE_DIR / "logs" / "motion_state.json"
HEARTBEAT_PATH = BASE_DIR / "logs" / "motion_heartbeat.txt"
LOCK_PATH = BASE_DIR / "logs" / "motion_watcher.lock"

GO2RTC = "http://127.0.0.1:1984"
CAMERAS = ("xiaomi_cam1", "xiaomi_cam2")

FRAME_SIZE = (160, 90)
PIXEL_DELTA = 25          # selisih per piksel yang dianggap berubah
MIN_CHANGED_FRACTION = 0.04
MIN_DIFF_MEAN = 8.0
CONFIRM_FRAMES = 2

DEFAULT_CONFIG = {
    "version": 1,
    "enabled": True,
    "poll_interval_seconds": 2.0,
    "cooldown_seconds": 43200,
    "confirm_frames": CONFIRM_FRAMES,
    "diff_mean_threshold": MIN_DIFF_MEAN,
    "min_changed_fraction": MIN_CHANGED_FRACTION,
}


def _log(msg: str) -> None:
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with LOG_PATH.open("a", encoding="utf-8") as f:
            f.write(json.dumps({
                "ts": datetime.datetime.now().isoformat(timespec="seconds"),
                "msg": msg,
            }, ensure_ascii=False) + "\n")
    except OSError:
        pass


def _heartbeat() -> None:
    try:
        HEARTBEAT_PATH.parent.mkdir(parents=True, exist_ok=True)
        HEARTBEAT_PATH.write_text(datetime.datetime.now().isoformat(timespec="seconds"),
                                  encoding="utf-8")
    except OSError:
        pass


def _load_json(path: Path, default=None):
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else default
    except (OSError, ValueError):
        return default


def _load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    cfg.update(_load_json(CONFIG_PATH, {}) or {})
    return cfg


def _save_config(cfg: dict) -> None:
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n",
                           encoding="utf-8")


def _state() -> dict:
    return _load_json(STATE_PATH, {}) or {}


def _save_state(state: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n",
                          encoding="utf-8")


def _load_project_env() -> None:
    env_path = BASE_DIR / ".env"
    if not env_path.exists():
        return
    try:
        for line in env_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            if key and key not in os.environ:
                os.environ[key] = value.strip().strip('"').strip("'")
    except OSError:
        pass


_load_project_env()

TELEGRAM_TOKEN = (os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip()
TELEGRAM_CHAT_ID = (os.environ.get("TELEGRAM_CLIENT_CHAT_ID") or "").strip()
TELEGRAM_API = "https://api.telegram.org/bot{token}/{method}"
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_VISION_MODEL = os.environ.get("GROQ_VISION_MODEL", "meta-llama/llama-4-scout-17b-16e-instruct").strip()
_VISION_LAST = {}
_VISION_THROTTLE = 30.0


def _telegram(method: str, fields: dict, files: list) -> dict:
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        return {"ok": False, "reason": "credentials_missing"}
    boundary = "----cortexmotion" + str(int(time.time() * 1000))
    body = io.BytesIO()
    for key, value in fields.items():
        body.write(f"--{boundary}\r\n".encode())
        body.write(f'Content-Disposition: form-data; name="{key}"\r\n\r\n'.encode())
        body.write(str(value).encode("utf-8"))
        body.write(b"\r\n")
    for name, filename, data, ctype in files:
        body.write(f"--{boundary}\r\n".encode())
        body.write(
            f'Content-Disposition: form-data; name="{name}"; filename="{filename}"\r\n'.encode())
        body.write(f"Content-Type: {ctype}\r\n\r\n".encode())
        body.write(data)
        body.write(b"\r\n")
    body.write(f"--{boundary}--\r\n".encode())
    payload = body.getvalue()
    req = urllib.request.Request(
        TELEGRAM_API.format(token=TELEGRAM_TOKEN, method=method),
        data=payload,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}",
                 "User-Agent": "cortex-motion/1.0"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            parsed = json.loads(resp.read().decode("utf-8"))
        return {"ok": bool(parsed.get("ok")), "reason": "sent" if parsed.get("ok") else "api_rejected"}
    except urllib.error.HTTPError as exc:
        return {"ok": False, "reason": f"http_{exc.code}"}
    except (urllib.error.URLError, OSError) as exc:
        return {"ok": False, "reason": type(exc).__name__}


def _send_photo(jpeg: bytes, caption: str) -> dict:
    caption = str(caption or "").replace("**", "").replace("###", "")[:900]
    return _telegram(
        "sendPhoto",
        {"chat_id": TELEGRAM_CHAT_ID, "caption": caption},
        [("photo", "snapshot.jpg", jpeg, "image/jpeg")],
    )


def _send_text(text: str) -> dict:
    data = json.dumps({"chat_id": TELEGRAM_CHAT_ID, "text": text}).encode("utf-8")
    req = urllib.request.Request(
        TELEGRAM_API.format(token=TELEGRAM_TOKEN, method="sendMessage"),
        data=data,
        headers={"Content-Type": "application/json", "User-Agent": "cortex-motion/1.0"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return {"ok": bool(json.loads(resp.read().decode("utf-8")).get("ok"))}
    except Exception as exc:
        return {"ok": False, "reason": type(exc).__name__}


def _grab_frame(camera: str, timeout: int = 6):
    url = f"{GO2RTC}/api/frame.jpeg?src={camera}"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            data = resp.read()
    except Exception:
        return None
    if not data or len(data) < 100:
        return None
    try:
        return Image.open(io.BytesIO(data))
    except Exception:
        return None


def _small_gray(img):
    return img.convert("L").resize(FRAME_SIZE)


def _motion_score(prev, cur, cfg: dict):
    """Kembalikan (hit, fraksi_perubahan, rata_selisih)."""
    diff = ImageChops.difference(prev, cur)
    mean = ImageStat.Stat(diff).mean[0]
    hist = diff.histogram()
    total = FRAME_SIZE[0] * FRAME_SIZE[1]
    changed = sum(hist[PIXEL_DELTA + 1:]) / float(total)
    hit = (mean >= float(cfg.get("diff_mean_threshold", MIN_DIFF_MEAN)) and
           changed >= float(cfg.get("min_changed_fraction", MIN_CHANGED_FRACTION)))
    return hit, changed, mean


def _vision_check(jpeg: bytes, camera: str) -> tuple:
    """Cek snapshot via Groq Vision. Kembalikan (tersedia, menarik, deskripsi).
    menarik=False berarti hanya kucing/cahaya/bayangan -> batalkan alert Telegram.
    Jika Groq tidak tersedia/gagal -> (False, True, "") agar fallback kirim lokal."""
    now = time.time()
    last = _VISION_LAST.get(camera, 0.0)
    if now - last < _VISION_THROTTLE:
        return False, True, ""
    _VISION_LAST[camera] = now
    api_key = (os.environ.get("GROQ_API_KEY") or "").strip()
    allow = (os.environ.get("ALLOW_CLOUD_AI") or "").strip().lower() == "true"
    if not api_key or not allow:
        return False, True, ""
    try:
        img = Image.open(io.BytesIO(jpeg))
        img.thumbnail((1024, 1024))
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=75)
        jpeg = buf.getvalue()
    except Exception:
        pass
    b64 = base64.b64encode(jpeg).decode("ascii")
    system = ("Anda asisten keamanan. Jawab singkat 1-2 kalimat Bahasa Indonesia. "
              "Tentukan apakah snapshot menunjukkan manusia/aktivitas mencurigakan "
              "atau hanya hewan peliharaan (kucing)/perubahan cahaya/bayangan.")
    user_text = ("Format jawaban: JENIS: <manusia|mencurigakan|kucing|cahaya|bayangan>; "
                 "DESKRIPSI: <1-2 kalimat>")
    payload = {
        "model": GROQ_VISION_MODEL,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": [
                {"type": "text", "text": user_text},
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
            ]},
        ],
        "max_tokens": 120,
        "temperature": 0.2,
    }
    req = urllib.request.Request(
        GROQ_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {api_key}",
                 "User-Agent": "cortex-motion/1.0"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        content = ((data.get("choices") or [{}])[0].get("message") or {}).get("content", "")
    except Exception:
        return False, True, ""
    low = (content or "").lower()
    jenis = ""
    if "jenis:" in low:
        part = low.split("jenis:", 1)[1]
        jenis = part.split(";", 1)[0].strip().split()[0] if part.strip() else ""
    skip_words = ("kucing", "cat", "cahaya", "bayangan", "shadow", "hewan", "animal")
    alert_words = ("manusia", "mencurigakan", "orang", "person", "intruder")
    is_skip = any(w in jenis for w in skip_words) or (not jenis and any(w in low for w in skip_words) and not any(w in low for w in alert_words))
    is_alert = any(w in jenis for w in alert_words) or (not jenis and any(w in low for w in alert_words))
    desc = (content or "").strip()[:400]
    if is_skip and not is_alert:
        return True, False, desc
    return True, True, desc


def _caption(camera: str, changed: float, cfg: dict) -> str:
    pct = round(changed * 100, 1)
    if changed >= 0.12:
        desc = "Gerakan besar memenuhi area pandang"
    elif changed >= 0.06:
        desc = "Gerakan mencurigakan terdeteksi"
    else:
        desc = "Aktivitas bergerak terdeteksi"
    frames = int(cfg.get("confirm_frames", CONFIRM_FRAMES))
    try:
        if str(BASE_DIR) not in sys.path:
            sys.path.insert(0, str(BASE_DIR))
        from core import hazard_filter
        confidence = min(99, max(1, round(changed * 100)))
        return hazard_filter.build_emergency_message({
            "kind": "suspicious_motion",
            "camera": camera,
            "site_id": cfg.get("site_id") or "SITE-MINI-PC",
            "label": desc,
            "confidence": confidence,
            "frames": frames,
        })[:900]
    except Exception:
        stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        return (f"Gerakan mencurigakan. Kamera {camera}, waktu {stamp}. "
                f"Perubahan {pct}% area frame dan terkonfirmasi {frames} frame; "
                f"balas klip {camera} untuk minta video 15 detik.")[:900]


def _schedule_disables(camera: str, now=None) -> bool:
    cfg = _load_json(SCHEDULE_PATH, {}) or {}
    if not cfg.get("enabled", False):
        return False
    if cfg.get("camera") != camera:
        return False
    try:
        sh, sm = str(cfg["disable_start"]).split(":")
        eh, em = str(cfg["disable_end"]).split(":")
        start = int(sh) * 60 + int(sm)
        end = int(eh) * 60 + int(em)
    except (KeyError, ValueError):
        return False
    n = now or datetime.datetime.now()
    minute = n.hour * 60 + n.minute
    if start <= end:
        return start <= minute < end
    return minute >= start or minute < end


def _active_streams() -> set:
    try:
        with urllib.request.urlopen(f"{GO2RTC}/api/streams", timeout=3) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return set(data.keys()) if isinstance(data, dict) else set()
    except Exception:
        return set()


def _poll_commands(max_seconds: float = 1.0) -> None:
    """Tangani /alert_on dan /alert_off dari chat Ebo yang terkunci."""
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        return
    # getUpdates di token yang sama dengan Agent Oyyo "mencuri" pesan Owner dari
    # poller Oyyo (offset ikut maju). Default MATI; pakai /mute & /unmute di Oyyo.
    if os.environ.get("WATCHER_TELEGRAM_COMMANDS", "false").strip().lower() != "true":
        return
    state = _state()
    offset = int(state.get("tg_offset", 0) or 0)
    url = TELEGRAM_API.format(token=TELEGRAM_TOKEN, method="getUpdates")
    url += f"?timeout=0&limit=20&offset={offset}"
    try:
        with urllib.request.urlopen(url, timeout=max_seconds + 4) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return
    if not data.get("ok"):
        return
    changed = False
    for upd in data.get("result", []):
        uid = upd.get("update_id")
        if isinstance(uid, int):
            state["tg_offset"] = uid + 1
            changed = True
        msg = upd.get("message") or {}
        chat_id = str((msg.get("chat") or {}).get("id", ""))
        text = (msg.get("text") or "").strip().lower()
        if chat_id != TELEGRAM_CHAT_ID:
            continue
        if text.startswith("/alert_on"):
            cfg = _load_config()
            cfg["enabled"] = True
            _save_config(cfg)
            _send_text("Alert gerakan diaktifkan.")
            _log("telegram_alert_on")
            continue
        if text.startswith("/alert_off"):
            cfg = _load_config()
            cfg["enabled"] = False
            _save_config(cfg)
            _send_text("Alert gerakan dinonaktifkan.")
            _log("telegram_alert_off")
            continue
        if text.startswith("/alert_cooldown"):
            parts = text.split()
            if len(parts) >= 2 and parts[1].isdigit():
                minutes = max(3, int(parts[1]))
                cfg = _load_config()
                cfg["cooldown_seconds"] = max(180, minutes * 60)
                _save_config(cfg)
                _send_text(f"Cooldown alert diatur ke {minutes} menit.")
                _log(f"telegram_alert_cooldown {minutes}m")
            else:
                _send_text("Format: /alert_cooldown <menit>")
            continue
        try:
            sys.path.insert(0, str(BASE_DIR))
            from core import cctv_control
            res = cctv_control.handle_text(msg.get("text") or "")
        except Exception:
            res = None
        if res:
            _send_text(res["reply"])
            _log(f"telegram_{res.get('action')}")
    if changed:
        _save_state(state)


def run_once(test: bool = False) -> dict:
    cfg = _load_config()
    streams = _active_streams()
    state = _state()
    cooldowns = state.get("cooldowns", {}) if isinstance(state.get("cooldowns"), dict) else {}
    prev_frames = {}
    now = time.time()

    if test:
        camera = CAMERAS[0]
        img = _grab_frame(camera)
        if img is None:
            result = _send_text("[UJI] Alert gerakan CortexCam: snapshot tidak tersedia.")
            _log(f"test_no_frame {result}")
            return {"ok": False, "reason": "no_frame", "telegram": result}
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=80)
        stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        caption = f"[UJI] Gerakan terdeteksi\nKamera: {camera}\nWaktu: {stamp}"
        result = _send_photo(buf.getvalue(), caption)
        _log(f"test_alert {camera} {result}")
        return {"ok": bool(result.get("ok")), "camera": camera, "telegram": result}

    detected = []
    for camera in CAMERAS:
        if camera not in streams:
            continue
        if _schedule_disables(camera):
            _log(f"skip_schedule {camera}")
            continue
        img = _grab_frame(camera)
        if img is None:
            _log(f"no_frame {camera}")
            continue
        small = _small_gray(img)
        prev = prev_frames.get(camera)
        hit, changed = False, 0.0
        if prev is not None:
            hit, changed, _mean = _motion_score(prev, small, cfg)
        if hit and cfg.get("enabled", True) and \
                changed >= float(cfg.get("min_changed_fraction", MIN_CHANGED_FRACTION)):
            last = float(cooldowns.get(camera, 0) or 0)
            if now - last >= max(180.0, float(cfg.get("cooldown_seconds", 43200))):
                buf = io.BytesIO()
                img.save(buf, format="JPEG", quality=80)
                jpeg = buf.getvalue()
                vok, interesting, vdesc = _vision_check(jpeg, camera)
                if vok and not interesting:
                    _log(f"vision_skip {camera} {vdesc}")
                else:
                    caption = _caption(camera, changed, cfg)
                    if vdesc:
                        caption = f"{caption} Analisis AI: {vdesc}"
                    result = _send_photo(jpeg, caption)
                    _log(f"alert {camera} {result} vision={vok}")
                    if result.get("ok"):
                        cooldowns[camera] = now
                        detected.append(camera)
        prev_frames[camera] = small

    state["cooldowns"] = cooldowns
    _save_state(state)
    _heartbeat()
    return {"ok": True, "detected": detected}


def _acquire_lock() -> bool:
    """Cegah dua instance berjalan bersamaan."""
    if LOCK_PATH.exists():
        try:
            pid = int(LOCK_PATH.read_text(encoding="utf-8").strip())
            import ctypes
            handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
            if handle:
                ctypes.windll.kernel32.CloseHandle(handle)
                return False
        except Exception:
            pass
    try:
        LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
        LOCK_PATH.write_text(str(os.getpid()), encoding="utf-8")
    except OSError:
        pass
    return True


def _release_lock() -> None:
    try:
        if LOCK_PATH.exists() and LOCK_PATH.read_text(encoding="utf-8").strip() == str(os.getpid()):
            LOCK_PATH.unlink()
    except OSError:
        pass


def main() -> int:
    ap = argparse.ArgumentParser(description="Watcher deteksi gerakan CortexCam")
    ap.add_argument("--once", action="store_true", help="Satu putaran lalu keluar")
    ap.add_argument("--test", action="store_true", help="Kirim 1 alert uji ke Telegram")
    args = ap.parse_args()

    if args.test:
        print(run_once(test=True))
        return 0

    if args.once:
        print(run_once())
        return 0

    if not _acquire_lock():
        print("watcher already running")
        return 0

    prev_frames = {}
    streaks = {}
    _log("watcher_start")
    last_cmd_poll = 0.0
    while True:
        cfg = _load_config()
        interval = float(cfg.get("poll_interval_seconds", 2.0))
        if time.time() - last_cmd_poll >= 3.0:
            _poll_commands()
            last_cmd_poll = time.time()
        streams = _active_streams()
        state = _state()
        cooldowns = state.get("cooldowns", {}) if isinstance(state.get("cooldowns"), dict) else {}
        now = time.time()
        for camera in CAMERAS:
            if camera not in streams:
                continue
            if _schedule_disables(camera):
                continue
            img = _grab_frame(camera)
            if img is None:
                continue
            small = _small_gray(img)
            prev = prev_frames.get(camera)
            hit, changed = False, 0.0
            if prev is not None:
                hit, changed, _mean = _motion_score(prev, small, cfg)
            if hit:
                streaks[camera] = streaks.get(camera, 0) + 1
            else:
                streaks[camera] = 0
            need = int(cfg.get("confirm_frames", CONFIRM_FRAMES))
            if (hit and streaks[camera] >= need and cfg.get("enabled", True) and
                    changed >= float(cfg.get("min_changed_fraction", MIN_CHANGED_FRACTION))):
                last = float(cooldowns.get(camera, 0) or 0)
                if now - last >= max(180.0, float(cfg.get("cooldown_seconds", 43200))):
                    buf = io.BytesIO()
                    img.save(buf, format="JPEG", quality=80)
                    jpeg = buf.getvalue()
                    vok, interesting, vdesc = _vision_check(jpeg, camera)
                    if vok and not interesting:
                        _log(f"vision_skip {camera} {vdesc}")
                    else:
                        caption = _caption(camera, changed, cfg)
                        if vdesc:
                            caption = f"{caption} Analisis AI: {vdesc}"
                        result = _send_photo(jpeg, caption)
                        _log(f"alert {camera} {result} vision={vok}")
                        if result.get("ok"):
                            cooldowns[camera] = now
                            state["cooldowns"] = cooldowns
                            _save_state(state)
            prev_frames[camera] = small
        _heartbeat()
        time.sleep(max(0.5, interval))
    _release_lock()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
