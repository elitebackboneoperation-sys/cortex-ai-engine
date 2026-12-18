"""Text-to-speech Agent Oyyo: edge-tts -> OGG/Opus 32k mono untuk Telegram voice note."""

import asyncio
import re
import subprocess
import time
import uuid
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
TEMP_DIR = BASE_DIR / "temp"
VOICES = {
    "id": "id-ID-ArdiNeural",
    "en": "en-US-AndrewMultilingualNeural",
}
# Tempo bicara dasar sigap (+14%), antusias (+18%), empati/menenangkan (+8%).
RATE = "+15%"
RATE_EXCITED = "+18%"
RATE_CALM = "+8%"
PITCH = "+0Hz"
MAX_TEMP_AGE_SECONDS = 3600

_EXCITED_RE = re.compile(
    r"(hahaha|hehe|wih|wah|mantap|keren|asik|seru|selamat|berhasil|sukses|"
    r"alhamdulillah|haha|lucu|bangga|awesome|great|nice|congrat|woohoo|yay)",
    re.I)
_CALM_RE = re.compile(
    r"(sabar|tenang|maaf|sedih|lelah|capek|khawatir|cemas|semoga|peluk|"
    r"turut prihatin|take care|sorry|calm|relax|don't worry|it's okay)",
    re.I)
_EMOJI_RE = re.compile(
    "[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U0001F1E6-\U0001F1FF"
    "\U00002190-\U000021FF\U00002B00-\U00002BFF\uFE0F\u200D]")


def rate_for(text: str) -> str:
    """Dinamika emosi tempo bicara: antusias +18%, empati +8%, dasar +14%."""
    body = str(text or "")
    if _EXCITED_RE.search(body) and not _CALM_RE.search(body):
        return RATE_EXCITED
    if _CALM_RE.search(body) and not _EXCITED_RE.search(body):
        return RATE_CALM
    return RATE


def clean_for_speech(text: str) -> str:
    """Buang emoji, URL, markdown, dan tanda baca aneh sebelum dibacakan."""
    out = _EMOJI_RE.sub(" ", str(text or ""))
    out = re.sub(r"```.*?```", " ", out, flags=re.S)
    out = re.sub(r"https?://\S+", " ", out)
    out = re.sub(r"www\.\S+", " ", out)
    out = re.sub(r"[*_`#>|~\[\]()]", " ", out)
    out = re.sub(r"^\s*[-•]\s*", "", out, flags=re.M)
    out = re.sub(r"\s+", " ", out)
    return out.strip()


def cleanup_temp(max_age: int = MAX_TEMP_AGE_SECONDS) -> int:
    """Hapus berkas audio sementara yang lebih tua dari max_age detik."""
    removed = 0
    try:
        TEMP_DIR.mkdir(parents=True, exist_ok=True)
        now = time.time()
        for item in TEMP_DIR.glob("oyyo-tts-*"):
            try:
                if now - item.stat().st_mtime > max_age:
                    item.unlink()
                    removed += 1
            except OSError:
                continue
    except OSError:
        pass
    return removed


def _to_ogg(mp3_path: Path, ogg_path: Path) -> bool:
    """Konversi cepat ke OGG Opus 32k mono agar file ringan dan unggah instan."""
    try:
        proc = subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-i", str(mp3_path),
             "-c:a", "libopus", "-b:a", "32k", "-ar", "48000", "-ac", "1",
             str(ogg_path)],
            capture_output=True, timeout=60)
        return proc.returncode == 0 and ogg_path.exists() and ogg_path.stat().st_size > 0
    except (OSError, subprocess.SubprocessError):
        return False


async def _synth(text: str, voice: str, rate: str, mp3_path: Path) -> None:
    import edge_tts
    communicate = edge_tts.Communicate(text, voice, rate=rate, pitch=PITCH)
    await communicate.save(str(mp3_path))


def synthesize(text: str, language: str = "id", timeout: int = 60) -> dict:
    """Hasilkan voice note OGG/Opus. Mengembalikan {'ok', 'path'}."""
    spoken = clean_for_speech(text)
    if not spoken:
        return {"ok": False, "reason": "EMPTY_TEXT"}
    voice = VOICES.get(language, VOICES["id"])
    rate = rate_for(spoken)
    TEMP_DIR.mkdir(parents=True, exist_ok=True)
    stem = f"oyyo-tts-{uuid.uuid4().hex[:12]}"
    mp3_path = TEMP_DIR / f"{stem}.mp3"
    ogg_path = TEMP_DIR / f"{stem}.ogg"
    try:
        asyncio.run(asyncio.wait_for(_synth(spoken, voice, rate, mp3_path), timeout=timeout))
    except Exception as exc:  # noqa: BLE001
        for p in (mp3_path, ogg_path):
            try:
                p.unlink()
            except OSError:
                pass
        return {"ok": False, "reason": "TTS_FAILED", "error": type(exc).__name__}
    if not _to_ogg(mp3_path, ogg_path):
        for p in (mp3_path, ogg_path):
            try:
                p.unlink()
            except OSError:
                pass
        return {"ok": False, "reason": "TTS_CONVERT_FAILED"}
    try:
        mp3_path.unlink()
    except OSError:
        pass
    return {"ok": True, "path": str(ogg_path), "voice": voice, "rate": rate}
