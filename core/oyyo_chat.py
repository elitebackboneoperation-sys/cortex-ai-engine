"""Chat interaktif Agent Oyyo (Living Interactive Agent).

Satu giliran chat:
1. Tolak kanal di luar jalur internal (isolasi kanal: Slot 3 klien dilarang).
2. Klasifikasi intent: `status_query`, `chat`, atau `action_request`.
3. Aksi berdampak (`action_request`) tidak pernah dijalankan langsung:
   `core.guard.decide()` dipanggil dan permintaan masuk antrean
   `pending_approval` dengan status `awaiting_approval`.
4. Selain itu: susun prompt = persona `agents/agent-oyyo.md` + telemetri live
   (core.oyyo_telemetry) + memori 10 turn (core.session_memory).
5. Model (bila `ALLOW_CLOUD_AI=true`):
   - Owner : Claude Haiku API -> Groq -> xAI Grok.
   - Klien : Groq -> xAI Grok (Haiku diblokir, lihat core/qa_quota_guard.py).
   Gemini / NVIDIA mati kecuali `ENABLE_GEMINI=true` / `ENABLE_NVIDIA=true`.
   Ollama lokal `qwen2.5:1.5b` terkunci (`ALLOW_OLLAMA_FALLBACK` default false).
   Bila semua gagal, balasan template dari telemetri (tanpa mengarang data).
6. Rekam turn ke memori sesi dan tulis log standar dengan MODE.

Modul ini tidak mengeksekusi aksi perangkat dan tidak mengirim WhatsApp;
pengiriman diserahkan ke pemanggil (WA MCP Slot 2 / API lokal).
"""

import argparse
import datetime
import json
import os
import urllib.request
from pathlib import Path
try:
    from zoneinfo import ZoneInfo
    WITA = ZoneInfo("Asia/Makassar")
except Exception:  # noqa: BLE001
    WITA = datetime.timezone(datetime.timedelta(hours=8))

import re

from core import guard, oyyo_telemetry, qa_quota_guard, session_memory
from core.agent_adapter import AgentBridge
from core.log_format import clean, write_status

BASE_DIR = Path(__file__).resolve().parent.parent
PERSONA_PATH = BASE_DIR / "agents" / "agent-oyyo.md"
OWNER_PERSONA_PATH = BASE_DIR / "agents" / "agent-oyyo-owner.md"

AGENT = "oyyo"
SKILL = "skill-oyyo-interactive"
MODE_INTERACTIVE = "INTERACTIVE"
MODE_AWAITING = "AWAITING_APPROVAL"

OLLAMA_URL = "http://127.0.0.1:11434/api/chat"
OLLAMA_MODEL = "qwen2.5:1.5b"
# Jawaban 3-5 baris saja: lebih cepat di CPU Mini PC dan lebih rapi di Telegram.
OLLAMA_NUM_PREDICT = 220
# Model 1.5B di CPU Mini PC lambat: prompt besar + 120 token bisa 60-120 detik.
# 150 detik = batas aman sebelum dianggap gagal dan pindah ke cloud/template.
OLLAMA_TIMEOUT = 12
CLOUD_URL = "https://api.groq.com/openai/v1/chat/completions"
XAI_BASE_URL = "https://api.x.ai/v1"
XAI_MODEL = "grok-3-mini"
NVIDIA_BASE_URL = "https://integrate.api.nvidia.com/v1"
NVIDIA_MODEL = "meta/llama-3.3-70b-instruct"
ONLINE_TIMEOUT = 8
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
GEMINI_MODEL = "gemini-2.0-flash"
OPENROUTER_MODEL = "meta-llama/llama-3.3-70b-instruct:free"
CLOUD_MODEL = "openai/gpt-oss-120b"
OWNER_CLOUD_MODEL = "openai/gpt-oss-120b"
OWNER_CLOUD_FALLBACK_MODEL = "llama-3.3-70b-versatile"
CLIENT_CLOUD_MODEL = "llama-3.1-8b-instant"
CLOUD_TIMEOUT = 8
CLOUD_MAX_TOKENS = 400
ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
ANTHROPIC_VERSION = "2023-06-01"
ANTHROPIC_MODEL = "claude-haiku-4-5"
ANTHROPIC_TIMEOUT = 10
ANTHROPIC_MAX_TOKENS = 400
OWNER_ANTHROPIC_MAX_TOKENS = 1200
OWNER_CLOUD_MAX_TOKENS = 1200
OWNER_MAX_TURNS = 20
OWNER_MAX_CONTEXT_CHARS = 1200
OWNER_CLOUD_MODELS = ["openai/gpt-oss-120b", "llama-3.3-70b-versatile"]
CLIENT_CLOUD_MODELS = ["llama-3.1-8b-instant"]
USER_AGENT = "CortexCam-Oyyo/1.0"
_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

# Jalur internal saja: WA Slot 2 (MCP) dan API lokal.
ALLOWED_CHANNELS = frozenset({
    "agent_kerja", "internal_ops", "local_api", "whatsapp_mcp",
    "telegram_owner", "telegram_client",
})
# Kanal yang selalu ditolak: jalur WhatsApp resmi klien (Slot 3) milik Agent Bell.
BLOCKED_CHANNELS = ("klien_api_resmi", "official_api", "bell_api", "whatsapp_client")

# Urutan cek: aksi lebih dulu supaya tidak pernah salah dibaca sebagai chat.
ACTION_WORDS = (
    "restart", "reboot", "matikan", "nyalakan", "hidupkan", "kill",
    "klip", "clip", "rekam", "simpan video", "hapus",
    "jadwal", "jadwalkan", "nonaktifkan", "aktifkan", "toggle",
    "kirim", "alert", "notifikasi ke", "teruskan", "ganti", "ubah",
    "zoom", "putar", "patroli", "sleep", "pause",
)
STATUS_WORDS = (
    "status", "cek", "kondisi", "sehat", "health", "log", "error", "masalah",
    "kenapa", "kok", "mati", "hidup", "stream", "rtsp", "kamera", "cctv",
    "sinyal", "uptime", "koneksi", "jaringan", "cpu", "ram", "disk",
)

WA_MAX_LINES = 5
PERSONA_MAX_CHARS = 900
OWNER_PERSONA_MAX_CHARS = 900
IDENTITY_RULES = (
    "IDENTITAS TETAP: Kamu adalah Agent Oyyo. Kamu BUKAN Agent Osso, Bell, Gina, "
    "Paula, Hydro, atau Buffy; mereka agen lain di tim EBO. Jangan pernah menyebut "
    "dirimu Agent Osso walau riwayat atau konteks menyebut nama itu. Jangan menyusun "
    "Laporan Pagi/Siang/Malam atau template laporan kecuali Owner memintanya; laporan "
    "terjadwal dikirim oleh penjadwal, bukan oleh chat."
)
SYSTEM_RULES = (
    "Jawab Bahasa Indonesia yang hangat, sigap, ekspresif seperti rekan dekat, tidak "
    "kaku seperti robot, maksimal 6 baris. DILARANG memakai Markdown, **, ###, "
    "tabel pipa, atau zona waktu WIB; pakai WITA (Asia/Makassar). Sesekali pakai sapaan "
    "akrab seperti Siap Bosku, Siap Om, atau Siap Komandan. Pakai HANYA fakta di "
    "KONTEKS LIVE dan riwayat percakapan. Jangan mengarang angka. Jangan mengaku "
    "sudah menjalankan aksi. Jelaskan kondisi kamera, api, dan kenaikan air / potensi "
    "banjir dengan jelas bila ditanya. Tutup dengan saran praktis dan 1 ajakan bantuan "
    "yang ramah, misalnya menawarkan cek rekaman area tertentu. Bila Owner bertanya "
    "tentang pesan sebelumnya, jawab dari riwayat, jangan bilang lupa."
)
OWNER_SYSTEM_RULES = (
    "Kamu adalah partner berpikir penuh untuk Owner. Jawab Bahasa Indonesia natural, "
    "ramah, suportif, dan solutif. Boleh memberi pendapat, alternatif, dan kritik "
    "konstruktif. DILARANG memakai Markdown, **, ###, tabel pipa, atau zona waktu WIB; "
    "selalu pakai WITA (Asia/Makassar) sesuai WAKTU REALTIME. Gunakan fakta dari KONTEKS LIVE dan riwayat; jangan mengarang data. "
    "Jika KONTEKS PENCARIAN/TAUTAN TERVERIFIKASI tersedia, tampilkan link terverifikasi "
    "darinya secara langsung; jangan mengarang URL dan jangan membuat tugas Buffy untuk "
    "permintaan link. Jika diminta perubahan sistem, analisis dulu lalu catat tugas ke "
    "jembatan Buffy. Jangan mengaku sudah menjalankan aksi perangkat. Sebutkan model AI "
    "yang dipakai bila ditanya."
)


def _now() -> datetime.datetime:
    return datetime.datetime.now()


PERSONA_FALLBACK = (
    "Kamu Agent Oyyo, rekan dekat Operator CCTV CortexCam untuk Owner. Hangat, sigap, "
    "ekspresif, akrab, ringkas, dan sadar waktu."
)


ROUTE_LABELS = {
    "anthropic_haiku": "Claude Haiku (Anthropic API)",
    "groq": "Groq",
    "xai_grok": "xAI Grok",
    "ollama_local": "Ollama lokal",
}


def with_model_fact(messages: list[dict], label: str) -> list[dict]:
    """Salinan messages dengan fakta model yang SEDANG dipakai di system prompt,
    supaya model tidak mengarang nama dirinya (mis. "Claude 3.5 Sonnet")."""
    fact = ("MODEL AI AKTIF (fakta dari sistem, sebut persis ini bila ditanya, jangan "
            "menebak versi lain): " + str(label))
    out = [dict(m) for m in (messages or [])]
    if out and out[0].get("role") == "system":
        out[0]["content"] = str(out[0].get("content") or "") + "\n\n" + fact
    else:
        out.insert(0, {"role": "system", "content": fact})
    return out


def _is_report_line(line: str) -> bool:
    low = str(line or "").lower()
    return "laporan terjadwal" in low or "pantun" in low


_OSSO_CLAIM_RE = re.compile(
    r"\b(saya|aku|ini|i am|i'm|namaku|nama saya)\s+(adalah\s+)?agent\s+osso\b",
    re.IGNORECASE)


def fix_identity(text: str) -> str:
    """Koreksi balasan yang mengaku Agent Osso menjadi Agent Oyyo."""
    return _OSSO_CLAIM_RE.sub(
        lambda m: m.group(1) + (" adalah" if m.group(2) else "") + " Agent Oyyo",
        str(text or ""))


def is_poisoned_turn(turn: dict) -> bool:
    """Giliran assistant lama yang mengaku Osso atau berisi template laporan."""
    if (turn or {}).get("role") != "assistant":
        return False
    body = str((turn or {}).get("text") or "")
    if _OSSO_CLAIM_RE.search(body):
        return True
    low = body.lower()
    return "morning report" in low or ("laporan pagi" in low and "pantun" in low)


def load_persona(path: Path | None = None, max_chars: int = PERSONA_MAX_CHARS) -> str:
    """Ambil bagian 'Persona & Gaya Komunikasi' dari agents/agent-oyyo.md.

    Model 1.5B mudah terganggu prompt panjang, jadi hanya bagian gaya yang
    dikirim, bukan seluruh berkas.
    """
    target = Path(path) if path else PERSONA_PATH
    try:
        text = target.read_text(encoding="utf-8")
    except OSError:
        return PERSONA_FALLBACK
    marker = "## Persona & Gaya Komunikasi"
    if marker in text:
        section = text.split(marker, 1)[1]
        section = section.split("\n## ", 1)[0]
        body = " ".join(line.strip("- ")
                        for line in section.splitlines()
                        if line.strip().startswith("-") and not _is_report_line(line))
        if body:
            return f"Kamu Agent Oyyo, operator lapangan CCTV CortexCam. {body}"[:max_chars]
    return (text[:max_chars] or PERSONA_FALLBACK).strip()



def load_owner_persona(path: Path | None = None, max_chars: int = OWNER_PERSONA_MAX_CHARS) -> str:
    """Ambil bagian 'Persona & Gaya Komunikasi' dari agents/agent-oyyo-owner.md."""
    target = Path(path) if path else OWNER_PERSONA_PATH
    try:
        text = target.read_text(encoding="utf-8")
    except OSError:
        return PERSONA_FALLBACK
    marker = "## Persona & Gaya Komunikasi"
    if marker in text:
        section = text.split(marker, 1)[1]
        section = section.split("\n## ", 1)[0]
        body = " ".join(line.strip("- ")
                        for line in section.splitlines() if line.strip().startswith("-"))
        if body:
            return f"Kamu Agent Oyyo, partner strategis Owner. {body}"[:max_chars]
    return (text[:max_chars] or PERSONA_FALLBACK).strip()

def classify_intent(text: str) -> str:
    """`action_request`, `status_query`, atau `chat`. Aksi dicek lebih dulu."""
    low = (text or "").lower()
    if any(word in low for word in ACTION_WORDS):
        return "action_request"
    if any(word in low for word in STATUS_WORDS):
        return "status_query"
    return "chat"


def is_internal_channel(channel: str) -> bool:
    """True hanya untuk jalur internal. Nama tak dikenal = ditolak (fail-closed)."""
    name = str(channel or "").strip().lower()
    if any(marker in name for marker in BLOCKED_CHANNELS):
        return False
    return name in ALLOWED_CHANNELS


def format_wa_reply(text: str, max_lines: int = WA_MAX_LINES) -> str:
    """Rapikan balasan untuk WhatsApp: maksimal 3-5 baris, tanpa Markdown tebal."""
    lines = [clean(line, 220) for line in str(text or "").splitlines() if line.strip()]
    lines = [ln for ln in lines if ln != "-"]
    out = "\n".join(lines[:max_lines]).replace("**", "").replace("`", "")
    return out.strip()


def history_line(turns: list[dict] | None, max_turns: int = 4,
                 max_chars: int = 260) -> str:
    """Ringkasan satu baris dari beberapa turn terakhir untuk system prompt."""
    items = []
    for turn in (turns or [])[-max_turns:]:
        who = "Owner" if turn.get("role") == "user" else "Oyyo"
        body = clean(turn.get("text", ""), 90)
        if body and body != "-":
            items.append(f"{who}: {body}")
    if not items:
        return ""
    return "; ".join(items)[-max_chars:]


def _wita_text(now: datetime.datetime | None = None) -> str:
    """Waktu realtime WITA untuk system prompt (anti tanggal/zona karangan)."""
    moment = now or datetime.datetime.now(WITA)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=WITA)
    else:
        moment = moment.astimezone(WITA)
    hari = ("Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu")[moment.weekday()]
    bulan = ("Januari", "Februari", "Maret", "April", "Mei", "Juni", "Juli",
             "Agustus", "September", "Oktober", "November", "Desember")[moment.month - 1]
    return (f"{hari}, {moment.day} {bulan} {moment.year}, "
            f"{moment.strftime('%H:%M')} WITA (Asia/Makassar)")


def build_messages(text: str, snap: dict, turns: list[dict] | None = None,
                   persona: str = "", owner_mode: bool = False, owner: bool = False,
                   extra_context: str = "") -> list[dict]:
    """Susun messages: persona + telemetri di system, riwayat sebagai giliran asli.

    Memori dikirim sebagai giliran `user`/`assistant` (bukan teks di system prompt)
    supaya model kecil seperti qwen2.5:1.5b benar-benar memakainya.
    """
    blocks = [
        "IDENTITAS:\n" + str(persona or "").strip() + "\n" + IDENTITY_RULES,
        "WAKTU REALTIME (WAJIB DIPATUHI): " + _wita_text()
        + ". Selalu sebut WITA; jangan pernah menyebut WIB atau tanggal lain.",
        "KONTEKS LIVE:\n" + oyyo_telemetry.format_for_prompt(snap),
    ]
    recap = history_line(turns)
    if recap:
        # Model kecil lebih patuh pada ringkasan pendek di system prompt daripada
        # pada giliran panjang di riwayat.
        blocks.append("RIWAYAT TERAKHIR:\n" + recap)
    if extra_context:
        blocks.append("KONTEKS PENCARIAN/TAUTAN TERVERIFIKASI (gunakan link ini, jangan mengarang URL):\n"
                      + str(extra_context).strip())
    if owner_mode:
        blocks.append(OWNER_SYSTEM_RULES)
    else:
        blocks.append(SYSTEM_RULES)
    system = "\n\n".join(blocks)
    messages = [{"role": "system", "content": system}]
    for turn in turns or []:
        role = turn.get("role")
        body = clean(turn.get("text", ""), 300)
        if role in ("user", "assistant") and body and body != "-":
            messages.append({"role": role, "content": body})
    messages.append({"role": "user", "content": clean(text, 800)})
    return messages


def route_plan(owner_mode: bool = False, env=None) -> list[str]:
    """Urutan model yang benar-benar dipakai (tanpa menampilkan API key)."""
    src = env if isinstance(env, dict) else os.environ
    get = lambda k: str(src.get(k) or "").strip()  # noqa: E731
    plan = []
    if get("ALLOW_CLOUD_AI").lower() == "true":
        if owner_mode and get("ANTHROPIC_API_KEY"):
            plan.append(f"Claude Haiku API: {get('ANTHROPIC_MODEL') or ANTHROPIC_MODEL}")
        if get("GROQ_API_KEY"):
            models = OWNER_CLOUD_MODELS if owner_mode else CLIENT_CLOUD_MODELS
            plan.append("Groq: " + ", ".join(models))
        if get("XAI_API_KEY"):
            plan.append(f"xAI Grok: {get('XAI_MODEL') or XAI_MODEL}")
        if get("ENABLE_GEMINI").lower() == "true" and get("GEMINI_API_KEY"):
            plan.append(f"Gemini: {GEMINI_MODEL}")
        if get("ENABLE_NVIDIA").lower() == "true" and get("NVIDIA_API_KEY"):
            plan.append(f"NVIDIA: {get('NVIDIA_MODEL') or NVIDIA_MODEL}")
    else:
        plan.append("Cloud AI mati (ALLOW_CLOUD_AI bukan true)")
    if get("ALLOW_OLLAMA_FALLBACK").lower() in ("true", "1", "yes"):
        plan.append(f"Ollama lokal: {OLLAMA_MODEL} (darurat)")
    else:
        plan.append("Ollama lokal: terkunci (ALLOW_OLLAMA_FALLBACK=false)")
    return plan


def build_prompt(text: str, snap: dict, turns: list[dict] | None = None,
                 persona: str = "", owner_mode: bool = False, owner: bool = False) -> str:
    """Teks prompt siap cetak untuk --dry-run."""
    messages = build_messages(text, snap, turns, persona, owner_mode=owner_mode, owner=owner)
    blocks = []
    for msg in messages:
        label = {"system": "SYSTEM", "user": "OWNER", "assistant": "OYYO"}.get(
            msg["role"], msg["role"].upper())
        blocks.append(f"[{label}]\n{msg['content']}")
    return "\n\n".join(blocks)


def call_ollama(messages: list[dict], model: str = OLLAMA_MODEL, url: str = OLLAMA_URL,
                timeout: int = OLLAMA_TIMEOUT) -> str:
    payload = {
        "model": model,
        "messages": messages,
        "stream": False,
        "keep_alive": "30m",
        # Tanpa num_ctx: memakai instans model yang sama dengan pemanggil lain,
        # supaya Ollama tidak memuat ulang model (lambat di CPU Mini PC).
        "options": {"num_predict": OLLAMA_NUM_PREDICT, "temperature": 0.4},
    }
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": USER_AGENT})
    with _DIRECT_OPENER.open(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return ((data.get("message") or {}).get("content") or "").strip()


def call_groq(messages: list[dict], api_key: str, model: str = CLOUD_MODEL,
              url: str = CLOUD_URL, timeout: int = ONLINE_TIMEOUT,
              max_tokens: int | None = None) -> str:
    """Tier 1: Groq (jalur utama online)."""
    return call_cloud(messages, api_key, model=model, url=url, timeout=timeout,
                      max_tokens=max_tokens)


def call_xai_grok(messages: list[dict], api_key: str, model: str = XAI_MODEL,
                  base_url: str = XAI_BASE_URL, timeout: int = ONLINE_TIMEOUT,
                  max_tokens: int | None = None) -> str:
    """Tier 2: xAI Grok."""
    url = base_url.rstrip("/") + "/chat/completions"
    return call_cloud(messages, api_key, model=model, url=url, timeout=timeout,
                      max_tokens=max_tokens)


def call_nvidia(messages: list[dict], api_key: str, model: str = NVIDIA_MODEL,
                base_url: str = NVIDIA_BASE_URL, timeout: int = ONLINE_TIMEOUT,
                max_tokens: int | None = None) -> str:
    """Tier 3: NVIDIA NIM."""
    url = base_url.rstrip("/") + "/chat/completions"
    return call_cloud(messages, api_key, model=model, url=url, timeout=timeout,
                      max_tokens=max_tokens)


def call_cloud(messages: list[dict], api_key: str, model: str = CLOUD_MODEL,
               url: str = CLOUD_URL, timeout: int = CLOUD_TIMEOUT,
               max_tokens: int | None = None) -> str:
    if max_tokens is None:
        max_tokens = CLOUD_MAX_TOKENS
    payload = {"model": model, "messages": messages, "max_tokens": max_tokens}
    if model.startswith("openai/gpt-oss"):
        payload["reasoning_effort"] = "low"
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}",
                 "User-Agent": USER_AGENT, "Accept": "application/json"})
    with _DIRECT_OPENER.open(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    choices = data.get("choices") or []
    if not choices:
        raise ValueError("cloud_empty_choices")
    return ((choices[0].get("message") or {}).get("content") or "").strip()


def call_gemini(messages: list[dict], api_key: str, model: str = GEMINI_MODEL,
                url: str = GEMINI_URL, timeout: int = CLOUD_TIMEOUT,
                max_tokens: int | None = None) -> str:
    return call_cloud(messages, api_key, model=model, url=url, timeout=timeout,
                      max_tokens=max_tokens)


def call_openrouter(messages: list[dict], api_key: str, model: str = OPENROUTER_MODEL,
                    url: str = OPENROUTER_URL, timeout: int = CLOUD_TIMEOUT,
                    max_tokens: int | None = None) -> str:
    return call_cloud(messages, api_key, model=model, url=url, timeout=timeout,
                      max_tokens=max_tokens)


def call_anthropic(messages: list[dict], api_key: str, model: str = ANTHROPIC_MODEL,
                   url: str = ANTHROPIC_URL, timeout: int = ANTHROPIC_TIMEOUT,
                   max_tokens: int | None = None,
                   version: str = ANTHROPIC_VERSION) -> str:
    """Tier 1: Claude Haiku via Anthropic Messages API (langsung, bukan CLI)."""
    if max_tokens is None:
        max_tokens = ANTHROPIC_MAX_TOKENS
    system_parts = []
    conv = []
    for msg in messages or []:
        role = (msg or {}).get("role")
        content = (msg or {}).get("content")
        if role == "system":
            if content:
                system_parts.append(str(content))
        elif role in ("user", "assistant"):
            conv.append({"role": role, "content": str(content or "")})
    if not conv:
        conv = [{"role": "user", "content": ""}]
    payload = {"model": model, "max_tokens": max_tokens, "messages": conv}
    if system_parts:
        payload["system"] = "\n\n".join(system_parts)
    headers = {
        "Content-Type": "application/json",
        "x-api-key": api_key,
        "anthropic-version": version,
        "User-Agent": USER_AGENT,
    }
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"), headers=headers)
    with _DIRECT_OPENER.open(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    blocks = data.get("content") or []
    texts = []
    for block in blocks:
        if isinstance(block, dict) and block.get("type") == "text":
            texts.append(str(block.get("text") or ""))
    out = "".join(texts).strip()
    if not out:
        raise ValueError("anthropic_empty_reply")
    return out


def fallback_reply(intent: str, snap: dict) -> str:
    """Balasan tanpa model. Hanya fakta dari telemetri."""
    ports = (snap or {}).get("ports") or {}
    rtsp = (snap or {}).get("rtsp") or {}
    ingest = "hidup" if ports.get("ingest_8787") else "mati"
    dash = "hidup" if ports.get("dashboard_8790") else "mati"
    head = f"Mode offline. Ingest {ingest}, dashboard {dash}."
    if intent == "status_query":
        return head + f"\nRTSP: {clean(rtsp.get('text', '-'), 120)}"
    return head + "\nModel lokal belum siap. Coba lagi sebentar lagi."


class OyyoChat:
    """Percakapan interaktif Agent Oyyo. Semua dependensi bisa disuntik."""

    def __init__(self, *, ollama_caller=None, cloud_caller=None, anthropic_caller=None,
                 snapshot_fn=None, writer=None, submit_approval=None, env=None,
                 sessions_base=None, persona_text=None, clock=None) -> None:
        self.ollama_caller = ollama_caller or call_ollama
        self.cloud_caller = cloud_caller or call_cloud
        self.anthropic_caller = anthropic_caller or call_anthropic
        self.snapshot_fn = snapshot_fn or oyyo_telemetry.snapshot
        self.writer = writer or write_status
        self._submit = submit_approval
        self.env = env if isinstance(env, dict) else os.environ
        self.sessions_base = sessions_base
        self.persona_text = persona_text
        self.clock = clock or _now

    # --- konfigurasi ---
    def _env(self, name: str, default: str = "") -> str:
        return (self.env.get(name) or default).strip()

    def cloud_enabled(self) -> bool:
        if self._env("ALLOW_CLOUD_AI").lower() != "true":
            return False
        return bool(self._env("ANTHROPIC_API_KEY") or self._env("GROQ_API_KEY")
                    or self._env("XAI_API_KEY") or self._env("GEMINI_API_KEY")
                    or self._env("NVIDIA_API_KEY"))

    def queue_action(self, text: str, channel: str, intent_meta: dict) -> dict:
        if self._submit is not None:
            return self._submit(text, dict(intent_meta))
        meta = dict(intent_meta)
        meta["channel"] = channel
        return AgentBridge().submit_approval(AGENT, "agent_kerja", text, meta)

    def _haiku_allowed(self, session_id: str, owner_mode: bool) -> bool:
        """Haiku hanya Owner. Sesi tg-<chat_id> dicek ke OWNER_TELEGRAM_IDS."""
        if not owner_mode:
            return False
        sid = str(session_id or "")
        if sid.startswith("tg-"):
            return qa_quota_guard.is_owner(sid[3:], self.env)
        return True

    # --- giliran utama ---
    def reply(self, session_id: str, text: str, channel: str = "agent_kerja",
              approve: bool = False, owner_mode: bool = False, owner: bool = False,
              turn_limit=None, extra_context: str = "") -> dict:
        raw = str(text or "").strip()
        owner_mode = bool(owner_mode or owner)
        if not raw:
            return {"ok": False, "reason": "EMPTY_TEXT", "agent": AGENT}
        if not is_internal_channel(channel):
            self._log("BLOCKED", "ISOLATION_VIOLATION", MODE_INTERACTIVE,
                      f"kanal {channel} bukan jalur internal", channel)
            return {"ok": False, "reason": "ISOLATION_VIOLATION", "agent": AGENT,
                    "channel": channel}

        if owner_mode:
            intent = "chat"
        else:
            intent = classify_intent(raw)
        if intent == "action_request":
            return self._handle_action(session_id, raw, channel, approve)

        snap = self.snapshot_fn()
        if turn_limit is None:
            turn_limit = OWNER_MAX_TURNS if owner_mode else session_memory.MAX_TURNS
        turns = session_memory.load_turns(session_id, limit=turn_limit, base_dir=self.sessions_base)
        turns = [t for t in (turns or []) if not is_poisoned_turn(t)]
        self._haiku_ok = self._haiku_allowed(session_id, owner_mode)
        persona = (self.persona_text if self.persona_text is not None
                   else (load_owner_persona() if owner_mode else load_persona()))
        messages = build_messages(raw, snap, turns, persona, owner_mode=owner_mode,
                                 extra_context=extra_context)
        reply, route, model, error = self._ask_model(messages, intent, snap, owner_mode=owner_mode)
        raw_reply = fix_identity(reply or fallback_reply(intent, snap))
        if owner_mode:
            body = str(raw_reply).strip()
        else:
            body = format_wa_reply(raw_reply)

        self._remember(session_id, raw, body, route, intent)
        self._log("SUCCESS", f"{intent} via {route}", MODE_INTERACTIVE,
                  clean(body, 140), channel, extra={"ai_model": model, "ai_route": route})
        return {
            "ok": True, "agent": AGENT, "mode": MODE_INTERACTIVE, "intent": intent,
            "reply": body, "ai_route": route, "ai_model": model,
            "error": error, "session_id": session_memory.safe_session_id(session_id),
            "telemetry": snap,
        }

    def _ask_model(self, messages: list[dict], intent: str, snap: dict, owner_mode: bool = False):
        """Owner: Haiku -> Groq -> xAI Grok. Klien: Groq -> xAI Grok. Gemini/NVIDIA opt-in."""
        local_error = None
        cloud_max = (OWNER_ANTHROPIC_MAX_TOKENS if owner_mode else ANTHROPIC_MAX_TOKENS)
        anthropic_max = cloud_max
        generic_max = (OWNER_CLOUD_MAX_TOKENS if owner_mode else CLOUD_MAX_TOKENS)
        # --- Tier 1: Claude Haiku (Anthropic) ---
        if self._env("ALLOW_CLOUD_AI").lower() == "true":
            anthropic_key = self._env("ANTHROPIC_API_KEY")
            if anthropic_key and getattr(self, "_haiku_ok", owner_mode):
                model = self._env("ANTHROPIC_MODEL") or ANTHROPIC_MODEL
                timeout = int(self._env("ANTHROPIC_TIMEOUT") or ANTHROPIC_TIMEOUT)
                messages_orig = messages
                messages = with_model_fact(messages_orig, f"Claude Haiku via Anthropic API, model id {model}")
                try:
                    out = self.anthropic_caller(
                        messages, anthropic_key, model=model,
                        url=self._env("ANTHROPIC_URL") or ANTHROPIC_URL,
                        timeout=timeout, max_tokens=anthropic_max)
                    if out and str(out).strip():
                        return str(out).strip(), "anthropic_haiku", model, local_error
                    local_error = "empty_reply"
                except TypeError:
                    try:
                        out = self.anthropic_caller(messages, anthropic_key, model=model,
                                                    timeout=timeout, max_tokens=anthropic_max)
                    except TypeError:
                        try:
                            out = self.anthropic_caller(messages, anthropic_key, max_tokens=anthropic_max)
                        except TypeError:
                            out = self.anthropic_caller(messages, anthropic_key)
                    if out and str(out).strip():
                        return str(out).strip(), "anthropic_haiku", model, local_error
                    local_error = "empty_reply"
                except Exception as exc:  # noqa: BLE001
                    local_error = f"{type(exc).__name__}"
                messages = messages_orig
            # --- Tier 2: Groq ---
            groq_key = self._env("GROQ_API_KEY")
            if groq_key:
                models = (OWNER_CLOUD_MODELS if owner_mode else CLIENT_CLOUD_MODELS)
                base_messages = messages
                for model in models:
                    messages = with_model_fact(base_messages, f"Groq, model id {model}")
                    try:
                        out = None
                        try:
                            out = self.cloud_caller(messages, groq_key, model=model,
                                                    max_tokens=generic_max,
                                                    timeout=int(self._env("GROQ_TIMEOUT") or ONLINE_TIMEOUT))
                        except TypeError:
                            try:
                                out = self.cloud_caller(messages, groq_key, model=model,
                                                        max_tokens=generic_max)
                            except TypeError:
                                try:
                                    out = self.cloud_caller(messages, groq_key, model)
                                except TypeError:
                                    try:
                                        out = self.cloud_caller(messages, groq_key, max_tokens=generic_max)
                                    except TypeError:
                                        out = self.cloud_caller(messages, groq_key)
                        if out and str(out).strip():
                            return str(out).strip(), "cloud_fallback", model, local_error
                        local_error = "empty_reply"
                    except Exception as exc:  # noqa: BLE001
                        local_error = f"{type(exc).__name__}"
                messages = base_messages
            # --- Tier 3: xAI Grok ---
            xai_key = self._env("XAI_API_KEY")
            if xai_key:
                try:
                    out = call_xai_grok(
                        with_model_fact(messages, "xAI Grok, model id "
                                        + (self._env("XAI_MODEL") or XAI_MODEL)), xai_key,
                        model=self._env("XAI_MODEL") or XAI_MODEL,
                        base_url=self._env("XAI_BASE_URL") or XAI_BASE_URL,
                        timeout=int(self._env("XAI_TIMEOUT") or ONLINE_TIMEOUT),
                        max_tokens=generic_max)
                    if out and out.strip():
                        return out.strip(), "cloud_fallback", self._env("XAI_MODEL") or XAI_MODEL, local_error
                except Exception as exc:  # noqa: BLE001
                    local_error = f"{local_error}/{type(exc).__name__}" if local_error else f"{type(exc).__name__}"
            # --- Tier 4: Gemini ---
            gemini_key = (self._env("GEMINI_API_KEY")
                          if self._env("ENABLE_GEMINI").lower() == "true" else "")
            if gemini_key:
                try:
                    out = call_gemini(
                        messages, gemini_key,
                        model=GEMINI_MODEL,
                        url=GEMINI_URL,
                        timeout=int(self._env("GEMINI_TIMEOUT") or ONLINE_TIMEOUT),
                        max_tokens=generic_max)
                    if out and out.strip():
                        return out.strip(), "cloud_fallback", GEMINI_MODEL, local_error
                except Exception as exc:  # noqa: BLE001
                    local_error = f"{local_error}/{type(exc).__name__}" if local_error else f"{type(exc).__name__}"
            # --- Tier 5: NVIDIA NIM ---
            nvidia_key = (self._env("NVIDIA_API_KEY")
                          if self._env("ENABLE_NVIDIA").lower() == "true" else "")
            if nvidia_key:
                try:
                    out = call_nvidia(
                        messages, nvidia_key,
                        model=self._env("NVIDIA_MODEL") or NVIDIA_MODEL,
                        base_url=self._env("NVIDIA_BASE_URL") or NVIDIA_BASE_URL,
                        timeout=int(self._env("NVIDIA_TIMEOUT") or ONLINE_TIMEOUT),
                        max_tokens=generic_max)
                    if out and out.strip():
                        return out.strip(), "cloud_fallback", self._env("NVIDIA_MODEL") or NVIDIA_MODEL, local_error
                except Exception as exc:  # noqa: BLE001
                    local_error = f"{local_error}/{type(exc).__name__}" if local_error else f"{type(exc).__name__}"
        # --- Cadangan terakhir: Ollama lokal (darurat/offline saja) ---
        # Ollama terkunci kecuali Owner menyalakan ALLOW_OLLAMA_FALLBACK=true.
        if self._env("ALLOW_OLLAMA_FALLBACK").lower() in ("true", "1", "yes"):
            try:
                out = self.ollama_caller(with_model_fact(messages, f"Ollama lokal {OLLAMA_MODEL}"),
                                         OLLAMA_MODEL, OLLAMA_URL, OLLAMA_TIMEOUT)
                if out and str(out).strip():
                    return str(out).strip(), "ollama_local", OLLAMA_MODEL, None
                local_error = local_error or "empty_reply"
            except Exception as exc:  # noqa: BLE001
                local_error = f"{local_error}/{type(exc).__name__}" if local_error else f"{type(exc).__name__}"
        return fallback_reply(intent, snap), "template_fallback", "none", local_error

    def _handle_action(self, session_id: str, raw: str, channel: str, approve: bool) -> dict:
        """Aksi berdampak: fail-closed lewat core.guard, tidak dieksekusi di sini."""
        decision = guard.decide(execute=True, approve=bool(approve))
        if not decision.allowed:
            entry = self.queue_action(raw, channel, {
                "intent": "action_request", "guard_status": decision.status,
                "needs": "explicit_owner_approval",
            })
            queue_id = (entry or {}).get("id") or "-"
            body = format_wa_reply(
                "Aksi ini butuh persetujuan Owner.\n"
                f"Permintaan: {clean(raw, 120)}\n"
                f"Status: awaiting_approval ({queue_id})\n"
                "Balas SETUJU untuk menjalankan, atau BATAL untuk membatalkan.")
            self._remember(session_id, raw, body, "guard_queue", "action_request")
            self._log("BLOCKED_NEEDS_APPROVAL", "aksi menunggu persetujuan", MODE_AWAITING,
                      clean(raw, 140), channel, extra={"queue_id": queue_id})
            return {"ok": True, "agent": AGENT, "mode": MODE_AWAITING,
                    "intent": "action_request", "status": "awaiting_approval",
                    "queue_id": queue_id, "guard_status": decision.status,
                    "reply": body, "session_id": session_memory.safe_session_id(session_id)}

        body = format_wa_reply(
            "Persetujuan Owner diterima.\n"
            f"Aksi: {clean(raw, 120)}\n"
            "Status: APPROVED. Eksekusi diteruskan ke action worker.")
        self._remember(session_id, raw, body, "guard_approved", "action_request")
        self._log("APPROVED", "aksi disetujui Owner", MODE_AWAITING, clean(raw, 140),
                  channel, extra={"guard_status": decision.status})
        return {"ok": True, "agent": AGENT, "mode": MODE_AWAITING,
                "intent": "action_request", "status": "approved",
                "guard_status": decision.status, "reply": body,
                "executed": False, "delegated_to": "action_worker",
                "session_id": session_memory.safe_session_id(session_id)}

    def _remember(self, session_id: str, user_text: str, reply_text: str,
                  route: str, intent: str) -> None:
        meta = {"agent": AGENT, "route": route, "intent": intent}
        session_memory.append_turn(session_id, "user", user_text, meta,
                                   base_dir=self.sessions_base)
        session_memory.append_turn(session_id, "assistant", reply_text, meta,
                                   base_dir=self.sessions_base)

    def _log(self, status: str, summary: str, mode: str, detail: str,
             channel: str, extra: dict | None = None) -> str:
        payload = {"mode": mode, "channel": channel}
        if isinstance(extra, dict):
            payload.update(extra)
        try:
            return self.writer(status, AGENT, SKILL, f"{summary}: {detail}",
                               extra=payload, mode=mode)
        except TypeError:
            # Pemanggil lama tanpa parameter mode.
            return self.writer(status, AGENT, SKILL, f"{summary}: {detail}",
                               extra=payload)


def reply(session_id: str, text: str, channel: str = "agent_kerja", approve: bool = False,
           owner_mode: bool = False, turn_limit=None, extra_context: str = "") -> dict:
    """Pintasan tanpa objek untuk pemanggil skrip/API lokal."""
    return OyyoChat().reply(session_id, text, channel=channel, approve=approve,
                            owner_mode=owner_mode, turn_limit=turn_limit,
                            extra_context=extra_context)


def main() -> int:
    parser = argparse.ArgumentParser(description="Chat interaktif Agent Oyyo (Ollama-first)")
    parser.add_argument("--session", default="owner", help="ID sesi (huruf kecil, - dan _)")
    parser.add_argument("--text", required=True, help="Pesan Owner")
    parser.add_argument("--channel", default="agent_kerja",
                        help="agent_kerja (WA Slot 2) atau local_api")
    parser.add_argument("--approve", action="store_true", help="Owner menyetujui aksi")
    parser.add_argument("--dry-run", action="store_true",
                        help="Hanya tampilkan intent dan prompt, tanpa model dan tanpa log")
    args = parser.parse_args()

    if args.dry_run:
        snap = oyyo_telemetry.snapshot(port_probe=lambda *a: False,
                                       streams_probe=lambda: {"ok": False, "text": "-", "streams": 0},
                                       events_reader=lambda: [])
        print(f"INTENT : {classify_intent(args.text)}")
        print(f"KANAL  : {args.channel} (internal={is_internal_channel(args.channel)})")
        print("PROMPT :")
        print(build_prompt(args.text, snap, [], load_persona()))
        return 0

    started = datetime.datetime.now()
    result = OyyoChat().reply(args.session, args.text, channel=args.channel,
                              approve=args.approve)
    elapsed = (datetime.datetime.now() - started).total_seconds()
    print(f"WAKTU  : {elapsed:.1f} detik")
    print(f"MODE   : {result.get('mode')}")
    print(f"INTENT : {result.get('intent')}")
    print(f"ROUTE  : {result.get('ai_route', '-')}")
    if result.get("error"):
        print(f"ERROR  : {result['error']}")
    print("BALASAN:")
    print(result.get("reply") or result.get("reason"))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
