"""Cortex Cam AI - Smart CCTV Dashboard (Owner Control), dengan agent AI "Oyyo".

Jalankan:  python app.py   ->  http://localhost:8088

Modul ini berdiri sendiri. Ia tidak meng-import dan tidak mengubah file bot Telegram.
Yang boleh ditulis hanya: ../config/telegram_clients.json, ../config/mute_alert.json,
dan folder web_dashboard/data/ (klip, riwayat, secret sesi).
"""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import uuid
from datetime import datetime, timedelta
from functools import wraps
from pathlib import Path
from zoneinfo import ZoneInfo

from flask import Flask, abort, has_request_context, jsonify, request, send_file, send_from_directory, session

import agent

BASE = Path(__file__).resolve().parent


def load_env_file(path):
    """Baca web_dashboard/.env (KEY=nilai). Environment asli tetap diutamakan."""
    if path.is_file():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            k, sep, v = line.strip().partition("=")
            if sep and not k.startswith("#"):
                os.environ.setdefault(k.strip(), v.strip().strip("\"'"))


load_env_file(BASE / ".env")
ROOT = Path(os.environ.get("OYYO_ROOT", BASE.parent)).resolve()
load_env_file(ROOT / ".env")

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
try:
    import mini_pc_data as MPD
except Exception:  # noqa: BLE001
    MPD = None
CONFIG = ROOT / "config"
RECORDINGS = ROOT / "recordings"
CLIENTS_FILE = CONFIG / "telegram_clients.json"
MUTE_FILE = CONFIG / "mute_alert.json"
PASSWORD_FILE = CONFIG / "owner_password.json"
CAMERAS_FILE = CONFIG / "cameras.json"

DEMO = not (CLIENTS_FILE.exists() or PASSWORD_FILE.exists() or RECORDINGS.exists())
DATA = BASE / "data" / ("demo" if DEMO else "live")
CLIPS = DATA / "clips"
CLIPS.mkdir(parents=True, exist_ok=True)
if DEMO:  # mode demo tidak pernah menulis ke ../config
    CLIENTS_FILE = DATA / "telegram_clients.json"
    MUTE_FILE = DATA / "mute_alert.json"

TZ = ZoneInfo("Asia/Makassar")
HOST = os.environ.get("OYYO_HOST", "127.0.0.1")
PORT = int(os.environ.get("OYYO_PORT", "8088"))
DVR_GB = float(os.environ.get("OYYO_DVR_GB", "200"))
ONLINE_WINDOW = int(os.environ.get("OYYO_ONLINE_MINUTES", "10")) * 60
MAX_CLIP_SECONDS = 600
BOT_TOKEN = os.environ.get("OYYO_TELEGRAM_BOT_TOKEN", "")
SEND_TO = os.environ.get("OYYO_TELEGRAM_CHAT_ID", "")
TG_API = os.environ.get("OYYO_TELEGRAM_API", "https://api.telegram.org")
LOCAL_NAMES = {"localhost", "127.0.0.1", "[::1]"}
ALLOWED_HOSTS = LOCAL_NAMES | {
    h.strip().lower() for h in os.environ.get("OYYO_ALLOWED_HOSTS", "").split(",") if h.strip()
}

DEFAULT_CAMERAS = [
    {"id": "cam1", "name": "Xiaomi Cam 1", "location": "Front Entrance"},
    {"id": "cam2", "name": "Xiaomi Cam 2", "location": "Storage Area"},
]

lock = threading.RLock()


def L(id_text, en_text):
    """Pesan dua bahasa."""
    return {"id": id_text, "en": en_text}


def pick(msg, lang=None):
    if not isinstance(msg, dict):
        return msg
    if lang is None:
        lang = request.headers.get("X-Lang") if has_request_context() else "id"
    return msg["en" if lang == "en" else "id"]


class DataError(Exception):
    def __init__(self, id_text, en_text):
        super().__init__(id_text)
        self.msg = L(id_text, en_text)


def err(code, id_text, en_text):
    return jsonify(error=pick(L(id_text, en_text))), code


def now():
    return datetime.now(TZ)


def read_json(path, default):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        raise DataError(f"{path.name} tidak bisa dibaca. File tidak diubah, mohon periksa isinya.",
                        f"{path.name} could not be read. The file was not changed, please check its contents.")


def write_json(path, value):
    """Tulis atomik + simpan satu salinan .bak dari isi sebelumnya."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        shutil.copy2(path, path.with_name(path.name + ".bak"))
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    tmp.write_text(json.dumps(value, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def log_event(kind, title, detail):
    with lock:
        path = DATA / "events.json"
        events = read_json(path, [])
        events.insert(0, {"kind": kind, "title": title, "detail": detail,
                          "time": now().strftime("%d-%m %H:%M")})
        write_json(path, events[:100])


# ---------------------------------------------------------------- kamera & rekaman
def cameras():
    raw = read_json(CAMERAS_FILE, None)
    if isinstance(raw, dict):
        raw = raw.get("cameras")
    out = []
    if not raw:
        # fallback: derive dari folder recordings/ + nama dari cameras_ptz.json
        ptz = read_json(CONFIG / "cameras_ptz.json", {}) or {}
        ptz_cams = (ptz.get("cameras") if isinstance(ptz, dict) else None) or {}
        if RECORDINGS.is_dir():
            for d in sorted(RECORDINGS.iterdir()):
                if d.is_dir() and re.fullmatch(r"[\w-]+", d.name):
                    info = ptz_cams.get(d.name, {}) if isinstance(ptz_cams, dict) else {}
                    out.append({"id": d.name,
                                "name": str(info.get("name") or d.name),
                                "location": str(info.get("location", ""))})
        if not out:
            raw = DEFAULT_CAMERAS
    for c in (raw or []):
        cid = str(c.get("id", "")) if isinstance(c, dict) else str(c)
        if re.fullmatch(r"[\w-]+", cid):  # whitelist field: URL RTSP / kredensial tidak ikut
            out.append({"id": cid, "name": str(c.get("name", cid)) if isinstance(c, dict) else cid,
                        "location": str(c.get("location", "")) if isinstance(c, dict) else ""})
    # de-dupe
    seen = set()
    uniq = []
    for c in out:
        if c["id"] in seen:
            continue
        seen.add(c["id"])
        uniq.append(c)
    return uniq or DEFAULT_CAMERAS


def files_of(cam_id, suffixes):
    folder = RECORDINGS / cam_id
    if DEMO or not folder.is_dir():
        return []
    return [p for p in folder.rglob("*")
            if p.suffix.lower() in suffixes and p.is_file() and not p.is_symlink()]


def file_start(path):
    """Waktu mulai rekaman dari nama file (tanggal-jam atau epoch 10 digit)."""
    m = re.search(r"(20\d{2})-?(\d{2})-?(\d{2})[_ T-]?(\d{2})[-.:]?(\d{2})[-.:]?(\d{2})", path.name)
    if m:
        try:
            return datetime(*map(int, m.groups()), tzinfo=TZ)
        except ValueError:
            pass
    m = re.search(r"(?<!\d)(1\d{9})(?!\d)", path.name)
    if m:
        return datetime.fromtimestamp(int(m.group(1)), TZ)
    return None


def camera_status():
    ids = [c["id"] for c in cameras()]
    online_map = MPD.camera_online_status(ids) if MPD else {}
    health_map = MPD.camera_health_summary(ids) if MPD else {}
    out = []
    for c in cameras():
        if DEMO:
            out.append({**c, "online": True, "last_seen": now().strftime("%d-%m-%Y %H:%M:%S"),
                        "stream_url": f"{MPD.GO2RTC_BASE}/stream.html?src={c['id']}" if MPD else ""})
            continue
        times = []
        for p in files_of(c["id"], {".mp4", ".jpg", ".jpeg"}):
            try:
                times.append(p.stat().st_mtime)
            except OSError:
                pass
        last = max(times, default=None)
        out.append({**c,
                    "online": bool(online_map.get(c["id"], False)),
                    "last_seen": datetime.fromtimestamp(last, TZ).strftime("%d-%m-%Y %H:%M:%S") if last else None,
                    "stream_url": (f"{MPD.GO2RTC_BASE}/stream.html?src={c['id']}" if MPD else ""),
                    "health": health_map.get(c["id"], {})})
    return out


def disk_info():
    if DEMO:
        return {"quota_gb": 200, "free_gb": 136, "used_gb": 64, "free_pct": 68,
                "days_left": 14, "health": "Healthy"}
    base = RECORDINGS if RECORDINGS.exists() else ROOT
    used, oldest = 0, None
    for p in base.rglob("*") if RECORDINGS.exists() else []:
        try:
            if p.is_file() and not p.is_symlink():
                st = p.stat()
                used += st.st_size
                oldest = min(oldest or st.st_mtime, st.st_mtime)
        except OSError:
            pass
    gb = 1024 ** 3
    free = min(max(DVR_GB * gb - used, 0), shutil.disk_usage(base).free)
    pct = round(free / (DVR_GB * gb) * 100)
    days = None
    if oldest and used and time.time() - oldest > 86400:
        days = int(free / (used / ((time.time() - oldest) / 86400)))
    return {"quota_gb": round(DVR_GB), "free_gb": round(free / gb, 1), "used_gb": round(used / gb, 1),
            "free_pct": pct, "days_left": days,
            "health": "Healthy" if pct > 20 else "Warning" if pct > 8 else "Critical"}


_ntp = {"at": 0, "value": "Tidak diketahui"}


def ntp_status():
    if DEMO:
        return "Perfect"
    if time.time() - _ntp["at"] > 60:
        value = "Tidak diketahui"
        if shutil.which("timedatectl"):
            try:
                r = subprocess.run(["timedatectl", "show", "-p", "NTPSynchronized", "--value"],
                                   capture_output=True, text=True, timeout=3)
                value = {"yes": "Sinkron", "no": "Belum sinkron"}.get(r.stdout.strip(), value)
            except (OSError, subprocess.SubprocessError):
                pass
        _ntp.update(at=time.time(), value=value)
    return _ntp["value"]


# ---------------------------------------------------------------- akun staf
def _resolve_chat_id(r):
    cid = r.get("chat_id")
    if cid not in (None, ""):
        return str(cid)
    env_name = r.get("chat_id_env")
    if env_name:
        val = os.environ.get(str(env_name), "")
        if val:
            return str(val)
        return f"env:{env_name}"
    return ""


def load_clients():
    """Kembalikan (dokumen_asli, daftar_record). Mendukung format bot (chat_id_env,
    allowed_cameras, client_name/owner_name) maupun format dashboard (chat_id, name,
    cameras). Record menunjuk ke dalam dokumen asli, field lain tetap utuh."""
    default = None
    if DEMO:
        default = {"clients": [
            {"chat_id": "9176514333", "name": "Owner", "role": "owner", "active": True, "cameras": ["cam1", "cam2"]},
            {"chat_id": "5521908812", "name": "Budi", "role": "staff", "active": False, "cameras": ["cam1"]},
            {"chat_id": "6630117745", "name": "Siska", "role": "staff", "active": True, "cameras": ["cam1", "cam2"]},
            {"chat_id": "7048823190", "name": "Made", "role": "staff", "active": True, "cameras": ["cam2"]},
        ]}
    doc = read_json(CLIENTS_FILE, default if default is not None else {"clients": []})
    if isinstance(doc, list):
        recs = doc
    elif isinstance(doc, dict) and isinstance(doc.get("clients"), list):
        recs = doc["clients"]
    else:
        raise DataError("Struktur telegram_clients.json belum dikenali dashboard. File tidak diubah. Lihat format yang didukung di README.",
                        "telegram_clients.json has an unrecognized structure. The file was not changed. See the supported format in the README.")
    if not all(isinstance(r, dict) and ("chat_id" in r or "chat_id_env" in r) for r in recs):
        raise DataError("Ada akun tanpa chat_id di telegram_clients.json. File tidak diubah.",
                        "An account in telegram_clients.json has no chat_id. The file was not changed.")
    return doc, recs


def public_client(r):
    cid = _resolve_chat_id(r)
    name = r.get("name") or r.get("owner_name") or r.get("client_name") or cid
    cams = r.get("cameras", r.get("allowed_cameras", []))
    return {"chat_id": cid, "name": str(name),
            "role": "owner" if str(r.get("role", "")).lower() == "owner" else "staff",
            "active": bool(r.get("active", True)),
            "cameras": [str(x) for x in cams] if isinstance(cams, list) else []}


# ---------------------------------------------------------------- mute / snooze
def mute_state():
    doc = read_json(MUTE_FILE, {})
    if not isinstance(doc, dict):
        raise DataError("Struktur mute_alert.json belum dikenali. File tidak diubah.",
                        "mute_alert.json has an unrecognized structure. The file was not changed.")
    until = doc.get("muted_until")
    ts = None
    if isinstance(until, (int, float)):
        ts = float(until)
    elif isinstance(until, str) and until:
        try:
            d = datetime.fromisoformat(until)
            ts = (d if d.tzinfo else d.replace(tzinfo=TZ)).timestamp()
        except ValueError:
            raise DataError("Nilai muted_until di mute_alert.json tidak dikenali.",
                            "The muted_until value in mute_alert.json is not recognized.")
    if ts and ts > time.time():
        return {"muted": True, "until": datetime.fromtimestamp(ts, TZ).strftime("%H:%M")}
    return {"muted": False, "until": None}


# ---------------------------------------------------------------- klip
def cut_clip(cam_id, start, end, out):
    segs = sorted((s, p) for p in files_of(cam_id, {".mp4"}) if (s := file_start(p)))
    if not segs:
        raise DataError("Belum ada file rekaman untuk kamera ini.", "There are no recordings for this camera yet.")
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        raise DataError("ffmpeg belum terpasang di komputer ini.", "ffmpeg is not installed on this computer.")
    chosen = []
    for s, p in segs:
        if s >= end or s < start - timedelta(hours=6):
            continue
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                            "-of", "csv=p=0", str(p)], capture_output=True, text=True, timeout=20)
        try:
            dur = float(r.stdout.strip())
        except ValueError:
            continue  # file rusak atau masih ditulis
        if s + timedelta(seconds=dur) > start:
            chosen.append((s, p, dur))
    if not chosen:
        raise DataError("Tidak ada rekaman pada tanggal dan jam tersebut.", "No recording exists for that date and time.")
    lines = []
    for s, p, dur in chosen:
        a = max((start - s).total_seconds(), 0)
        b = min((end - s).total_seconds(), dur)
        safe = str(p).replace("'", "'\\''")
        lines += [f"file '{safe}'", f"inpoint {a:.3f}", f"outpoint {b:.3f}"]
    listing = out.with_suffix(".txt")
    listing.write_text("\n".join(lines), encoding="utf-8")
    try:
        r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(listing),
                            "-c:v", "libx264", "-preset", "veryfast", "-crf", "25", "-pix_fmt", "yuv420p",
                            "-c:a", "aac", "-movflags", "+faststart", "-t", str((end - start).total_seconds()),
                            str(out)], capture_output=True, text=True, timeout=600)
    finally:
        listing.unlink(missing_ok=True)
    if r.returncode != 0 or not out.exists():
        out.unlink(missing_ok=True)
        raise DataError("ffmpeg gagal memotong rekaman ini.", "ffmpeg could not cut this recording.")


def send_telegram(path, caption, token=None, chat_id=None):
    token, chat_id = token or BOT_TOKEN, chat_id or SEND_TO
    boundary = uuid.uuid4().hex
    body = b""
    for k, v in {"chat_id": chat_id, "caption": caption}.items():
        body += f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
    body += (f'--{boundary}\r\nContent-Disposition: form-data; name="video"; filename="{path.name}"\r\n'
             "Content-Type: video/mp4\r\n\r\n").encode() + path.read_bytes() + f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(f"{TG_API}/bot{token}/sendVideo", data=body,
                                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return bool(json.load(resp).get("ok"))
    except Exception:  # jangan teruskan pesan error: URL-nya memuat token
        return False


# ---------------------------------------------------------------- login
def verify_password(password):
    doc = read_json(PASSWORD_FILE, None)
    try:
        if isinstance(doc, dict) and str(doc.get("hash", "")).count("$") >= 2:
            doc = doc["hash"]
        if isinstance(doc, str):
            parts = doc.split("$")
            if parts[0].startswith("pbkdf2:sha256"):  # format werkzeug
                it, salt, digest = int(parts[0].split(":")[2]), parts[1].encode(), bytes.fromhex(parts[2])
            elif parts[0] == "pbkdf2_sha256":  # format django
                it, salt, digest = int(parts[1]), parts[2].encode(), base64.b64decode(parts[3])
            else:
                return False
        else:  # {"salt": hex, "hash": hex, "iterations": n}
            it, salt, digest = int(doc["iterations"]), bytes.fromhex(doc["salt"]), bytes.fromhex(doc["hash"])
    except (KeyError, TypeError, ValueError, IndexError):
        return False
    if not digest or it < 1:
        return False
    got = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, it, dklen=len(digest))
    return hmac.compare_digest(got, digest)


def secret_key():
    path = DATA / ".session_secret"
    if not path.exists():
        path.write_text(secrets.token_hex(32))
        os.chmod(path, 0o600)
    return path.read_text().strip()


app = Flask(__name__, static_folder=None)
app.config.update(SECRET_KEY=secret_key(), SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Strict",
                  PERMANENT_SESSION_LIFETIME=timedelta(hours=12), MAX_CONTENT_LENGTH=64 * 1024)


def host_name():
    h = request.host.lower()
    return h[: h.index("]") + 1] if h.startswith("[") else h.split(":")[0]


def dev_bypass():
    return DEMO and request.remote_addr in ("127.0.0.1", "::1") and host_name() in LOCAL_NAMES


@app.before_request
def guard():
    if host_name() not in ALLOWED_HOSTS:
        abort(403, "Host tidak diizinkan. Tambahkan ke OYYO_ALLOWED_HOSTS.")
    if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("X-Oyyo") != "1":
        abort(403)


@app.after_request
def headers(resp):
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    if request.path.startswith("/api/"):
        resp.headers["Cache-Control"] = "no-store"
    return resp


@app.errorhandler(DataError)
def data_error(e):
    return jsonify(error=pick(e.msg)), 409


def owner_only(fn):
    @wraps(fn)
    def inner(*a, **kw):
        if not (session.get("owner") or dev_bypass()):
            return jsonify(error=pick(L("Silakan login sebagai Owner.", "Please sign in as Owner."))), 401
        return fn(*a, **kw)
    return inner


def body():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        abort(400)
    return data


# ---------------------------------------------------------------- halaman
@app.get("/")
def index():
    return send_from_directory(BASE / "static", "index.html")


@app.get("/static/<path:name>")
def static_files(name):
    return send_from_directory(BASE / "static", name)


@app.get("/favicon.ico")
def favicon():
    return "", 204


# ---------------------------------------------------------------- API
_failures = []


@app.get("/api/session")
def api_session():
    return jsonify(authenticated=bool(session.get("owner") or dev_bypass()), demo=DEMO,
                   dev_bypass=dev_bypass(), password_configured=PASSWORD_FILE.exists())


@app.post("/api/login")
def api_login():
    _failures[:] = [t for t in _failures if time.time() - t < 300]
    if len(_failures) >= 5:
        return err(429, "Terlalu banyak percobaan. Coba lagi dalam 5 menit.", "Too many attempts. Try again in 5 minutes.")
    if not PASSWORD_FILE.exists():
        return err(403, "config/owner_password.json belum ada. Lihat README.", "config/owner_password.json is missing. See the README.")
    if not verify_password(str(body().get("password", ""))):
        _failures.append(time.time())
        return err(401, "Password salah.", "Wrong password.")
    session.clear()
    session.permanent = True
    session["owner"] = True
    return jsonify(ok=True)


@app.post("/api/logout")
def api_logout():
    session.clear()
    return jsonify(ok=True)


@app.get("/api/state")
@owner_only
def api_state():
    warnings = []

    def safe(fn, fallback):
        try:
            return fn()
        except DataError as e:
            warnings.append(pick(e.msg))
            return fallback

    events = safe(lambda: read_json(DATA / "events.json", []), [])
    if DEMO:
        events = events + [
            {"kind": "motion", "title": "Xiaomi Cam 1", "detail": L("Gerakan terdeteksi", "Motion detected"), "time": now().strftime("%d-%m 09:41")},
            {"kind": "heartbeat", "title": "Heartbeat check", "detail": L("Semua kamera online", "All cameras online"), "time": now().strftime("%d-%m 09:45")},
            {"kind": "motion", "title": "Xiaomi Cam 2", "detail": L("Gerakan terdeteksi", "Motion detected"), "time": now().strftime("%d-%m 08:17")},
        ]
    requests_ = safe(lambda: read_json(DATA / "requests.json", []), [])
    if DEMO:
        requests_ = requests_ + [
            {"when": "17-12-2026 07:15:00", "camera": "Xiaomi Cam 1", "duration": 15, "status": "Ready", "message": L("Contoh data demo", "Sample demo data")},
            {"when": "10-12-2026 01:12:10", "camera": "Xiaomi Cam 2", "duration": 15, "status": "Ready", "message": L("Contoh data demo", "Sample demo data")},
        ]
    return jsonify(
        demo=DEMO, warnings=warnings,
        disk=safe(disk_info, None),
        cameras=safe(camera_status, []),
        camera_health=safe(lambda: MPD.camera_health_summary([c["id"] for c in cameras()]) if MPD else {}, {}),
        ntp=ntp_status(),
        clients=safe(lambda: [public_client(r) for r in load_clients()[1]], []),
        mute=safe(mute_state, {"muted": False, "until": None}),
        events=events[:30], requests=requests_[:30], agent=agent.status(),
        system={"telegram_send": bool(BOT_TOKEN and SEND_TO), "ffmpeg": bool(shutil.which("ffmpeg")),
                "recordings_found": RECORDINGS.is_dir(), "port": PORT,
                "metrics": safe(lambda: MPD.system_metrics(RECORDINGS, ROOT) if MPD else {}, {}),
                "services": safe(lambda: MPD.service_status() if MPD else {}, {})},
    )


@app.get("/api/snapshot/<cam_id>")
@owner_only
def api_snapshot(cam_id):
    ids = [c["id"] for c in cameras()]
    if cam_id not in ids:
        abort(404)
    if DEMO:
        return send_file(BASE / "static" / "demo" / f"cam{ids.index(cam_id) % 2 + 1}.jpg")
    images = files_of(cam_id, {".jpg", ".jpeg"})
    if images:
        return send_file(max(images, key=lambda p: p.stat().st_mtime), mimetype="image/jpeg")
    videos = sorted(files_of(cam_id, {".mp4"}), key=lambda p: p.stat().st_mtime, reverse=True)
    for video in videos[:3]:  # file terbaru bisa saja masih ditulis
        out = DATA / f"snapshot-{cam_id}.jpg"
        try:
            r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(video), "-frames:v", "1",
                                "-vf", "scale=960:-2", str(out)], capture_output=True, timeout=15)
        except (OSError, subprocess.SubprocessError):
            break
        if r.returncode == 0 and out.exists():
            return send_file(out, mimetype="image/jpeg")
    abort(404)


def set_mute(minutes):
    with lock:
        mute_state()  # menolak bila file tidak dikenali
        doc = read_json(MUTE_FILE, {})
        doc["muted_until"] = int(time.time() + minutes * 60) if minutes else 0
        write_json(MUTE_FILE, doc)
    state = mute_state()
    log_event("mute", "Alert Mode",
              L(f"Notifikasi dimatikan sampai {state['until']} WITA", f"Alerts muted until {state['until']} WITA") if minutes
              else L("Notifikasi aktif kembali", "Alerts are back on"))
    return state


@app.post("/api/mute")
@owner_only
def api_mute():
    minutes = body().get("minutes")
    if minutes not in (0, 30, 120):
        return err(400, "Durasi snooze tidak valid.", "Invalid snooze duration.")
    return jsonify(set_mute(minutes))


def clean_cameras(value):
    valid = {c["id"] for c in cameras()}
    if not isinstance(value, list) or not value or any(x not in valid for x in value):
        return None
    return list(dict.fromkeys(value))


@app.post("/api/staff")
@owner_only
def api_staff_add():
    data = body()
    chat_id, name = str(data.get("chat_id", "")).strip(), str(data.get("name", "")).strip()
    cams = clean_cameras(data.get("cameras"))
    if not re.fullmatch(r"-?\d{5,20}", chat_id):
        return err(400, "chat_id harus berupa angka (5-20 digit).", "chat_id must be a number (5-20 digits).")
    if not 1 <= len(name) <= 60:
        return err(400, "Nama wajib diisi (maks. 60 karakter).", "Name is required (max. 60 characters).")
    if not cams:
        return err(400, "Pilih minimal satu kamera.", "Select at least one camera.")
    with lock:
        doc, recs = load_clients()
        if any(_resolve_chat_id(r) == chat_id for r in recs):
            return err(400, "chat_id ini sudah terdaftar.", "This chat_id is already registered.")
        site_id = "SITE-MINI-PC"
        for r in recs:
            if str(r.get("role", "")).lower() == "owner" and r.get("site_id"):
                site_id = str(r.get("site_id"))
                break
        recs.append({"chat_id": chat_id, "role": "client", "site_id": site_id,
                     "client_name": name, "all_sites": False, "allowed_cameras": cams,
                     "timezone": "Asia/Makassar", "language": "auto", "active": True})
        write_json(CLIENTS_FILE, doc)
    log_event("staff", "Staff Access", L(f"{name} ditambahkan", f"{name} was added"))
    return jsonify(ok=True)


@app.patch("/api/staff/<chat_id>")
@owner_only
def api_staff_edit(chat_id):
    data = body()
    with lock:
        doc, recs = load_clients()
        rec = next((r for r in recs if _resolve_chat_id(r) == chat_id), None)
        if rec is None:
            return err(404, "Akun tidak ditemukan.", "Account not found.")
        if public_client(rec)["role"] == "owner":
            return err(400, "Akses Owner tidak bisa diubah dari dashboard.", "Owner access cannot be changed from the dashboard.")
        if "active" in data:
            if not isinstance(data["active"], bool):
                abort(400)
            rec["active"] = data["active"]
        if "cameras" in data:
            cams = clean_cameras(data["cameras"])
            if not cams:
                return err(400, "Pilih minimal satu kamera.", "Select at least one camera.")
            rec["cameras"] = cams
            rec["allowed_cameras"] = cams
        write_json(CLIENTS_FILE, doc)
    log_event("staff", "Staff Access", L(f"Akses {public_client(rec)['name']} diperbarui", f"Access for {public_client(rec)['name']} updated"))
    return jsonify(ok=True)


def run_clip(data, send=None):
    """Validasi, potong, (opsional) kirim. `send` = fungsi(path, caption) -> bool.
    Mengembalikan entri riwayat; melempar ValueError(L(...)) bila input salah."""
    cam = next((c for c in cameras() if c["id"] == data.get("camera")), None)
    if not cam:
        raise ValueError(L("Pilih kamera dulu.", "Choose a camera first."))
    fmt = "%d-%m-%Y %H:%M:%S"
    try:
        start = datetime.strptime(f"{data['date']} {data['start']}", fmt).replace(tzinfo=TZ)
        end = datetime.strptime(f"{data['date']} {data['end']}", fmt).replace(tzinfo=TZ)
    except (KeyError, ValueError):
        raise ValueError(L("Format: tanggal DD-MM-YYYY, jam HH:MM:SS.", "Format: date DD-MM-YYYY, time HH:MM:SS."))
    if end <= start:
        end += timedelta(days=1)  # melewati tengah malam
    seconds = int((end - start).total_seconds())
    if seconds > MAX_CLIP_SECONDS:
        raise ValueError(L("Durasi maksimal 10 menit. Periksa jam mulai dan jam selesai.",
                           "Maximum length is 10 minutes. Check the start and end time."))
    if end > now():
        raise ValueError(L("Waktu yang dipilih belum terjadi.", "The selected time is in the future."))

    entry = {"when": start.strftime(fmt), "camera": cam["name"], "duration": seconds}
    if DEMO:
        entry.update(status="Ready", message=L("Simulasi (mode demo), tidak ada video yang dikirim",
                                               "Simulated (demo mode), no video was sent"))
    else:
        out = CLIPS / f"{cam['id']}_{start:%Y%m%d_%H%M%S}_{uuid.uuid4().hex[:8]}.mp4"
        try:
            cut_clip(cam["id"], start, end, out)
        except (DataError, OSError, subprocess.SubprocessError) as e:
            entry.update(status="Failed", message=e.msg if isinstance(e, DataError) else L("Proses potong gagal.", "Cutting failed."))
        else:
            entry.update(status="Ready", file=out.name, message=L("Klip siap diunduh", "Clip is ready to download"))
            if send is None and BOT_TOKEN and SEND_TO:
                send = send_telegram
            if send:
                ok = send(out, f"{cam['name']} | {entry['when']} WITA | {seconds}s")
                entry["message"] = (L("Terkirim ke Telegram", "Sent to Telegram") if ok else
                                    L("Klip siap diunduh, tapi gagal terkirim ke Telegram", "Clip is ready to download, but sending to Telegram failed"))
    with lock:
        path = DATA / "requests.json"
        items = read_json(path, [])
        items.insert(0, entry)
        write_json(path, items[:100])
    log_event("clip", cam["name"], L(f"Permintaan klip {seconds} detik: {entry['status']}", f"{seconds}s clip request: {entry['status']}"))
    return entry


@app.post("/api/clip")
@owner_only
def api_clip():
    try:
        return jsonify(run_clip(body()))
    except ValueError as e:
        return jsonify(error=pick(e.args[0])), 400


@app.post("/api/agent")
@owner_only
def api_agent():
    data = body()
    text = str(data.get("message", "")).strip()[:1000]
    if not text:
        abort(400)
    lang = "en" if data.get("lang") == "en" else "id"
    return jsonify(reply=agent.reply(text, lang, "web"))


@app.get("/api/clips/<name>")
@owner_only
def api_clip_file(name):
    return send_from_directory(CLIPS, name, as_attachment=True)


agent.init(sys.modules[__name__])

if __name__ == "__main__":
    agent.start()
    print(f"Cortex Cam AI Dashboard -> http://localhost:{PORT}   (mode {'DEMO' if DEMO else 'LIVE'})")
    try:
        from waitress import serve
        serve(app, host=HOST, port=PORT, threads=8)
    except ImportError:
        app.run(host=HOST, port=PORT, threaded=True)
