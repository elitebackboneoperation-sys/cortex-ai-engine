"""Klien Telegram Bot API minimal (urllib, tanpa library tambahan).

Fungsi:
- send_message, send_photo, send_document, send_chat_action, get_updates
- Multipart disusun manual untuk unggah berkas.
- Token dibaca dari env `TELEGRAM_BOT_TOKEN`. Tanpa token, semua fungsi
  mengembalikan `{"ok": False, "reason": "TELEGRAM_DISABLED"}` tanpa jaringan.
- Transport bisa disuntik (`transport(method, fields, files)`) agar uji tidak
  membuka jaringan.
- Token tidak pernah ditulis ke log atau pesan galat.
"""

import json
import mimetypes
import os
import re
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

API_BASE = "https://api.telegram.org/bot{token}/{method}"
USER_AGENT = "CortexCam-Oyyo/1.0"
MAX_UPLOAD_BYTES = 20 * 1024 * 1024
_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class TelegramError(RuntimeError):
    """Panggilan Bot API gagal. Pesan tidak berisi token."""


def sanitize_telegram_text(text: str) -> str:
    """Bersihkan Markdown/HTML sederhana sebelum sendMessage (teks polos)."""
    value = str(text or "")
    value = re.sub(r"<br\s*/?>", "\n", value, flags=re.IGNORECASE)
    lines = []
    for line in value.splitlines():
        stripped = line.strip()
        if (stripped.count("|") >= 2 and (stripped.startswith("|") or stripped.endswith("|")
                                          or re.search(r"\|\s*:?-{2,}", stripped))):
            cells = [re.sub(r"\*\*|__|`", "", c).strip()
                     for c in stripped.strip("|").split("|")]
            if cells and all(re.fullmatch(r":?-{2,}:?", c.replace(" ", ""))
                             for c in cells if c):
                continue
            cells = [c for c in cells if c]
            if cells:
                line = " - ".join(cells)
            else:
                continue
        line = re.sub(r"^\s{0,3}#{1,6}\s*", "", line)
        line = line.replace("**", "").replace("__", "").replace("###", "")
        lines.append(line)
    out = "\n".join(lines)
    out = re.sub(r"\n{3,}", "\n\n", out)
    return out.strip()


def _multipart(fields: dict, files: dict) -> tuple[bytes, str]:
    """Bentuk body multipart/form-data. files: {name: path}."""
    boundary = f"----oyyo{uuid.uuid4().hex}"
    chunks: list[bytes] = []
    for key, value in (fields or {}).items():
        if value is None:
            continue
        chunks.append(f"--{boundary}\r\n".encode("utf-8"))
        chunks.append(f'Content-Disposition: form-data; name="{key}"\r\n\r\n'.encode("utf-8"))
        chunks.append(str(value).encode("utf-8"))
        chunks.append(b"\r\n")
    for key, path in (files or {}).items():
        target = Path(path)
        mime = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        chunks.append(f"--{boundary}\r\n".encode("utf-8"))
        chunks.append(
            f'Content-Disposition: form-data; name="{key}"; filename="{target.name}"\r\n'
            f"Content-Type: {mime}\r\n\r\n".encode("utf-8"))
        chunks.append(target.read_bytes())
        chunks.append(b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


class TelegramClient:
    """Pembungkus Bot API. Aman dipakai walau token belum diisi."""

    def __init__(self, token: str | None = None, transport=None, timeout: int = 30) -> None:
        self.token = (token if token is not None
                      else (os.environ.get("TELEGRAM_BOT_TOKEN") or "")).strip()
        self.transport = transport
        self.timeout = timeout
        self.calls: list[dict] = []

    # --- status ---
    def enabled(self) -> bool:
        return bool(self.token)

    # --- transport ---
    def _http(self, method: str, fields: dict, files: dict | None) -> dict:
        if not self.token:
            raise TelegramError("TELEGRAM_DISABLED")
        url = API_BASE.format(token=self.token, method=method)
        if files:
            body, ctype = _multipart(fields, files)
            req = urllib.request.Request(url, data=body, headers={
                "Content-Type": ctype, "User-Agent": USER_AGENT})
        else:
            payload = urllib.parse.urlencode(
                {k: v for k, v in (fields or {}).items() if v is not None}).encode("utf-8")
            req = urllib.request.Request(url, data=payload, headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "User-Agent": USER_AGENT})
        try:
            with _DIRECT_OPENER.open(req, timeout=self.timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8")[:200]
            except Exception:  # noqa: BLE001
                detail = ""
            raise TelegramError(f"HTTP_{exc.code}: {detail}") from None
        except urllib.error.URLError as exc:
            raise TelegramError(f"NETWORK: {type(exc.reason).__name__}") from None

    def _call(self, method: str, fields: dict, files: dict | None = None) -> dict:
        if not self.enabled():
            return {"ok": False, "reason": "TELEGRAM_DISABLED", "method": method}
        self.calls.append({"method": method, "fields": dict(fields or {}),
                           "files": dict(files or {})})
        runner = self.transport or self._http
        try:
            result = runner(method, fields, files)
        except TelegramError as exc:
            return {"ok": False, "reason": "TELEGRAM_ERROR", "error": str(exc),
                    "method": method}
        if isinstance(result, dict):
            return result
        return {"ok": False, "reason": "TELEGRAM_BAD_RESPONSE", "method": method}

    # --- aksi ---
    def send_message(self, chat_id, text: str, reply_markup=None) -> dict:
        fields = {"chat_id": chat_id, "text": sanitize_telegram_text(text)[:4000],
                  "disable_web_page_preview": "true"}
        if reply_markup is not None:
            fields["reply_markup"] = (json.dumps(reply_markup, ensure_ascii=False)
                                      if isinstance(reply_markup, (dict, list))
                                      else str(reply_markup))
        return self._call("sendMessage", fields)

    def send_chat_action(self, chat_id, action: str = "typing") -> dict:
        return self._call("sendChatAction", {"chat_id": chat_id, "action": action})

    def send_photo(self, chat_id, path, caption: str = "") -> dict:
        target = Path(path)
        if not target.exists():
            return {"ok": False, "reason": "FILE_MISSING", "method": "sendPhoto"}
        if target.stat().st_size > MAX_UPLOAD_BYTES:
            return {"ok": False, "reason": "FILE_TOO_LARGE", "method": "sendPhoto"}
        caption = sanitize_telegram_text(caption)[:900]
        return self._call("sendPhoto", {"chat_id": chat_id, "caption": caption},
                          {"photo": str(target)})

    def send_document(self, chat_id, path, caption: str = "") -> dict:
        target = Path(path)
        if not target.exists():
            return {"ok": False, "reason": "FILE_MISSING", "method": "sendDocument"}
        if target.stat().st_size > MAX_UPLOAD_BYTES:
            return {"ok": False, "reason": "FILE_TOO_LARGE", "method": "sendDocument"}
        return self._call("sendDocument",
                          {"chat_id": chat_id, "caption": str(caption)[:1000]},
                          {"document": str(target)})

    def send_video(self, chat_id, path, caption: str = "", duration: int | None = None,
                   supports_streaming: bool = False, thumbnail: str | None = None) -> dict:
        target = Path(path)
        if not target.exists():
            return {"ok": False, "reason": "FILE_MISSING", "method": "sendVideo"}
        if target.stat().st_size > MAX_UPLOAD_BYTES:
            return {"ok": False, "reason": "FILE_TOO_LARGE", "method": "sendVideo"}
        fields = {"chat_id": chat_id, "caption": str(caption)[:1000]}
        if duration is not None:
            fields["duration"] = int(duration)
        if supports_streaming:
            fields["supports_streaming"] = "true"
        files = {"video": str(target)}
        if thumbnail:
            thumb_path = Path(thumbnail)
            if thumb_path.exists() and thumb_path.stat().st_size > 0:
                files["thumbnail"] = str(thumb_path)
        return self._call("sendVideo", fields, files)

    def send_audio(self, chat_id, path, caption: str = "", duration: int | None = None) -> dict:
        target = Path(path)
        if not target.exists():
            return {"ok": False, "reason": "FILE_MISSING", "method": "sendAudio"}
        if target.stat().st_size > MAX_UPLOAD_BYTES:
            return {"ok": False, "reason": "FILE_TOO_LARGE", "method": "sendAudio"}
        fields = {"chat_id": chat_id, "caption": str(caption)[:1000]}
        if duration is not None:
            fields["duration"] = int(duration)
        return self._call("sendAudio", fields, {"audio": str(target)})

    def send_voice(self, chat_id, path, caption: str = "", duration: int | None = None) -> dict:
        target = Path(path)
        if not target.exists():
            return {"ok": False, "reason": "FILE_MISSING", "method": "sendVoice"}
        if target.stat().st_size > MAX_UPLOAD_BYTES:
            return {"ok": False, "reason": "FILE_TOO_LARGE", "method": "sendVoice"}
        fields = {"chat_id": chat_id, "caption": str(caption)[:1000]}
        if duration is not None:
            fields["duration"] = int(duration)
        return self._call("sendVoice", fields, {"voice": str(target)})

    def get_file(self, file_id: str) -> dict:
        return self._call("getFile", {"file_id": file_id})

    def download_file(self, file_id: str, dest_path) -> dict:
        target = Path(dest_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        info = self.get_file(file_id)
        if not info.get("ok"):
            return info
        file_path = ((info.get("result") or {}).get("file_path"))
        if not file_path:
            return {"ok": False, "reason": "FILE_PATH_MISSING", "method": "download_file"}
        if not self.token:
            return {"ok": False, "reason": "TELEGRAM_DISABLED", "method": "download_file"}
        url = "https://api.telegram.org/file/bot%s/%s" % (self.token, file_path)
        try:
            with _DIRECT_OPENER.open(url, timeout=self.timeout) as resp:
                target.write_bytes(resp.read())
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "reason": "DOWNLOAD_FAILED", "error": type(exc).__name__,
                    "method": "download_file"}
        return {"ok": True, "path": str(target), "file_path": file_path}

    def delete_message(self, chat_id, message_id) -> dict:
        try:
            return self._call("deleteMessage", {"chat_id": chat_id,
                                                "message_id": int(message_id)})
        except (TypeError, ValueError):
            return {"ok": False, "reason": "INVALID_MESSAGE_ID", "method": "deleteMessage"}

    def answer_callback_query(self, callback_query_id: str, text: str | None = None) -> dict:
        fields = {"callback_query_id": str(callback_query_id)}
        if text:
            fields["text"] = str(text)[:200]
        return self._call("answerCallbackQuery", fields)

    def set_my_commands(self, commands: list[tuple[str, str]]) -> dict:
        payload = [{"command": str(cmd).strip().lstrip("/"),
                    "description": str(desc)[:256]} for cmd, desc in commands]
        return self._call("setMyCommands", {"commands": json.dumps(payload, ensure_ascii=False)})

    def get_updates(self, offset=None, timeout: int = 25) -> dict:
        fields = {"timeout": int(timeout),
                  "allowed_updates": '["message","callback_query"]'}
        if offset:
            fields["offset"] = int(offset)
        result = self._call("getUpdates", fields)
        if result.get("ok") and isinstance(result.get("result"), list):
            return result
        return result if not result.get("ok") else {"ok": True, "result": []}

