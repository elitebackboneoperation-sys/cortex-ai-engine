"""Handler internal: record_internal_notice dan forward_to_osso (hybrid AI router).

forward_to_osso:
- Filter keamanan: tolak jika user != 'Ebo' atau voice_lock.score < MIN_VOICE_SCORE.
- Idempoten: event_id dari payload, atau fallback hash(timestamp + text).
- Estafet AI 3 lapis:
  - Prefix privasi ("mode lokal"/"mode offline"/"offline") -> paksa Ollama lokal.
  - Cloud (jika ALLOW_CLOUD_AI=true dan GROQ_API_KEY terisi): Groq qwen/qwen3.8-27b (8s),
    lalu openai/gpt-oss-20b (8s) jika gagal/429.
- Fallback akhir: Ollama lokal qwen2.5:1.5b.
"""
import hashlib
import json
import os
import urllib.error
import urllib.request
from pathlib import Path

import core.logging_utils as lu
from core import cctv_control
from core.logging_utils import write_log

LOG_NAME = "internal_notices"
OSO_LOG_NAME = "osso_voice"
OLLAMA_URL = "http://127.0.0.1:11434/api/chat"
OSSO_SYSTEM_PROMPT = (
    "Kamu adalah Agent Osso, asisten pribadi Ebo. Selalu jawab dalam Bahasa Indonesia "
    "yang jelas, ringkas, natural, dan langsung ke inti. Jangan mencampur bahasa asing "
    "kecuali istilah teknis yang diperlukan."
)
OLLAMA_MODEL = "qwen2.5:1.5b"
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_MODEL_PRIMARY = "openai/gpt-oss-20b"
GROQ_MODEL_FALLBACK = "qwen/qwen3.8-27b"
CLOUD_TIMEOUT = 6
CLOUD_MAX_TOKENS = 120
# Cloudflare (Groq) blokir User-Agent default Python-urllib (error 1010).
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
OLLAMA_NUM_PREDICT = 100
OLLAMA_KEEP_ALIVE = "30m"
OLLAMA_TIMEOUT = 30
MIN_VOICE_SCORE = 0.25
OFFLINE_PREFIXES = ("mode lokal", "mode offline", "offline")
GO2RTC_STREAMS_URL = "http://127.0.0.1:1984/api/streams"
CCTV_KEYWORDS = ("cctv", "kamera", "camera", "stream")


def _project_dir() -> Path:
    return Path(__file__).resolve().parent.parent


def _load_project_env() -> None:
    env_path = _project_dir() / ".env"
    if not env_path.exists():
        return
    try:
        for line in env_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = value
    except OSError:
        pass


_load_project_env()

_LOCAL_NO_PROXY = ("localhost", "127.0.0.1", "100.108.104.80")


def _ensure_no_proxy() -> None:
    for var in ("NO_PROXY", "no_proxy"):
        existing = [x.strip() for x in os.environ.get(var, "").split(",") if x.strip()]
        for host in _LOCAL_NO_PROXY:
            if host not in existing:
                existing.append(host)
        os.environ[var] = ",".join(existing)


_ensure_no_proxy()
_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _notices_file():
    return lu.LOGS_DIR / f"{LOG_NAME}.log"


def _osso_file():
    return lu.LOGS_DIR / f"{OSO_LOG_NAME}.log"


def already_recorded(event_id: str) -> bool:
    path = _notices_file()
    if not path.exists():
        return False
    for ln in path.read_text(encoding="utf-8").splitlines():
        if not ln.strip():
            continue
        try:
            if json.loads(ln).get("event_id") == event_id:
                return True
        except json.JSONDecodeError:
            continue
    return False


def _already_forwarded(event_id: str) -> bool:
    path = _osso_file()
    if not path.exists():
        return False
    for ln in path.read_text(encoding="utf-8").splitlines():
        if not ln.strip():
            continue
        try:
            obj = json.loads(ln)
        except json.JSONDecodeError:
            continue
        if obj.get("event_id") == event_id and obj.get("status") in ("FORWARDED", "RECORDED"):
            return True
    return False


def record_internal_notice(entry: dict) -> str:
    """Kembalikan 'RECORDED' atau 'ALREADY_DONE'. Melempar ValueError jika event_id kosong."""
    event_id = entry.get("event_id")
    if not event_id:
        raise ValueError("event_id kosong")
    if already_recorded(event_id):
        return "ALREADY_DONE"
    write_log(LOG_NAME, {
        "event_id": event_id,
        "camera_id": entry.get("camera_id"),
        "event": entry.get("event"),
        "note": "ringkasan internal: event tercatat",
        "recorded_by": "record_internal_notice",
    })
    return "RECORDED"


def _strip_offline_prefix(text: str) -> tuple[str, bool]:
    s = (text or "").strip()
    low = s.lower()
    for prefix in OFFLINE_PREFIXES:
        if low.startswith(prefix):
            remainder = s[len(prefix):].lstrip(" \t,;:-")
            return (remainder if remainder else s), True
    return s, False


def _is_cctv_query(text: str) -> bool:
    low = (text or "").lower()
    return any(k in low for k in CCTV_KEYWORDS)


def _fetch_cctv_status(timeout: int = 3) -> str:
    """Ambil status live go2rtc. Kembalikan ringkasan singkat atau string kosong."""
    try:
        req = urllib.request.Request(GO2RTC_STREAMS_URL, headers={"User-Agent": USER_AGENT})
        with _DIRECT_OPENER.open(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return ""
    if not isinstance(data, dict) or not data:
        return "tidak ada stream terdaftar"
    parts = []
    for name, info in data.items():
        info = info or {}
        producers = info.get("producers") or []
        consumers = info.get("consumers") or []
        status = "aktif" if producers else "mati"
        parts.append(f"{name} {status} ({len(producers)} producer, {len(consumers)} consumer)")
    return "; ".join(parts)


def _call_ollama(text: str, timeout: int = OLLAMA_TIMEOUT) -> str:
    messages = [
        {"role": "system", "content": OSSO_SYSTEM_PROMPT},
        {"role": "user", "content": text},
    ]
    payload = {
        "model": OLLAMA_MODEL,
        "messages": messages,
        "stream": False,
        "keep_alive": OLLAMA_KEEP_ALIVE,
        "options": {"num_predict": OLLAMA_NUM_PREDICT, "temperature": 0.4},
    }
    req = urllib.request.Request(
        OLLAMA_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
    )
    with _DIRECT_OPENER.open(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    message = data.get("message") or {}
    return message.get("content", "") or ""


def _call_groq(model: str, text: str, api_key: str, timeout: int = CLOUD_TIMEOUT) -> str:
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": OSSO_SYSTEM_PROMPT},
            {"role": "user", "content": text},
        ],
        "max_tokens": CLOUD_MAX_TOKENS,
    }
    # gpt-oss memakai token untuk reasoning; batasi agar jawaban tidak kosong.
    if model.startswith("openai/gpt-oss"):
        payload["reasoning_effort"] = "low"
    req = urllib.request.Request(
        GROQ_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        },
    )
    with _DIRECT_OPENER.open(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    choices = data.get("choices") or []
    if not choices:
        raise ValueError("groq_empty_choices")
    message = choices[0].get("message") or {}
    return message.get("content", "") or ""


def forward_to_osso(entry: dict) -> str:
    """Teruskan perintah suara Ebo ke AI router hybrid (Groq -> Ollama fallback).

- Filter keamanan lapis kedua: tolak jika user != 'Ebo' atau voice_lock.score < MIN_VOICE_SCORE.
- Idempoten: event_id dari payload, atau fallback hash(timestamp + text).
- Router: forced offline prefix, cloud Groq 2 model, fallback Ollama lokal.
    Kembalikan 'REJECTED', 'ALREADY_DONE', 'RECORDED', atau lempar exception pada kegagalan.
    """
    user = entry.get("user")
    voice_lock = entry.get("voice_lock")
    score = 0.0
    if isinstance(voice_lock, dict):
        try:
            score = float(voice_lock.get("score", 0))
        except (TypeError, ValueError):
            score = 0.0

    event_id = entry.get("event_id")
    if not event_id:
        event_id = hashlib.sha256(
            f"{entry.get('timestamp', '')}|{entry.get('text', '')}".encode("utf-8")
        ).hexdigest()[:16]

    if user != "Ebo" or score < MIN_VOICE_SCORE:
        write_log(OSO_LOG_NAME, {
            "event_id": event_id,
            "status": "REJECTED_SECURITY",
            "reason": "user_or_score",
            "user": user,
            "voice_score": score,
            "min_score": MIN_VOICE_SCORE,
        })
        return "REJECTED"

    if _already_forwarded(event_id):
        return "ALREADY_DONE"

    original_text = entry.get("text", "") or ""
    text, forced_offline = _strip_offline_prefix(original_text)

    # Perintah jadwal privasi CCTV ditangani lokal, tanpa model AI.
    control = cctv_control.handle_text(text)
    if control:
        write_log(OSO_LOG_NAME, {
            "event_id": event_id,
            "user": user,
            "source": entry.get("source"),
            "text": text,
            "original_text": original_text,
            "voice_score": score,
            "timestamp": entry.get("timestamp"),
            "ai_route": "cctv_control",
            "ai_model": "local",
            "reply": control.get("reply"),
            "status": "FORWARDED",
        })
        return "RECORDED"

    ai_text = text
    if _is_cctv_query(text):
        status = _fetch_cctv_status()
        if status:
            ai_text = (
                f"Status CCTV live saat ini: {status}. "
                f"Jawab pertanyaan ini dengan ringkas, maksimal 2-3 kalimat, tanpa Markdown: {text}"
            )

    api_key = os.environ.get("GROQ_API_KEY", "").strip()
    allow_cloud = os.environ.get("ALLOW_CLOUD_AI", "").strip().lower() == "true"
    cloud_enabled = allow_cloud and bool(api_key)

    ai_route = None
    ai_model = None
    reply = None
    error_info = None

    if forced_offline:
        ai_route = "forced_offline_ollama"
        ai_model = OLLAMA_MODEL
        try:
            reply = _call_ollama(ai_text, timeout=OLLAMA_TIMEOUT)
        except Exception as exc:
            write_log(OSO_LOG_NAME, {
                "event_id": event_id,
                "status": "FAILED",
                "ai_route": ai_route,
                "ai_model": ai_model,
                "error": type(exc).__name__,
                "text": text,
            })
            raise
    elif cloud_enabled:
        # Lapis 1
        try:
            reply = _call_groq(GROQ_MODEL_PRIMARY, ai_text, api_key, timeout=CLOUD_TIMEOUT)
            ai_route = "online_groq_gpt_oss_20b"
            ai_model = GROQ_MODEL_PRIMARY
        except Exception as exc:
            code = getattr(exc, "code", None)
            error_info = f"{type(exc).__name__}:{code}" if code else type(exc).__name__
            # Lapis 2
            try:
                reply = _call_groq(GROQ_MODEL_FALLBACK, ai_text, api_key, timeout=CLOUD_TIMEOUT)
                ai_route = "online_groq_qwen3.8"
                ai_model = GROQ_MODEL_FALLBACK
            except Exception as exc2:
                code2 = getattr(exc2, "code", None)
                error_info = f"{type(exc2).__name__}:{code2}" if code2 else type(exc2).__name__
                # Lapis 3: failover otomatis ke Ollama lokal (403/429/timeout)
                ai_route = "fallback_offline_ollama"
                ai_model = OLLAMA_MODEL
                try:
                    reply = _call_ollama(ai_text, timeout=OLLAMA_TIMEOUT)
                    if reply:
                        reply = "[Info: beralih ke otak Ollama lokal] " + reply
                except Exception as exc3:
                    write_log(OSO_LOG_NAME, {
                        "event_id": event_id,
                        "status": "FAILED",
                        "ai_route": ai_route,
                        "ai_model": ai_model,
                        "cloud_error": error_info,
                        "error": type(exc3).__name__,
                        "text": text,
                    })
                    raise
    else:
        ai_route = "fallback_offline_ollama"
        ai_model = OLLAMA_MODEL
        try:
            reply = _call_ollama(ai_text, timeout=OLLAMA_TIMEOUT)
        except Exception as exc:
            write_log(OSO_LOG_NAME, {
                "event_id": event_id,
                "status": "FAILED",
                "ai_route": ai_route,
                "ai_model": ai_model,
                "error": type(exc).__name__,
                "text": text,
            })
            raise

    write_log(OSO_LOG_NAME, {
        "event_id": event_id,
        "camera_id": entry.get("camera_id"),
        "event": entry.get("event"),
        "user": user,
        "source": entry.get("source"),
        "text": text,
        "original_text": original_text,
        "voice_score": score,
        "timestamp": entry.get("timestamp"),
        "ai_route": ai_route,
        "ai_model": ai_model,
        "reply": reply,
        "status": "FORWARDED",
    })
    return "RECORDED"
