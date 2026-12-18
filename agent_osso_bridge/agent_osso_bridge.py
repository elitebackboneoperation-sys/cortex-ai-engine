"""Agent Osso Voice Bridge (Mini PC).

Layanan ringan: polling Telegram (voice note / teks), STT via Groq Whisper,
proses via Grok (xAI), balas ke Telegram, dan push event JSON ke dashboard TV
(EBO Command Center) via polling endpoint.

Jalankan: python agent_osso_bridge.py
"""

import asyncio
import json
import os
import re
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# ---------------------------------------------------------------- config
BASE_DIR = Path(__file__).resolve().parent
AUDIO_DIR = BASE_DIR / "audio"
LOG_DIR = BASE_DIR / "logs"
AUDIO_DIR.mkdir(parents=True, exist_ok=True)
LOG_DIR.mkdir(parents=True, exist_ok=True)

def read_env(path):
    out = {}
    if not path.is_file():
        return out
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        k, sep, v = line.strip().partition("=")
        if sep and k.strip() and not k.strip().startswith("#"):
            out[k.strip()] = v.strip().strip("\"'")
    return out

# Kunci yang TIDAK boleh diwarisi dari .env Oyyo (root repo / cwd): token bot dan
# saklar TTS. Dulu .env cwd menimpa .env bridge, sehingga Osso ikut polling bot
# Oyyo -> balasan "Agent Osso" + MP3 muncul di chat Oyyo.
_BRIDGE_ONLY_KEYS = ("TELEGRAM_BOT_TOKEN", "TTS_ENABLED", "TELEGRAM_POLL_SECONDS")
_OWN_ENV = read_env(BASE_DIR / ".env")
for _k, _v in _OWN_ENV.items():
    os.environ[_k] = _v
_cwd_env = Path.cwd() / ".env"
if _cwd_env.resolve() != (BASE_DIR / ".env").resolve():
    for _k, _v in read_env(_cwd_env).items():
        if _k not in _BRIDGE_ONLY_KEYS and _k not in os.environ:
            os.environ[_k] = _v
# Token Oyyo (hanya untuk dibandingkan, tidak pernah dicetak / dipakai).
_OYYO_TOKEN = ((os.environ.get("OYYO_TELEGRAM_BOT_TOKEN") or "").strip()
               or (read_env(BASE_DIR.parent / ".env").get("TELEGRAM_BOT_TOKEN") or "").strip())

HOST = os.environ.get("EBO_BRIDGE_HOST", "0.0.0.0")
PORT = int(os.environ.get("EBO_BRIDGE_PORT", "8100"))
OWNER_TELEGRAM_ID = ((os.environ.get("EBO_OWNER_TELEGRAM_ID") or "").strip()
                     or (os.environ.get("OWNER_TELEGRAM_IDS") or "").split(",")[0].strip())
# Token Osso: OSSO_TELEGRAM_BOT_TOKEN / EBO_TELEGRAM_BOT_TOKEN, atau TELEGRAM_BOT_TOKEN
# dari .env milik bridge sendiri. Tidak pernah dari .env Oyyo.
TELEGRAM_TOKEN = ((os.environ.get("OSSO_TELEGRAM_BOT_TOKEN") or "").strip()
                  or (os.environ.get("EBO_TELEGRAM_BOT_TOKEN") or "").strip()
                  or (_OWN_ENV.get("TELEGRAM_BOT_TOKEN") or "").strip())
TOKEN_CONFLICT = bool(TELEGRAM_TOKEN and _OYYO_TOKEN and TELEGRAM_TOKEN == _OYYO_TOKEN)
GROQ_API_KEY = (os.environ.get("GROQ_API_KEY") or "").strip()
GROQ_BASE_URL = os.environ.get("GROQ_BASE_URL", "https://api.groq.com/openai/v1").rstrip("/")
GROQ_LLM_MODEL = os.environ.get("GROQ_MODEL", "openai/gpt-oss-120b")
GROQ_STT_MODEL = os.environ.get("GROQ_STT_MODEL", "whisper-large-v3-turbo")
XAI_API_KEY = (os.environ.get("XAI_API_KEY") or os.environ.get("GROK_API_KEY") or "").strip()
XAI_BASE_URL = os.environ.get("XAI_BASE_URL", "https://api.x.ai/v1").rstrip("/")
XAI_MODEL = os.environ.get("XAI_MODEL", "grok-3-mini")
XAI_TIMEOUT = int(os.environ.get("XAI_TIMEOUT", "20"))
# NVIDIA mati kecuali ENABLE_NVIDIA=true (routing Owner: Haiku -> Groq -> Grok).
NVIDIA_API_KEY = ((os.environ.get("NVIDIA_API_KEY") or "").strip()
                  if os.environ.get("ENABLE_NVIDIA", "false").lower() == "true" else "")
NVIDIA_BASE_URL = os.environ.get("NVIDIA_BASE_URL", "https://integrate.api.nvidia.com/v1").rstrip("/")
NVIDIA_MODEL = os.environ.get("NVIDIA_MODEL", "qwen/qwen4-35b-a3b")
NVIDIA_TIMEOUT = int(os.environ.get("NVIDIA_TIMEOUT", "30"))
ANTHROPIC_API_KEY = (os.environ.get("ANTHROPIC_API_KEY") or "").strip()
ANTHROPIC_BASE_URL = os.environ.get("ANTHROPIC_BASE_URL", "https://api.anthropic.com").rstrip("/")
ANTHROPIC_MODEL = os.environ.get("ANTHROPIC_MODEL", "claude-haiku-4-5")
ANTHROPIC_TIMEOUT = int(os.environ.get("ANTHROPIC_TIMEOUT", "10"))
ALLOW_OLLAMA_FALLBACK = os.environ.get("ALLOW_OLLAMA_FALLBACK", "false").lower() in ("true", "1", "yes")
STB_HOST = os.environ.get("STB_HOST", "192.168.1.130")
STB_TAILSCALE_IP = os.environ.get("STB_TAILSCALE_IP", "100.92.127.27")
STB_METRICS_URL = (os.environ.get("STB_METRICS_URL") or "").strip()
STB_SSH_USER = os.environ.get("STB_SSH_USER", "root")
STB_SSH_PASSWORD = (os.environ.get("STB_SSH_PASSWORD") or "").strip()
EBO_PUBLIC_URL = (os.environ.get("EBO_PUBLIC_URL") or "").strip()  # URL publik bridge untuk audio_url
CORS_ORIGIN = os.environ.get("EBO_CORS_ORIGIN", "*")
TELEGRAM_POLL_SECONDS = int(os.environ.get("TELEGRAM_POLL_SECONDS", "3"))
TTS_ENABLED = os.environ.get("TTS_ENABLED", "false").lower() == "true"
TTS_VOICE = os.environ.get("TTS_VOICE", "id-ID-ArdiNeural")
TG_API = "https://api.telegram.org"

DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

# ---------------------------------------------------------------- state
EVENTS = []          # list of dict {id, time, status, message, audio_url}
EVENT_COUNTER = {"n": 0}
EVENT_LOCK = threading.Lock()
ACTIVITY = []        # recent activity strings
LAST_OFFSET = {"v": None}
RUNNING = {"v": True}

def log(msg):
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = "[{}] {}".format(ts, msg)
    print(line, flush=True)
    try:
        with open(LOG_DIR / "bridge.log", "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass

# ---------------------------------------------------------------- http helpers
def _http_get(url, headers=None, timeout=5):
    req = urllib.request.Request(url, headers=headers or {})
    with DIRECT_OPENER.open(req, timeout=timeout) as resp:
        return resp.read(), resp.getcode()

def _http_post_json(url, payload, headers=None, timeout=20):
    data = json.dumps(payload).encode("utf-8")
    h = {"Content-Type": "application/json"}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, data=data, headers=h, method="POST")
    with DIRECT_OPENER.open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8")), resp.getcode()

def tg_call(method, fields=None, files=None, timeout=30):
    if not TELEGRAM_TOKEN:
        return {"ok": False, "reason": "TELEGRAM_DISABLED"}
    url = "{}/bot{}/{}".format(TG_API, TELEGRAM_TOKEN, method)
    if files:
        # multipart
        import uuid as _u
        boundary = "----ebo" + _u.uuid4().hex
        chunks = []
        for k, v in (fields or {}).items():
            if v is None:
                continue
            chunks.append(("--" + boundary + "\r\n").encode())
            chunks.append(('Content-Disposition: form-data; name="{}"\r\n\r\n'.format(k)).encode())
            chunks.append(str(v).encode())
            chunks.append(b"\r\n")
        for k, p in (files or {}).items():
            target = Path(p)
            chunks.append(("--" + boundary + "\r\n").encode())
            chunks.append(('Content-Disposition: form-data; name="{}"; filename="{}"\r\n'.format(k, target.name)).encode())
            chunks.append(b"Content-Type: application/octet-stream\r\n\r\n")
            chunks.append(target.read_bytes())
            chunks.append(b"\r\n")
        chunks.append(("--" + boundary + "--\r\n").encode())
        body = b"".join(chunks)
        req = urllib.request.Request(url, data=body, headers={"Content-Type": "multipart/form-data; boundary=" + boundary})
    else:
        payload = urllib.parse.urlencode({k: v for k, v in (fields or {}).items() if v is not None}).encode()
        req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with DIRECT_OPENER.open(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            detail = e.read().decode("utf-8")[:200]
        except Exception:
            detail = ""
        return {"ok": False, "error": "HTTP_{}: {}".format(e.code, detail)}
    except Exception as e:
        return {"ok": False, "error": type(e).__name__}

def push_event(status, message, audio_url=None):
    with EVENT_LOCK:
        EVENT_COUNTER["n"] += 1
        ev = {
            "id": EVENT_COUNTER["n"],
            "time": datetime.now().strftime("%H:%M:%S"),
            "status": status,
            "message": (message or "")[:400],
            "audio_url": audio_url,
        }
        EVENTS.append(ev)
        if len(EVENTS) > 50:
            del EVENTS[: len(EVENTS) - 50]
        ACTIVITY.insert(0, "{} [{}] {}".format(ev["time"], status, (message or "")[:80]))
        if len(ACTIVITY) > 30:
            del ACTIVITY[30:]
    log("PUSH {} : {}".format(status, (message or "")[:80]))

# ---------------------------------------------------------------- STT
def transcribe_audio(path):
    if not GROQ_API_KEY:
        return {"ok": False, "reason": "GROQ_API_KEY_MISSING"}
    target = Path(path)
    if not target.exists():
        return {"ok": False, "reason": "FILE_MISSING"}
    # multipart
    boundary = "----ebo" + uuid.uuid4().hex
    chunks = []
    for k, v in {"model": GROQ_STT_MODEL, "response_format": "json", "temperature": "0"}.items():
        chunks.append(("--" + boundary + "\r\n").encode())
        chunks.append(('Content-Disposition: form-data; name="{}"\r\n\r\n'.format(k)).encode())
        chunks.append(str(v).encode())
        chunks.append(b"\r\n")
    chunks.append(("--" + boundary + "\r\n").encode())
    chunks.append(('Content-Disposition: form-data; name="file"; filename="{}"\r\n'.format(target.name)).encode())
    chunks.append(b"Content-Type: application/octet-stream\r\n\r\n")
    chunks.append(target.read_bytes())
    chunks.append(b"\r\n")
    chunks.append(("--" + boundary + "--\r\n").encode())
    body = b"".join(chunks)
    url = GROQ_BASE_URL + "/audio/transcriptions"
    req = urllib.request.Request(url, data=body, headers={
        "Authorization": "Bearer " + GROQ_API_KEY,
        "Content-Type": "multipart/form-data; boundary=" + boundary,
    })
    try:
        with DIRECT_OPENER.open(req, timeout=60) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        return {"ok": False, "reason": "STT_FAILED", "error": type(e).__name__}
    text = str((data or {}).get("text") or "").strip()
    if not text:
        return {"ok": False, "reason": "STT_EMPTY"}
    return {"ok": True, "text": text}

# ---------------------------------------------------------------- LLM (cascade: Haiku -> Groq -> Grok [-> NVIDIA opt-in] [-> Ollama opt-in])
def _llm_providers():
    provs = []
    if GROQ_API_KEY:
        provs.append(("Groq", GROQ_BASE_URL, GROQ_API_KEY, GROQ_LLM_MODEL, 30))
    if XAI_API_KEY:
        provs.append(("Grok", XAI_BASE_URL, XAI_API_KEY, XAI_MODEL, XAI_TIMEOUT))
    if NVIDIA_API_KEY:
        provs.append(("Nvidia", NVIDIA_BASE_URL, NVIDIA_API_KEY, NVIDIA_MODEL, NVIDIA_TIMEOUT))
    # Ollama lokal (tanpa auth) sebagai fallback terakhir, hanya jika diizinkan
    if ALLOW_OLLAMA_FALLBACK:
        provs.append(("Ollama", "http://127.0.0.1:11434/v1", "", "qwen2.5:1.5b", 30))
    return provs

def _anthropic_messages(user_text, context):
    if not ANTHROPIC_API_KEY:
        return None
    system = ("Kamu adalah Agent Osso, asisten pribadi Owner EBO Command Center. "
              "Jawab Bahasa Indonesia singkat (maks 4 baris), ramah, faktual. "
              "Gunakan konteks live yang diberikan; jangan mengarang data. "
              "Jika diminta status server, pakai data konteks.")
    compact = {
        "summary": context.get("summary"),
        "stb": context.get("stb_metrics"),
        "net": context.get("network_health"),
        "ts": context.get("tailscale"),
    }
    payload = {
        "model": ANTHROPIC_MODEL,
        "max_tokens": 200,
        "system": system,
        "messages": [{"role": "user", "content": "Konteks live:\n" + json.dumps(compact, ensure_ascii=False) + "\n\nPertanyaan/perintah: " + user_text}],
    }
    url = ANTHROPIC_BASE_URL.rstrip("/") + "/v1/messages"
    headers = {
        "Content-Type": "application/json",
        "x-api-key": ANTHROPIC_API_KEY,
        "anthropic-version": "2023-06-01",
    }
    data, _ = _http_post_json(url, payload, headers=headers, timeout=ANTHROPIC_TIMEOUT)
    blocks = data.get("content") or []
    texts = [str(b.get("text") or "") for b in blocks if isinstance(b, dict) and b.get("type") == "text"]
    out = "".join(texts).strip()
    return out or None

def ask_grok(user_text, context):
    # Tier 1: Claude Haiku (Anthropic Messages API)
    try:
        out = _anthropic_messages(user_text, context)
        if out:
            log("LLM OK via Anthropic ({})".format(ANTHROPIC_MODEL))
            return out
    except Exception as e:
        log("Anthropic error: {}".format(type(e).__name__))
    messages = [
        {"role": "system", "content": (
            "Kamu adalah Agent Osso, asisten pribadi Owner EBO Command Center. "
            "Jawab Bahasa Indonesia singkat (maks 4 baris), ramah, faktual. "
            "Gunakan konteks live yang diberikan; jangan mengarang data. "
            "Jika diminta status server, pakai data konteks."
        )},
        {"role": "user", "content": "Konteks live:\n" + json.dumps(context, ensure_ascii=False) + "\n\nPertanyaan/perintah: " + user_text},
    ]
    last_err = None
    for label, base_url, api_key, model, timeout in _llm_providers():
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = "Bearer " + api_key
        try:
            data, _ = _http_post_json(
                base_url.rstrip("/") + "/chat/completions",
                {"model": model, "messages": messages, "max_tokens": 300},
                headers=headers,
                timeout=timeout,
            )
            choices = data.get("choices") or []
            if not choices:
                continue
            out = str(((choices[0].get("message") or {}).get("content")) or "").strip()
            if out:
                log("LLM OK via {}".format(label))
                return out
        except Exception as e:
            last_err = type(e).__name__
            log("{} error: {}".format(label, type(e).__name__))
            continue
    if last_err:
        return "AI tidak terjangkau (terakhir: {}). Konteks: {}".format(last_err, context.get("summary", ""))
    return "AI belum dikonfigurasi. Konteks: " + context.get("summary", "")

# ---------------------------------------------------------------- TTS
def tts_generate(text):
    if not TTS_ENABLED:
        return None
    try:
        import edge_tts
    except Exception:
        log("edge_tts tidak tersedia, lewati TTS.")
        return None
    fname = "tts_{}.mp3".format(uuid.uuid4().hex[:8])
    out_path = AUDIO_DIR / fname
    try:
        async def _run():
            communicate = edge_tts.Communicate(text, TTS_VOICE)
            await communicate.save(str(out_path))
        asyncio.run(_run())
    except Exception as e:
        log("TTS gagal: {}".format(type(e).__name__))
        return None
    if not out_path.exists():
        return None
    return fname

def audio_url_for(fname):
    if not fname:
        return None
    base = EBO_PUBLIC_URL.rstrip("/") if EBO_PUBLIC_URL else "http://{}:{}".format(
        _local_ip(), PORT)
    return "{}/audio/{}".format(base, fname)

def _local_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"

# ---------------------------------------------------------------- metrics / health / tailscale
def stb_metrics():
    # 1) STB_METRICS_URL
    if STB_METRICS_URL:
        try:
            raw, _ = _http_get(STB_METRICS_URL, timeout=5)
            data = json.loads(raw.decode("utf-8"))
            return data
        except Exception as e:
            log("STB_METRICS_URL gagal: {}".format(type(e).__name__))
    # 2) SSH via paramiko
    if STB_SSH_PASSWORD:
        try:
            import paramiko
            client = paramiko.SSHClient()
            client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
            client.connect(STB_HOST, username=STB_SSH_USER, password=STB_SSH_PASSWORD,
                           timeout=5, look_for_keys=False, allow_agent=False)
            stdin, stdout, stderr = client.exec_command(
                "top -bn1 | grep -i 'cpu(s)' ; echo '---'; free -m | grep -i '^Mem:'")
            out = stdout.read().decode("utf-8", "replace")
            client.close()
            cpu = None
            ram_total = None
            ram_free = None
            for line in out.splitlines():
                low = line.lower()
                if "cpu(s)" in low:
                    # %Cpu(s):  1.2 us, ...
                    m = re.search(r"([\d.]+)\s*id", low)
                    if m:
                        try:
                            idle = float(m.group(1))
                            cpu = round(100.0 - idle, 1)
                        except ValueError:
                            pass
                if low.startswith("mem:"):
                    parts = line.split()
                    # Mem: total used free shared buff/cache available
                    if len(parts) >= 7:
                        try:
                            ram_total = float(parts[1]) / 1024.0
                            ram_free = float(parts[6]) / 1024.0
                        except ValueError:
                            pass
            return {
                "cpu_percent": cpu,
                "ram_total_gb": round(ram_total, 2) if ram_total is not None else None,
                "ram_free_gb": round(ram_free, 2) if ram_free is not None else None,
                "ram_used_percent": (round((1 - ram_free / ram_total) * 100, 1)
                                     if ram_total and ram_free is not None else None),
            }
        except Exception as e:
            log("SSH metrics gagal: {}".format(type(e).__name__))
    return {"cpu_percent": None, "ram_total_gb": None, "ram_free_gb": None, "ram_used_percent": None,
            "note": "set STB_SSH_PASSWORD atau STB_METRICS_URL"}

def network_health():
    items = []
    checks = [
        ("Pi-hole", STB_HOST, 8081, "/admin"),
        ("Uptime Kuma", STB_HOST, 3001, "/"),
        ("Portainer", STB_HOST, 9443, None),  # TCP only (self-signed cert)
        ("Vaultwarden", STB_HOST, 8082, "/"),
    ]
    # allow override via env simple: STB_PIHOLE_PORT etc not required
    for name, host, port, path in checks:
        status = "DOWN"
        try:
            if path is None:
                with socket.create_connection((host, port), timeout=2):
                    status = "UP"
            else:
                scheme = "https" if port in (9443, 443) else "http"
                url = "{}://{}:{}{}".format(scheme, host, port, path)
                try:
                    raw, code = _http_get(url, timeout=3)
                    status = "UP"
                except urllib.error.HTTPError as e:
                    # any HTTP response means service up
                    status = "UP"
                except Exception:
                    status = "DOWN"
        except Exception:
            status = "DOWN"
        items.append({"name": name, "status": status})
    return {"items": items}

def tailscale_status():
    # try tailscale CLI on bridge host (Mini PC)
    try:
        r = subprocess.run(["tailscale", "status"], capture_output=True, text=True, timeout=5)
        if r.returncode == 0:
            return {"status": "Connected"}
    except Exception:
        pass
    # fallback: TCP to STB tailnet IP
    try:
        with socket.create_connection((STB_TAILSCALE_IP, 80), timeout=2):
            return {"status": "Connected"}
    except Exception:
        return {"status": "Disconnected"}

# ---------------------------------------------------------------- telegram processing
def download_tg_file(file_id, dest):
    info = tg_call("getFile", {"file_id": file_id})
    if not info.get("ok"):
        return None
    fp = ((info.get("result") or {}).get("file_path"))
    if not fp:
        return None
    url = "https://api.telegram.org/file/bot{}/{}".format(TELEGRAM_TOKEN, fp)
    try:
        with DIRECT_OPENER.open(url, timeout=60) as resp:
            dest.write_bytes(resp.read())
        return dest
    except Exception as e:
        log("download gagal: {}".format(type(e).__name__))
        return None

def process_telegram_message(msg):
    chat_id = str((msg.get("chat") or {}).get("id", ""))
    if not OWNER_TELEGRAM_ID or chat_id != OWNER_TELEGRAM_ID:
        return
    # typing
    tg_call("sendChatAction", {"chat_id": chat_id, "action": "typing"})

    text = ""
    audio_path = None
    if msg.get("voice") or msg.get("audio"):
        obj = msg.get("voice") or msg.get("audio")
        fid = obj.get("file_id")
        if fid:
            dest = BASE_DIR / "tmp_{}.ogg".format(uuid.uuid4().hex[:6])
            dest.parent.mkdir(parents=True, exist_ok=True)
            audio_path = download_tg_file(fid, dest)
            if audio_path:
                stt = transcribe_audio(audio_path)
                if stt.get("ok"):
                    text = stt["text"]
                else:
                    tg_call("sendMessage", {"chat_id": chat_id, "text": "STT gagal: {}".format(stt.get("reason"))})
                    return
            else:
                tg_call("sendMessage", {"chat_id": chat_id, "text": "Gagal unduh voice note."})
                return
    else:
        text = (msg.get("text") or "").strip()

    if not text:
        return
    # Suara (MP3) hanya bila diminta: voice note masuk atau perintah /voice.
    want_voice = bool(audio_path)
    if text.lower().startswith("/voice"):
        want_voice = True
        text = text[len("/voice"):].strip()
        if not text:
            tg_call("sendMessage", {"chat_id": chat_id,
                                    "text": "Format: /voice <pertanyaan>"})
            return

    push_event("thinking", "Memproses: {}".format(text[:120]))

    context = {
        "stb_metrics": stb_metrics(),
        "network_health": network_health(),
        "tailscale": tailscale_status(),
        "summary": "EBO Command Center bridge",
    }
    reply = ask_grok(text, context)

    # TTS
    audio_url = None
    audio_fname = tts_generate(reply) if want_voice else None
    if audio_fname:
        audio_url = audio_url_for(audio_fname)

    # send to telegram
    tg_call("sendChatAction", {"chat_id": chat_id, "action": "typing"})
    tg_call("sendMessage", {"chat_id": chat_id, "text": reply})
    if audio_fname:
        tg_call("sendAudio", {"chat_id": chat_id}, {"audio": str(AUDIO_DIR / audio_fname)})

    push_event("speaking", reply, audio_url=audio_url)

def telegram_poll_loop():
    log("Telegram poll loop start. Owner ID: {}".format(OWNER_TELEGRAM_ID or "(unset)"))
    while RUNNING["v"]:
        try:
            fields = {"timeout": 20, "allowed_updates": '["message"]'}
            if LAST_OFFSET["v"]:
                fields["offset"] = LAST_OFFSET["v"]
            res = tg_call("getUpdates", fields, timeout=25)
            if "HTTP_409" in str(res.get("error") or ""):
                log("CONFLICT 409: ada poller lain memakai token bot yang sama. Cek PID!")
            if res.get("ok") and isinstance(res.get("result"), list):
                for upd in res["result"]:
                    LAST_OFFSET["v"] = upd.get("update_id", 0) + 1
                    msg = upd.get("message")
                    if msg:
                        try:
                            process_telegram_message(msg)
                        except Exception as e:
                            log("process error: {}".format(type(e).__name__))
        except Exception as e:
            log("poll error: {}".format(type(e).__name__))
        time.sleep(TELEGRAM_POLL_SECONDS)

# ---------------------------------------------------------------- http server (stdlib, ringan)
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", CORS_ORIGIN)
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-EBO-Token")

    def _json(self, code, obj):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self._cors()
        self.end_headers()
        self.wfile.write(data)

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.end_headers()

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/api/health":
            self._json(200, {"ok": True, "service": "ebo-bridge"})
            return
        if path == "/api/events":
            qs = urllib.parse.parse_qs(self.path.split("?", 1)[-1]) if "?" in self.path else {}
            since = 0
            try:
                since = int((qs.get("since") or ["0"])[0])
            except ValueError:
                since = 0
            with EVENT_LOCK:
                evs = [e for e in EVENTS if e["id"] > since]
                latest = EVENTS[-1]["id"] if EVENTS else 0
            self._json(200, {"events": evs, "latest_id": latest})
            return
        if path == "/api/stb/metrics":
            self._json(200, stb_metrics())
            return
        if path == "/api/network/health":
            self._json(200, network_health())
            return
        if path == "/api/tailscale":
            self._json(200, tailscale_status())
            return
        if path == "/api/activity":
            self._json(200, {"items": ACTIVITY[:30]})
            return
        if path.startswith("/audio/"):
            name = path[len("/audio/"):]
            name = os.path.basename(name)
            target = AUDIO_DIR / name
            if target.exists() and target.is_file():
                data = target.read_bytes()
                ctype = "audio/mpeg"
                if name.endswith(".ogg"):
                    ctype = "audio/ogg"
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self._cors()
                self.end_headers()
                self.wfile.write(data)
                return
            self._json(404, {"error": "not found"})
            return
        # push test endpoint via GET not allowed; handle POST separately
        self._json(404, {"error": "not found"})

    def do_POST(self):
        try:
            self._do_post()
        except Exception as e:
            log("do_POST error: {} {}".format(type(e).__name__, e))
            try:
                self._json(500, {"error": type(e).__name__})
            except Exception:
                pass

    def _post_allowed(self):
        """POST (/api/push, /api/test) hanya dari Mini PC sendiri, atau dengan
        header X-EBO-Token = EBO_BRIDGE_API_TOKEN. Mencegah orang di LAN memicu
        panggilan AI berbayar. GET (dipakai TV) tetap terbuka."""
        client_ip = (self.client_address or ("",))[0]
        if client_ip in ("127.0.0.1", "::1"):
            return True
        expected = (os.environ.get("EBO_BRIDGE_API_TOKEN") or "").strip()
        given = (self.headers.get("X-EBO-Token") or "").strip()
        if expected and given:
            import hmac
            return hmac.compare_digest(expected, given)
        return False

    def _do_post(self):
        path = self.path.split("?", 1)[0]
        if not self._post_allowed():
            self._json(403, {"error": "forbidden"})
            return
        length = int(self.headers.get("Content-Length", "0") or "0")
        raw = self.rfile.read(length) if length > 0 else b""
        try:
            body = json.loads(raw.decode("utf-8")) if raw else {}
        except Exception:
            body = {}
        if path == "/api/push":
            status = body.get("status", "speaking")
            message = body.get("message", "")
            audio_url = body.get("audio_url")
            push_event(status, message, audio_url=audio_url)
            self._json(200, {"ok": True})
            return
        if path == "/api/test":
            # simulate one voice command text locally
            text = body.get("text", "")
            if not text:
                self._json(400, {"error": "text required"})
                return
            push_event("thinking", "Memproses: {}".format(text[:120]))
            context = {"stb_metrics": stb_metrics(), "network_health": network_health(),
                       "tailscale": tailscale_status()}
            reply = ask_grok(text, context)
            push_event("speaking", reply)
            self._json(200, {"reply": reply})
            return
        self._json(404, {"error": "not found"})

    def log_message(self, fmt, *args):
        # quiet
        pass

LOCK_PATH = LOG_DIR / "osso_bridge.lock"


def _pid_alive(pid):
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        code = ctypes.c_ulong()
        ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(handle)
        return code.value == 259
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def acquire_single_instance():
    """Hanya 1 bridge Osso. Lock berisi PID; lock basi diambil alih."""
    for _ in range(2):
        try:
            fd = os.open(str(LOCK_PATH), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                other = int(LOCK_PATH.read_text(encoding="utf-8").strip() or "0")
            except (OSError, ValueError):
                other = 0
            if other and other != os.getpid() and _pid_alive(other):
                log("Bridge Osso lain masih aktif (PID {}). Instance ini berhenti.".format(other))
                return False
            try:
                LOCK_PATH.unlink()
            except OSError:
                return False
            continue
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(str(os.getpid()))
        import atexit

        def _release():
            try:
                if LOCK_PATH.read_text(encoding="utf-8").strip() == str(os.getpid()):
                    LOCK_PATH.unlink()
            except OSError:
                pass
        atexit.register(_release)
        return True
    return False


def main():
    if not acquire_single_instance():
        return
    log("EBO Bridge starting on {}:{} (PID {})".format(HOST, PORT, os.getpid()))
    log("Owner Telegram ID: {}".format(OWNER_TELEGRAM_ID or "(unset)"))
    log("Telegram token: {}".format("set" if TELEGRAM_TOKEN else "MISSING"))
    log("Anthropic (Haiku) key: {}".format("set" if ANTHROPIC_API_KEY else "MISSING"))
    log("Grok (xAI) key: {}".format("set" if XAI_API_KEY else "MISSING (fallback Groq)"))
    log("Groq STT key: {}".format("set" if GROQ_API_KEY else "MISSING"))
    provs = (["Anthropic"] if ANTHROPIC_API_KEY else []) + [p[0] for p in _llm_providers()]
    log("LLM cascade: {}".format(" -> ".join(provs)))
    log("TTS: {}".format("hanya voice note / perintah /voice" if TTS_ENABLED else "disabled"))

    # Bind port dulu: instance kedua gagal di sini SEBELUM ikut polling Telegram.
    httpd = ThreadingHTTPServer((HOST, PORT), Handler)

    # start telegram poller thread
    if TOKEN_CONFLICT:
        log("TOKEN_CONFLICT: token Osso sama dengan token Oyyo. Poller Osso TIDAK dijalankan "
            "(isi OSSO_TELEGRAM_BOT_TOKEN di agent_osso_bridge/.env dengan token bot Osso).")
    elif TELEGRAM_TOKEN and OWNER_TELEGRAM_ID:
        t = threading.Thread(target=telegram_poll_loop, daemon=True)
        t.start()
    else:
        log("Telegram poller tidak dijalankan (token/owner id kosong).")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        RUNNING["v"] = False
        httpd.shutdown()

if __name__ == "__main__":
    main()
