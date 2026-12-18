"""Speech-to-text Agent Oyyo via Groq Whisper (whisper-large-v3-turbo)."""

import json
import os
import urllib.request
from pathlib import Path

GROQ_BASE_URL = os.environ.get("GROQ_BASE_URL", "https://api.groq.com/openai/v1")
STT_MODEL = os.environ.get("GROQ_STT_MODEL", "whisper-large-v3-turbo")
_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _multipart(fields: dict, file_path: Path) -> tuple[bytes, str]:
    import uuid
    boundary = f"----oyyo{uuid.uuid4().hex}"
    chunks: list[bytes] = []
    for key, value in fields.items():
        if value is None:
            continue
        chunks.append(f"--{boundary}\r\n".encode())
        chunks.append(f'Content-Disposition: form-data; name="{key}"\r\n\r\n'.encode())
        chunks.append(str(value).encode())
        chunks.append(b"\r\n")
    chunks.append(f"--{boundary}\r\n".encode())
    chunks.append(
        f'Content-Disposition: form-data; name="file"; filename="{file_path.name}"\r\n'
        f"Content-Type: application/octet-stream\r\n\r\n".encode())
    chunks.append(file_path.read_bytes())
    chunks.append(b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode())
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


def transcribe(path, language: str | None = None, api_key: str | None = None,
               timeout: int = 60) -> dict:
    """Transkripsi berkas audio. language: 'id' / 'en' / None (auto)."""
    target = Path(path)
    if not target.exists():
        return {"ok": False, "reason": "FILE_MISSING"}
    key = (api_key if api_key is not None else os.environ.get("GROQ_API_KEY", "")).strip()
    if not key:
        return {"ok": False, "reason": "GROQ_API_KEY_MISSING"}
    fields = {"model": STT_MODEL, "response_format": "json", "temperature": "0"}
    if language in ("id", "en"):
        fields["language"] = language
    body, ctype = _multipart(fields, target)
    url = GROQ_BASE_URL.rstrip("/") + "/audio/transcriptions"
    req = urllib.request.Request(url, data=body, headers={
        "Authorization": f"Bearer {key}", "Content-Type": ctype,
        "User-Agent": "CortexCam-Oyyo/1.0"})
    try:
        with _DIRECT_OPENER.open(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "reason": "STT_FAILED", "error": type(exc).__name__}
    text = str((data or {}).get("text") or "").strip()
    if not text:
        return {"ok": False, "reason": "STT_EMPTY"}
    return {"ok": True, "text": text, "language": (data or {}).get("language")}
