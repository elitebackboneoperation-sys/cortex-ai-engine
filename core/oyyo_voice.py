"""Suara dua arah khusus Owner: STT Groq Whisper + TTS Edge-TTS.

Modul ini sengaja ringan dan bisa disuntik untuk pengujian.
"""

import json
import os
import subprocess
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

GROQ_TRANSCRIPTION_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
WHISPER_MODEL = "whisper-large-v3-turbo"
DEFAULT_TTS_VOICE = "id-ID-GadisNeural"


def _groq_key(env=None):
    if isinstance(env, dict):
        return str(env.get("GROQ_API_KEY") or "").strip()
    return str(os.environ.get("GROQ_API_KEY") or "").strip()


def clean_for_speech(text: str) -> str:
    """Bersihkan Markdown/simbol agar pelafalan TTS natural."""
    import re
    value = str(text or "")
    value = value.replace("**", "").replace("__", "").replace("`", "")
    value = value.replace("#", "")
    # Hapus bullet/tabel kaku
    value = re.sub(r"(?m)^\s*[-*+]\s+", "", value)
    value = re.sub(r"[|]+", " ", value)
    value = re.sub(r"\s+", " ", value).strip()
    return value


def transcribe_audio(file_path, api_key=None, model=WHISPER_MODEL, language="id",
                    url=GROQ_TRANSCRIPTION_URL, timeout=60, env=None):
    """Transkripsi berkas audio memakai Groq Whisper. Kembalikan teks."""
    key = api_key if api_key is not None else _groq_key(env)
    if not key:
        raise RuntimeError("GROQ_API_KEY_MISSING")
    target = Path(file_path)
    boundary = "----oyyo" + os.urandom(8).hex()
    chunks = []
    # field model
    chunks.append(("--" + boundary + "\r\n").encode("utf-8"))
    chunks.append(b'Content-Disposition: form-data; name="model"\r\n\r\n')
    chunks.append((model + "\r\n").encode("utf-8"))
    if language:
        chunks.append(("--" + boundary + "\r\n").encode("utf-8"))
        chunks.append(b'Content-Disposition: form-data; name="language"\r\n\r\n')
        chunks.append((language + "\r\n").encode("utf-8"))
    # field file
    mime = "audio/ogg"
    chunks.append(("--" + boundary + "\r\n").encode("utf-8"))
    chunks.append(('Content-Disposition: form-data; name="file"; filename="%s"\r\n'
                  % target.name).encode("utf-8"))
    chunks.append(("Content-Type: %s\r\n\r\n" % mime).encode("utf-8"))
    chunks.append(target.read_bytes())
    chunks.append(b"\r\n")
    chunks.append(("--" + boundary + "--\r\n").encode("utf-8"))
    body = b"".join(chunks)
    req = urllib.request.Request(
        url, data=body,
        headers={"Authorization": "Bearer " + key,
                 "Content-Type": "multipart/form-data; boundary=" + boundary,
                 "User-Agent": "CortexCam-Oyyo/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    text = (data.get("text") if isinstance(data, dict) else "") or ""
    return str(text).strip()


def transcribe_voice(*args, **kwargs):
    return transcribe_audio(*args, **kwargs)


def transcribe(*args, **kwargs):
    return transcribe_audio(*args, **kwargs)


def synthesize_speech(text, output_path, voice=DEFAULT_TTS_VOICE, rate="+20%", pitch="+2Hz", timeout=120):
    """Ubah teks menjadi audio via Edge-TTS. Kembalikan path berkas."""
    text = clean_for_speech(text)
    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    # Coba CLI edge-tts dulu.
    try:
        subprocess.run(
            ["edge-tts", "--voice", voice, "--rate", rate, "--pitch", pitch,
             "--text", str(text), "--write-media", str(target)],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=timeout)
        if target.exists():
            return str(target)
    except Exception:  # noqa: BLE001
        pass
    # Coba modul Python edge_tts.
    try:
        import asyncio
        import edge_tts

        async def _run():
            communicate = edge_tts.Communicate(str(text), voice, rate=rate, pitch=pitch)
            await communicate.save(str(target))

        asyncio.run(_run())
        if target.exists():
            return str(target)
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError("TTS_FAILED") from exc
    raise RuntimeError("TTS_FAILED")


def text_to_speech(*args, **kwargs):
    return synthesize_speech(*args, **kwargs)


def tts(*args, **kwargs):
    return synthesize_speech(*args, **kwargs)
