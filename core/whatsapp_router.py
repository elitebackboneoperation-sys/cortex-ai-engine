"""Router WhatsApp 3 nomor untuk CortexCam."""
import datetime
import hashlib
import json
import os
import urllib.request
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = BASE_DIR / "config" / "whatsapp_channels.json"
QUEUE_PATH = BASE_DIR / "logs" / "pending_approval.jsonl"
DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"
FAILOVER_MODEL = "qwen2.5:1.5b"

MEDIA_KEYS = frozenset({
    "media", "image", "photo", "audio", "voice", "video", "file",
    "attachment", "ptt", "sticker", "voice_url", "audio_url", "voice_note",
})
VOICE_TYPES = frozenset({"voice", "audio", "ptt"})
VOICE_EXTS = (".ogg", ".mp3", ".opus", ".wav", ".m4a", ".aac")
CLOUD_LIMIT_REASONS = {"RATE_LIMIT", "TIMEOUT", "LIMIT_EXCEEDED", "QUOTA_EXCEEDED", "TOO_MANY_REQUESTS", "429"}
_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _is_voice_payload(orig_media, meta: dict) -> bool:
    m = meta or {}
    for flag in ("is_voice", "voice", "ptt", "audio", "voice_url", "audio_url", "voice_note"):
        if m.get(flag):
            return True
    if str(m.get("media_type") or "").strip().lower() in VOICE_TYPES:
        return True
    if str(m.get("mime_type") or "").strip().lower().startswith("audio/"):
        return True
    if isinstance(orig_media, dict):
        for k in ("type", "kind", "media_type"):
            if str(orig_media.get(k) or "").strip().lower() in VOICE_TYPES:
                return True
        if str(orig_media.get("mime_type") or "").strip().lower().startswith("audio/"):
            return True
        for k in ("voice", "audio", "ptt", "voice_url", "audio_url"):
            if orig_media.get(k):
                return True
    elif isinstance(orig_media, str):
        low = orig_media.strip().lower()
        if any(low.endswith(ext) for ext in VOICE_EXTS) or any(tok in low for tok in VOICE_TYPES):
            return True
    return False


def _now() -> str:
    return datetime.datetime.now().isoformat(timespec="seconds")


def _env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def load_config(path=None) -> dict:
    p = Path(path) if path else CONFIG_PATH
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"channels": {}}


class WhatsAppRouter:
    def __init__(self, config=None, env=None, queue_path=None, transports=None, ollama_caller=None) -> None:
        self.config = config if isinstance(config, dict) else load_config(config)
        self.channels = (self.config.get("channels") or {})
        self._env_source = env
        self.queue_path = Path(queue_path) if queue_path else QUEUE_PATH
        self.transports = transports if isinstance(transports, dict) else {}
        self.ollama_caller = ollama_caller

    def env_get(self, name: str, default: str = "") -> str:
        src = self._env_source
        if src is None:
            return _env(name, default)
        if callable(src):
            try:
                v = src(name)
                return (v or default).strip() if v is not None else default
            except Exception:
                return default
        if isinstance(src, dict):
            val = src.get(name, default)
            if val is None:
                return default
            return val.strip() if isinstance(val, str) else str(val).strip()
        return _env(name, default)

    def channel_ids(self) -> list:
        return list(self.channels.keys())

    def channel(self, channel_id: str):
        return self.channels.get(channel_id)

    def is_client_channel(self, channel_id: str) -> bool:
        ch = self.channels.get(channel_id) or {}
        return bool(ch.get("text_only")) or channel_id == "client_ebo"

    def resolve_channel_by_origin(self, origin) -> str | None:
        orig = str(origin or "").strip()
        if not orig:
            return None
        if orig in self.channels:
            return orig
        for cid, ch in self.channels.items():
            env_map = ch.get("env") or {}
            num_var = env_map.get("number")
            if num_var:
                resolved = self.env_get(num_var)
                if resolved and resolved == orig:
                    return cid
        return None

    def validate_config(self) -> dict:
        errors = []
        if not isinstance(self.channels, dict) or len(self.channels) != 3:
            errors.append("expected 3 channels")
        for cid, ch in self.channels.items():
            if not isinstance(ch, dict):
                errors.append(f"{cid}: not an object")
                continue
            if ch.get("id") != cid:
                errors.append(f"{cid}: id mismatch")
            env_map = ch.get("env")
            if not isinstance(env_map, dict) or not env_map:
                errors.append(f"{cid}: missing env map")
            else:
                for k, v in env_map.items():
                    if not isinstance(v, str) or not v or " " in v or not v.isupper():
                        errors.append(f"{cid}: invalid env var name {v!r}")
            if ch.get("text_only") and ch.get("media_allowed"):
                errors.append(f"{cid}: text_only and media_allowed conflict")
        return {"ok": not errors, "errors": errors, "channels": len(self.channels)}

    def route_inbound(self, origin, text="", media=None, meta=None) -> dict:
        cid = origin if origin in self.channels else self.resolve_channel_by_origin(origin)
        if cid is None:
            return {"ok": False, "reason": "UNKNOWN_CHANNEL", "channel": None}
        ch = self.channels[cid]
        meta = meta or {}
        orig_media = media
        media_stripped = False
        voice_blocked = False
        if media is not None and not ch.get("media_allowed", False):
            media = None
            media_stripped = True
        is_voice = _is_voice_payload(orig_media, meta)
        if is_voice and not ch.get("text_and_voice", False):
            media = None
            voice_blocked = True
            if not text:
                text = "[voice blocked: text-only channel]"
        if self.is_client_channel(cid) and media is not None:
            media = None
            media_stripped = True
        return {
            "ok": True,
            "channel": cid,
            "agent": ch.get("agent"),
            "label": ch.get("label"),
            "text": text or "",
            "media": media,
            "media_stripped": media_stripped,
            "voice_blocked": voice_blocked,
            "text_only": bool(ch.get("text_only", False)),
            "internal": bool(ch.get("internal", False)),
        }

    def send(self, channel_id, text="", media=None, meta=None, action_request=False, external_api=False) -> dict:
        ch = self.channels.get(channel_id)
        if not ch:
            return {"ok": False, "reason": "UNKNOWN_CHANNEL", "channel": channel_id}
        meta = meta or {}
        enabled_var = (ch.get("env") or {}).get("enabled")
        if enabled_var:
            if self.env_get(enabled_var).lower() != "true":
                return {"ok": False, "reason": "CHANNEL_DISABLED", "channel": channel_id}
        if channel_id == "owner_personal":
            recipient = str(meta.get("to") or meta.get("recipient") or "").strip()
            owner_num_var = (ch.get("env") or {}).get("number")
            owner_num = self.env_get(owner_num_var) if owner_num_var else ""
            if recipient and owner_num and recipient != owner_num:
                return {"ok": False, "reason": "OWNER_ONLY_VIOLATION", "channel": channel_id}
        if channel_id == "internal_ops":
            target_ch = str(meta.get("target_channel") or "").strip()
            if target_ch and target_ch != "internal_ops":
                return {"ok": False, "reason": "ISOLATION_VIOLATION", "channel": channel_id}
            allowed_agents = {str(a).lower() for a in (ch.get("allowed_agents") or ["osso", "bell", "gina", "oyyo"])}
            allowed_agents.add("internal")
            req_agent = str(meta.get("target_agent") or meta.get("agent") or "").strip().lower()
            if req_agent and req_agent not in allowed_agents:
                return {"ok": False, "reason": "AGENT_NOT_ALLOWED", "channel": channel_id}
        text = str(text or "").strip()
        orig_media = media
        media_blocked = False
        voice_blocked = False
        if media is not None and not ch.get("media_allowed", False):
            media = None
            media_blocked = True
        if self.is_client_channel(channel_id):
            if media is not None:
                media = None
                media_blocked = True
        is_voice = _is_voice_payload(orig_media, meta)
        if is_voice and not ch.get("text_and_voice", False):
            media = None
            voice_blocked = True
            if not text:
                text = "[voice blocked: text-only channel]"
        needs_approval = (
            bool(ch.get("requires_approval", False))
            or action_request
            or external_api
            or self.is_client_channel(channel_id)
        )
        if needs_approval:
            entry = self._submit_approval(channel_id, ch.get("agent"), text, meta, media_blocked, voice_blocked)
            return {
                "ok": True, "queued": True, "status": "pending_approval",
                "id": entry["id"], "channel": channel_id,
                "media_blocked": media_blocked, "voice_blocked": voice_blocked,
            }
        transport = self.transports.get(channel_id)
        delivered = False
        if transport is not None:
            try:
                delivered = bool(transport.send(text, media=media))
            except Exception:
                delivered = False
        return {
            "ok": True, "channel": channel_id, "delivered": delivered,
            "queued": not delivered, "media_blocked": media_blocked,
            "voice_blocked": voice_blocked,
        }

    def _submit_approval(self, channel_id, agent, text, meta, media_blocked, voice_blocked) -> dict:
        clean_meta = {k: v for k, v in (meta or {}).items() if str(k).lower() not in MEDIA_KEYS}
        clean_meta["media_blocked"] = media_blocked
        clean_meta["voice_blocked"] = voice_blocked
        clean_meta.pop("memory", None)
        items = self._load_queue()
        entry = {
            "id": hashlib.sha256(f"{_now()}|{len(items)}|{agent}|{text}".encode("utf-8")).hexdigest()[:12],
            "ts": _now(),
            "agent": agent,
            "channel": channel_id,
            "text": text,
            "meta": clean_meta,
            "status": "pending_approval",
        }
        items.append(entry)
        self._save_queue(items)
        return entry

    def send_with_failover(self, channel_id, text, transport=None, meta=None) -> dict:
        ch = self.channels.get(channel_id) or {}
        enabled_var = (ch.get("env") or {}).get("enabled")
        if enabled_var and self.env_get(enabled_var).lower() != "true":
            return {"ok": False, "reason": "CHANNEL_DISABLED", "channel": channel_id}
        voice_blocked = False
        if self.is_client_channel(channel_id) and _is_voice_payload(None, meta or {}):
            voice_blocked = True
        tr = transport if transport is not None else self.transports.get(channel_id)
        failed = False
        err = None
        if tr is None:
            failed = True
            err = "no_transport"
        else:
            try:
                res = tr.send(text)
                if isinstance(res, dict):
                    if res.get("ok") is False:
                        failed = True
                        err = res.get("reason") or res.get("error") or "cloud_error"
                    elif res.get("reason") in CLOUD_LIMIT_REASONS:
                        failed = True
                        err = res.get("reason")
                    elif res.get("delivered") is False and res.get("ok") is not True:
                        failed = True
                        err = res.get("reason") or "not_delivered"
                elif res is False:
                    failed = True
                    err = "transport_returned_false"
            except Exception as e:
                failed = True
                err = f"{type(e).__name__}: {str(e)[:80]}"
        if not failed:
            return {"ok": True, "channel": channel_id, "delivered": True, "failover": False, "voice_blocked": voice_blocked}
        model = (ch.get("failover_model") if isinstance(ch, dict) else None) or FAILOVER_MODEL
        reply = self._ollama_generate(text, model=model)
        return {"ok": True, "channel": channel_id, "delivered": False,
                "failover": True, "failover_reply": reply, "error": err, "voice_blocked": voice_blocked}

    def _ollama_url(self) -> str:
        ch = self.channels.get("client_ebo") or {}
        return ch.get("failover_endpoint") or DEFAULT_OLLAMA_URL

    def _ollama_generate(self, prompt: str, model: str = FAILOVER_MODEL) -> str:
        if self.ollama_caller is not None:
            try:
                return self.ollama_caller(prompt, model, self._ollama_url())
            except Exception as e:
                return f"[failover unavailable: {e}]"
        url = self._ollama_url().rstrip("/") + "/api/generate"
        data = {"model": model, "prompt": prompt, "stream": False}
        try:
            req = urllib.request.Request(url, data=json.dumps(data).encode("utf-8"), headers={"Content-Type": "application/json"})
            with _DIRECT_OPENER.open(req, timeout=10) as r:
                obj = json.loads(r.read().decode("utf-8"))
                return obj.get("response", "")
        except Exception as e:
            return f"[failover unavailable: {e}]"

    def _load_queue(self) -> list:
        if not self.queue_path.exists():
            return []
        items = []
        for line in self.queue_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict):
                items.append(obj)
        return items

    def _save_queue(self, items: list) -> None:
        self.queue_path.parent.mkdir(parents=True, exist_ok=True)
        self.queue_path.write_text(
            "".join(json.dumps(i, ensure_ascii=False) + "\n" for i in items),
            encoding="utf-8")

    def list_pending(self) -> list:
        return [i for i in self._load_queue() if i.get("status") == "pending_approval"]


def load_router(**kwargs) -> WhatsAppRouter:
    return WhatsAppRouter(**kwargs)
