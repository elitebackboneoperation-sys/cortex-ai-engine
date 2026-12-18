"""Handler internal: proses voice_command dan tulis balasan ke logs/osso_voice.log."""
import json
import os
import re
import urllib.error
import urllib.request

from core.logging_utils import write_log, LOGS_DIR

GROQ_API_KEY = os.getenv("GROQ_API_KEY", "").strip()
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_MODEL = "qwen/qwen3.8-27b"

OLLAMA_URL = "http://127.0.0.1:11434/api/generate"
OLLAMA_MODEL = "qwen2.5:1.5b"

SYSTEM_PROMPT = (
    "Kamu adalah Agent Osso, asisten AI pribadi milik Ebo. "
    "Jawab dalam Bahasa Indonesia yang santai, cerdas, langsung ke inti, "
    "dan ringkas (maksimal 2-3 kalimat pendek agar enak didengarkan lewat suara). "
    "Jangan pernah menyebut 'sebagai AI', jangan memakai format Markdown "
    "(tanpa tanda bintang, pagar, atau bullet list), dan sapa pengguna sebagai Ebo jika relevan."
)

MAX_REPLY_CHARS = 350


def _clean_text(text: str) -> str:
    text = text.replace("*", "").replace("#", "").replace("`", "")
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > MAX_REPLY_CHARS:
        text = text[:MAX_REPLY_CHARS].rsplit(" ", 1)[0].rstrip(".,;: ") + "."
    return text


def _groq_generate(text: str) -> tuple[str, str] | None:
    if not GROQ_API_KEY:
        return None
    payload = {
        "model": GROQ_MODEL,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": text},
        ],
        "max_tokens": 120,
        "temperature": 0.6,
        "reasoning_effort": "none",
    }
    try:
        req = urllib.request.Request(
            GROQ_URL,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {GROQ_API_KEY}",
                "User-Agent": "python-urllib/3.11",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        reply = (data["choices"][0]["message"].get("content") or "").strip()
        if not reply:
            return None
        return _clean_text(reply), f"online_groq_qwen3.8"
    except Exception:
        return None


def _ollama_generate(text: str) -> tuple[str, str]:
    payload = {
        "model": OLLAMA_MODEL,
        "prompt": f"{SYSTEM_PROMPT}\n\nPertanyaan Ebo: {text}",
        "stream": False,
    }
    try:
        req = urllib.request.Request(
            OLLAMA_URL,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        reply = (data.get("response") or "").strip()
        if not reply:
            reply = "Maaf, saya tidak bisa menjawab saat ini."
        return _clean_text(reply), f"ollama/{OLLAMA_MODEL}"
    except Exception:
        return "Maaf, layanan AI lokal tidak tersedia.", "fallback_offline_ollama"


def process_voice_command(entry: dict) -> str:
    event_id = entry.get("event_id")
    if not event_id:
        raise ValueError("event_id kosong")
    text = entry.get("text") or entry.get("command") or ""

    result = _groq_generate(text)
    if result is None:
        reply, route = _ollama_generate(text)
    else:
        reply, route = result

    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    record = {
        "event_id": event_id,
        "reply": reply,
        "ai_route": route,
        "status": "done",
    }
    with (LOGS_DIR / "osso_voice.log").open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
    write_log("action_worker", {"event_id": event_id, "status": "EXECUTED", "action": "process_voice_command"})
    return "EXECUTED"