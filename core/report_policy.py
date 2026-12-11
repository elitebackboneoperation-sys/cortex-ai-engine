"""Kebijakan laporan ke klien: klip 10-15 detik, sedikit frame, jam lapor, batas obrolan.

Aturan:
- Fail-closed. Config hilang, rusak, atau mencoba memperlonggar batas keras berarti
  PolicyError, bukan nilai longgar.
- Batas keras di modul ini tidak bisa diubah lewat config:
  klip 10..15 detik, maksimal 3 frame per laporan, maksimal 10 frame per hari.
- Modul ini hanya memutuskan. Ia tidak memotong video, tidak mengirim pesan, dan
  tidak membuka jaringan.
"""

import json
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
POLICY_PATH = BASE_DIR / "config" / "client_reporting.json"

VIDEO_MIN_HARD = 10
VIDEO_MAX_HARD = 15
FRAMES_PER_REPORT_HARD = 3
FRAMES_PER_DAY_HARD = 10
RETENTION_DAYS_HARD = 7
REPORT_KINDS = ("morning_report", "night_recap")


class PolicyError(ValueError):
    """Config laporan tidak sah. Selalu gagal-tertutup."""


def _read(path):
    target = Path(path) if path else POLICY_PATH
    try:
        return json.loads(target.read_text(encoding="utf-8-sig"))
    except FileNotFoundError as exc:
        raise PolicyError("CONFIG_MISSING") from exc
    except json.JSONDecodeError as exc:
        raise PolicyError("CONFIG_INVALID_JSON") from exc


def _int_in(value, low, high, code):
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise PolicyError(code)
    return value


def _clock(value, code):
    if not isinstance(value, str) or len(value) != 5 or value[2] != ":":
        raise PolicyError(code)
    hour, minute = value[:2], value[3:]
    if not (hour.isdigit() and minute.isdigit()):
        raise PolicyError(code)
    if int(hour) > 23 or int(minute) > 59:
        raise PolicyError(code)
    return int(hour) * 60 + int(minute)


def load_policy(path=None):
    """Baca dan validasi kebijakan. Gagal berarti exception."""
    data = _read(path)
    if not isinstance(data, dict):
        raise PolicyError("CONFIG_INVALID_STRUCTURE")

    channels = data.get("channels")
    if not isinstance(channels, dict) or not channels:
        raise PolicyError("CHANNEL_INVALID")
    for name, cfg in channels.items():
        if not isinstance(cfg, dict) or not isinstance(cfg.get("enabled"), bool):
            raise PolicyError(f"CHANNEL_INVALID:{name}")
        if not isinstance(cfg.get("requires_explicit_approval"), bool):
            raise PolicyError(f"CHANNEL_INVALID:{name}")
        if not isinstance(cfg.get("client_opt_in"), bool):
            raise PolicyError(f"CHANNEL_INVALID:{name}")

    media = data.get("media")
    if not isinstance(media, dict):
        raise PolicyError("MEDIA_RULE_INVALID")
    lo = _int_in(media.get("video_min_seconds"), VIDEO_MIN_HARD, VIDEO_MAX_HARD, "VIDEO_MIN_INVALID")
    hi = _int_in(media.get("video_max_seconds"), VIDEO_MIN_HARD, VIDEO_MAX_HARD, "VIDEO_MAX_INVALID")
    if lo > hi:
        raise PolicyError("VIDEO_RANGE_INVALID")
    _int_in(media.get("max_frames_per_report"), 1, FRAMES_PER_REPORT_HARD, "FRAMES_REPORT_INVALID")
    _int_in(media.get("max_frames_per_day"), 1, FRAMES_PER_DAY_HARD, "FRAMES_DAY_INVALID")
    _int_in(media.get("retention_days"), 1, RETENTION_DAYS_HARD, "RETENTION_INVALID")
    for flag in ("video_on_request_only", "send_private_room_media"):
        if not isinstance(media.get(flag), bool):
            raise PolicyError(f"MEDIA_FLAG_INVALID:{flag}")

    schedule = data.get("schedule")
    if not isinstance(schedule, dict):
        raise PolicyError("SCHEDULE_INVALID")
    for kind in REPORT_KINDS:
        window = schedule.get(kind)
        if not isinstance(window, dict):
            raise PolicyError(f"SCHEDULE_INVALID:{kind}")
        start = _clock(window.get("from"), f"SCHEDULE_INVALID:{kind}")
        end = _clock(window.get("to"), f"SCHEDULE_INVALID:{kind}")
        if start >= end:
            raise PolicyError(f"SCHEDULE_INVALID:{kind}")
        if "at" in window:
            at = _clock(window.get("at"), f"SCHEDULE_INVALID:{kind}")
            if not start <= at <= end:
                raise PolicyError(f"SCHEDULE_AT_OUTSIDE:{kind}")

    chat = data.get("chat")
    if not isinstance(chat, dict):
        raise PolicyError("CHAT_RULE_INVALID")
    for key in ("allowed_intents", "blocked_intents"):
        items = chat.get(key)
        if not isinstance(items, list) or not items or not all(isinstance(i, str) and i for i in items):
            raise PolicyError(f"CHAT_RULE_INVALID:{key}")
    if set(chat["allowed_intents"]) & set(chat["blocked_intents"]):
        raise PolicyError("CHAT_RULE_OVERLAP")
    _int_in(chat.get("soft_marketing_per_day"), 0, 1, "CHAT_GREETING_INVALID")

    voice = data.get("voice")
    if not isinstance(voice, dict) or not isinstance(voice.get("enabled"), bool):
        raise PolicyError("VOICE_FLAG_INVALID")

    return data


def _media(policy):
    return (policy or load_policy())["media"]


def check_clip(seconds, policy=None):
    """Klip hanya sah 10-15 detik."""
    media = _media(policy)
    if isinstance(seconds, bool) or not isinstance(seconds, int):
        return {"ok": False, "reason": "CLIP_NOT_INT"}
    if seconds < media["video_min_seconds"]:
        return {"ok": False, "reason": "CLIP_TOO_SHORT"}
    if seconds > media["video_max_seconds"]:
        return {"ok": False, "reason": "CLIP_TOO_LONG"}
    return {"ok": True, "reason": "CLIP_ALLOWED", "seconds": seconds}


def check_frames(count, policy=None, kind="report"):
    """Frame per laporan maksimal 3; per hari maksimal 10."""
    media = _media(policy)
    if isinstance(count, bool) or not isinstance(count, int):
        return {"ok": False, "reason": "FRAMES_NOT_INT"}
    if count <= 0:
        return {"ok": False, "reason": "FRAMES_EMPTY"}
    if kind == "report":
        limit = media["max_frames_per_report"]
    elif kind == "day":
        limit = media["max_frames_per_day"]
    else:
        return {"ok": False, "reason": "FRAMES_KIND_UNKNOWN"}
    if count > limit:
        return {"ok": False, "reason": "FRAMES_TOO_MANY", "limit": limit}
    return {"ok": True, "reason": "FRAMES_ALLOWED", "limit": limit}


def check_delivery(channel, approved=False, policy=None):
    """Kirim media/pesan ke klien butuh kanal aktif, opt-in, dan izin."""
    cfg = (policy or load_policy())["channels"].get(channel)
    if not isinstance(channel, str) or cfg is None:
        return {"ok": False, "reason": "CHANNEL_UNKNOWN"}
    if not cfg["enabled"]:
        return {"ok": False, "reason": "CHANNEL_DISABLED"}
    if not cfg["client_opt_in"]:
        return {"ok": False, "reason": "CLIENT_NOT_OPTED_IN"}
    if cfg["requires_explicit_approval"] and not approved:
        return {"ok": False, "reason": "NEEDS_APPROVAL"}
    return {"ok": True, "reason": "DELIVERY_READY"}


def check_chat(intent, policy=None):
    """Obrolan klien hanya untuk niat yang diizinkan."""
    chat = (policy or load_policy())["chat"]
    if not isinstance(intent, str) or not intent:
        return {"ok": False, "reason": "INTENT_UNKNOWN"}
    if intent in chat["blocked_intents"]:
        return {"ok": False, "reason": "INTENT_BLOCKED"}
    if intent in chat["allowed_intents"]:
        return {"ok": True, "reason": "CHAT_ALLOWED"}
    return {"ok": False, "reason": "INTENT_UNKNOWN"}


def check_soft_marketing(sent_today, policy=None):
    """Sapaan ringan paling banyak sekali per hari."""
    limit = (policy or load_policy())["chat"]["soft_marketing_per_day"]
    if isinstance(sent_today, bool) or not isinstance(sent_today, int) or sent_today < 0:
        return {"ok": False, "reason": "GREETING_COUNT_INVALID"}
    if sent_today >= limit:
        return {"ok": False, "reason": "GREETING_DAILY_LIMIT"}
    return {"ok": True, "reason": "GREETING_ALLOWED", "limit": limit}


def check_schedule(kind, hhmm, policy=None):
    """Laporan pagi dan rekap malam hanya di jendela jamnya."""
    schedule = (policy or load_policy())["schedule"]
    window = schedule.get(kind)
    if kind not in REPORT_KINDS or not isinstance(window, dict):
        return {"ok": False, "reason": "SCHEDULE_KIND_UNKNOWN"}
    now = _clock(hhmm, "TIME_INVALID")
    start = _clock(window["from"], "SCHEDULE_INVALID")
    end = _clock(window["to"], "SCHEDULE_INVALID")
    if start <= now <= end:
        return {"ok": True, "reason": "SCHEDULE_OK", "kind": kind}
    return {"ok": False, "reason": "OUTSIDE_WINDOW", "kind": kind}


def format_policy_text(policy=None):
    p = policy or load_policy()
    media = p["media"]
    lines = [
        f"Klip video   : {media['video_min_seconds']}-{media['video_max_seconds']} detik, hanya saat diminta",
        f"Frame        : maks {media['max_frames_per_report']}/laporan, {media['max_frames_per_day']}/hari",
        f"Kanal        : " + ", ".join(
            f"{k}={('aktif' if v['enabled'] else 'nonaktif')}" for k, v in p["channels"].items()),
        f"Laporan pagi : {p['schedule']['morning_report']['from']}-{p['schedule']['morning_report']['to']}",
        f"Rekap malam  : {p['schedule']['night_recap']['from']}-{p['schedule']['night_recap']['to']}",
        f"Suara        : {'aktif' if p['voice']['enabled'] else 'belum aktif'}",
    ]
    return "\n".join(lines)
