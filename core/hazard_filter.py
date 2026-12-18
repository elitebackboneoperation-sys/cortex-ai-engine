"""Filter bahaya api dan kenaikan air untuk Agent Oyyo.

Modul ini memisahkan event valid dari alarm palsu/error, menerapkan
cooldown per kamera, mencatat event tertolak ke logs/false_alarms.jsonl,
dan menyusun/mengirim peringatan darurat instan tanpa memanggil LLM.

API utama:
- evaluate(event, ...) -> dict
- filter_event / validate_event / process_event / filter_hazard
- is_false_alarm(event, ...) -> bool
- send_emergency_alert(event, client, access=None, ...)
"""

import datetime
import json
import os
import random
from pathlib import Path
try:
    from zoneinfo import ZoneInfo
    WITA = ZoneInfo("Asia/Makassar")
except Exception:  # noqa: BLE001
    WITA = datetime.timezone(datetime.timedelta(hours=8))

BASE_DIR = Path(__file__).resolve().parent.parent

try:
    import core.logging_utils as lu
except Exception:  # pragma: no cover - fallback uji langsung
    lu = None

FALSE_ALARM_LOG = BASE_DIR / "logs" / "false_alarms.jsonl"
FALSE_ALARMS_PATH = FALSE_ALARM_LOG
LOG_PATH = FALSE_ALARM_LOG
COOLDOWN_PATH = BASE_DIR / "logs" / "hazard_cooldowns.json"
COOLDOWNS_PATH = COOLDOWN_PATH

FIRE_CONFIDENCE_MIN = 0.75
FIRE_MIN_FRAMES = 2
FIRE_MAX_SECONDS = 5
DEFAULT_COOLDOWN_MINUTES = 5
MIN_COOLDOWN_SECONDS = 180
CAPTION_MAX_CHARS = 900
WATER_LEVELS = ("NORMAL", "WASPADA", "BAHAYA")
GREETING_TITLES = ("Siap Bosku", "Siap Om", "Siap Komandan")
HARI_ID = ("Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu")
BULAN_ID = ("Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul",
            "Agu", "Sep", "Okt", "Nov", "Des")


def _logs_dir() -> Path:
    if lu is not None and getattr(lu, "LOGS_DIR", None):
        try:
            return Path(lu.LOGS_DIR)
        except Exception:
            pass
    return BASE_DIR / "logs"


def _false_log(path=None) -> Path:
    if path is not None:
        return Path(path)
    try:
        return FALSE_ALARM_LOG
    except NameError:
        return _logs_dir() / "false_alarms.jsonl"


def _cooldown_file(path=None) -> Path:
    if path is not None:
        return Path(path)
    return COOLDOWN_PATH


def _now(now=None) -> datetime.datetime:
    if isinstance(now, datetime.datetime):
        return now
    if isinstance(now, str):
        try:
            return datetime.datetime.fromisoformat(now)
        except ValueError:
            pass
    return datetime.datetime.now()


def _norm_text(value) -> str:
    return str(value or "").strip()




def _json_safe(value):
    if isinstance(value, datetime.datetime):
        return value.isoformat(timespec="seconds")
    if isinstance(value, datetime.date):
        return value.isoformat()
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    try:
        json.dumps(value)
        return value
    except TypeError:
        return str(value)

def _event_kind(event) -> str:
    event = event or {}
    raw = _norm_text(
        event.get("kind") or event.get("type") or event.get("event")
        or event.get("hazard") or event.get("name")
    ).lower()
    if raw in ("fire", "api", "flame", "smoke_fire", "deteksi_api", "fire_smoke"):
        return "fire"
    if raw in ("water", "water_level", "air", "flood", "kenaikan_air", "waterlevel"):
        return "water_level"
    if raw in ("motion", "gerakan", "gerakan_mencurigakan", "movement", "intruder",
               "curigakan", "mencurigakan", "suspicious_motion"):
        return "motion"
    if raw in ("camera", "camera_status", "camera_offline", "camera_online", "kamera",
               "status_kamera", "koneksi_kamera", "camera_connection", "offline", "online"):
        return "camera_status"
    if "fire" in raw or "api" in raw:
        return "fire"
    if "water" in raw or "air" in raw:
        return "water_level"
    if "gerak" in raw or "motion" in raw:
        return "motion"
    if "camera" in raw or "kamera" in raw:
        return "camera_status"
    return raw or "unknown"


def _camera(event) -> str:
    event = event or {}
    return _norm_text(event.get("camera") or event.get("camera_id")
                      or event.get("source") or event.get("cam"))


def _site(event) -> str:
    event = event or {}
    return _norm_text(event.get("site_id") or event.get("site") or event.get("location"))


def _level(event) -> str | None:
    event = event or {}
    raw = _norm_text(event.get("level") or event.get("water_level")
                     or event.get("status") or event.get("highest_level"))
    up = raw.upper()
    if up in WATER_LEVELS:
        return up
    low = raw.lower()
    if low in ("bahaya", "danger", "critical", "kritis"):
        return "BAHAYA"
    if low in ("waspada", "warning", "siaga"):
        return "WASPADA"
    if low in ("normal", "aman", "safe"):
        return "NORMAL"
    return None


def _frames(event) -> list:
    event = event or {}
    for key in ("frames", "frame_results", "candidates", "samples"):
        value = event.get(key)
        if isinstance(value, (list, tuple)):
            return [x for x in value if isinstance(x, dict)]
    return []


def _confidence(value) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _bool_flag(event, names) -> bool:
    event = event or {}
    for name in names:
        if name in event:
            value = event.get(name)
            if isinstance(value, bool):
                return value
            if str(value).lower() in ("1", "true", "yes", "ya"):
                return True
            if str(value).lower() in ("0", "false", "no", "tidak"):
                return False
    return False


def _timestamps(frames) -> list[datetime.datetime]:
    out = []
    for frame in frames:
        raw = frame.get("timestamp") or frame.get("time") or frame.get("at")
        if isinstance(raw, datetime.datetime):
            out.append(raw)
        elif isinstance(raw, str):
            try:
                out.append(datetime.datetime.fromisoformat(raw))
            except ValueError:
                pass
    return out


def _reject(reason, event, now=None, extra=None) -> dict:
    result = {
        "ok": False,
        "accepted": False,
        "status": "REJECTED",
        "reason": reason,
        "alert": False,
        "kind": _event_kind(event),
        "camera": _camera(event),
        "site_id": _site(event),
        "level": _level(event),
        "logged": False,
        "now": _now(now).isoformat(timespec="seconds"),
    }
    if extra:
        result.update(extra)
    return result


def _log_rejected(entry: dict, path=None) -> None:
    target = _false_log(path)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(_json_safe(entry), ensure_ascii=False) + "\n")
    except OSError:
        pass


def _cooldown_load(path=None) -> dict:
    target = _cooldown_file(path)
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _cooldown_save(data: dict, path=None) -> None:
    target = _cooldown_file(path)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, target)
    except OSError:
        pass


def _alert_type(kind: str) -> str:
    return {"fire": "fire_smoke", "water_level": "water_level",
            "motion": "suspicious_motion",
            "camera_status": "camera_status"}.get(kind, kind)


def _cooldown_key(camera: str, kind: str) -> str:
    return f"{camera}:{_alert_type(kind)}" if camera else ""


def _cooldown_active(key: str, now: datetime.datetime, seconds: int, path=None) -> bool:
    if not key:
        return False
    data = _cooldown_load(path)
    raw = data.get(key)
    if not raw:
        return False
    try:
        last = datetime.datetime.fromisoformat(str(raw))
    except ValueError:
        return False
    return (now - last).total_seconds() < max(MIN_COOLDOWN_SECONDS, int(seconds))


def _cooldown_touch(key: str, now: datetime.datetime, path=None) -> None:
    if not key:
        return
    data = _cooldown_load(path)
    data[key] = now.isoformat(timespec="seconds")
    _cooldown_save(data, path)


def classify_fire(event, now=None) -> dict:
    """Klasifikasi event api. Mengembalikan status valid/tolak."""
    event = event or {}
    now = _now(now)
    kind = "fire"
    camera = _camera(event)
    site_id = _site(event)

    if _bool_flag(event, ("black_frame", "blank_frame", "corrupt", "corrupted", "glitch", "frame_error")):
        return _reject("CORRUPT_FRAME", event, now, {"kind": kind, "camera": camera, "site_id": site_id})
    if _bool_flag(event, ("glare", "static_glare", "reflection", "pantulan")):
        return _reject("GLARE", event, now, {"kind": kind, "camera": camera, "site_id": site_id})
    if _bool_flag(event, ("same_coordinate", "static_coordinate")) and not _bool_flag(event, ("area_growth", "growing_area", "growth")):
        return _reject("STATIC_GLARE", event, now, {"kind": kind, "camera": camera, "site_id": site_id})

    frames = _frames(event)
    if frames:
        confidences = [_confidence(f.get("confidence", event.get("confidence", 0.0))) for f in frames]
        frame_count = len(frames)
        timestamps = _timestamps(frames)
    else:
        confidences = [_confidence(event.get("confidence", 0.0))]
        frame_count = int(event.get("frame_count") or event.get("frames_count") or 1)
        confidences = confidences * max(1, frame_count) if frame_count > 1 else confidences
        timestamps = []
        # event boleh memberi daftar confidence
        if isinstance(event.get("confidences"), (list, tuple)):
            confidences = [_confidence(x) for x in event.get("confidences")]

    min_conf = _confidence(event.get("min_confidence", FIRE_CONFIDENCE_MIN))
    if frame_count < FIRE_MIN_FRAMES:
        return _reject("INSUFFICIENT_FRAMES", event, now, {"kind": kind, "camera": camera, "site_id": site_id})
    if any(c < min_conf for c in confidences[:frame_count]):
        return _reject("LOW_CONFIDENCE", event, now, {"kind": kind, "camera": camera, "site_id": site_id})
    if len(timestamps) >= 2:
        span = (max(timestamps) - min(timestamps)).total_seconds()
        if span > FIRE_MAX_SECONDS:
            return _reject("NOT_CONSECUTIVE", event, now, {"kind": kind, "camera": camera, "site_id": site_id})

    return {
        "ok": True,
        "accepted": True,
        "status": "ACCEPTED",
        "reason": "VALID_FIRE",
        "kind": kind,
        "camera": camera,
        "site_id": site_id,
        "level": None,
        "alert": True,
        "frames": frame_count,
        "confidence": min(confidences) if confidences else min_conf,
    }


def classify_water(event, now=None) -> dict:
    """Klasifikasi kenaikan air. Mengembalikan status valid/tolak."""
    event = event or {}
    now = _now(now)
    kind = "water_level"
    camera = _camera(event)
    site_id = _site(event)
    level = _level(event)

    if _bool_flag(event, ("black_frame", "blank_frame", "corrupt", "corrupted", "glitch", "frame_error")):
        return _reject("CORRUPT_FRAME", event, now, {"kind": kind, "camera": camera, "site_id": site_id})
    if _bool_flag(event, ("splash", "rain_ripple", "ripple", "unstable", "not_stable")):
        return _reject("UNSTABLE_WATER", event, now, {"kind": kind, "camera": camera, "site_id": site_id})
    if event.get("stable") is False:
        return _reject("UNSTABLE_WATER", event, now, {"kind": kind, "camera": camera, "site_id": site_id})
    if level is None:
        return _reject("INVALID_LEVEL", event, now, {"kind": kind, "camera": camera, "site_id": site_id})
    if level not in WATER_LEVELS:
        return _reject("INVALID_LEVEL", event, now, {"kind": kind, "camera": camera, "site_id": site_id})

    return {
        "ok": True,
        "accepted": True,
        "status": "ACCEPTED",
        "reason": "VALID_WATER",
        "kind": kind,
        "camera": camera,
        "site_id": site_id,
        "level": level,
        "alert": level == "BAHAYA",
    }


def evaluate(event, now=None, false_log_path=None, cooldown_path=None,
            cooldown_minutes=None, log=True, **kwargs) -> dict:
    """Validasi satu event bahaya dan terapkan cooldown."""
    event = event or {}
    now = _now(now or event.get("now"))
    kind = _event_kind(event)
    camera = _camera(event)
    site_id = _site(event)
    minutes = cooldown_minutes
    if minutes is None:
        minutes = event.get("cooldown_minutes", DEFAULT_COOLDOWN_MINUTES)
    try:
        minutes = int(minutes)
    except (TypeError, ValueError):
        minutes = DEFAULT_COOLDOWN_MINUTES

    if kind == "fire":
        result = classify_fire(event, now=now)
    elif kind == "water_level":
        result = classify_water(event, now=now)
    elif kind == "motion":
        result = {"ok": True, "accepted": True, "status": "ACCEPTED",
                  "reason": "VALID_MOTION", "kind": kind, "camera": camera,
                  "site_id": site_id, "level": None, "alert": True}
    elif kind == "camera_status":
        result = {"ok": True, "accepted": True, "status": "ACCEPTED",
                  "reason": "CAMERA_STATUS_CHANGE", "kind": kind, "camera": camera,
                  "site_id": site_id, "level": None, "alert": True}
    else:
        result = _reject("UNKNOWN_HAZARD", event, now, {"kind": kind, "camera": camera, "site_id": site_id})

    # Tambahkan now bila belum ada.
    if "now" not in result:
        result["now"] = now.isoformat(timespec="seconds")

    if not result.get("accepted"):
        if log:
            entry = {
                "timestamp": now.isoformat(timespec="seconds"),
                "camera": camera,
                "site_id": site_id,
                "kind": kind,
                "reason": result.get("reason"),
                "event": event,
            }
            _log_rejected(entry, false_log_path)
            result["logged"] = True
        return result

    # Cooldown per kamera per jenis alert, minimal 180 detik.
    cooldown_key = _cooldown_key(camera, kind)
    cooldown_seconds = max(MIN_COOLDOWN_SECONDS, minutes * 60)
    if _cooldown_active(cooldown_key, now, cooldown_seconds, cooldown_path):
        rejected = _reject("COOLDOWN", event, now, {"kind": kind, "camera": camera, "site_id": site_id})
        rejected["level"] = result.get("level")
        if log:
            entry = {
                "timestamp": now.isoformat(timespec="seconds"),
                "camera": camera,
                "site_id": site_id,
                "kind": kind,
                "reason": "COOLDOWN",
                "event": event,
            }
            _log_rejected(entry, false_log_path)
            rejected["logged"] = True
        return rejected

    if result.get("alert"):
        _cooldown_touch(cooldown_key, now, cooldown_path)

    result["logged"] = False
    return result


# Alias umum agar mudah dipakai oleh modul/pengujian lain.
def filter_event(*args, **kwargs):
    return evaluate(*args, **kwargs)


def validate_event(*args, **kwargs):
    return evaluate(*args, **kwargs)


def filter_hazard(*args, **kwargs):
    return evaluate(*args, **kwargs)


def process_event(*args, **kwargs):
    return evaluate(*args, **kwargs)


def process(*args, **kwargs):
    return evaluate(*args, **kwargs)


def is_false_alarm(event, *args, **kwargs) -> bool:
    result = evaluate(event, *args, **kwargs)
    return not bool(result.get("accepted"))


class HazardFilter:
    def __init__(self, cooldown_minutes=DEFAULT_COOLDOWN_MINUTES,
                 false_log_path=None, cooldown_path=None):
        self.cooldown_minutes = cooldown_minutes
        self.false_log_path = false_log_path
        self.cooldown_path = cooldown_path

    def evaluate(self, event, now=None, **kwargs):
        return evaluate(event, now=now, false_log_path=self.false_log_path,
                        cooldown_path=self.cooldown_path,
                        cooldown_minutes=self.cooldown_minutes, **kwargs)

    def filter_event(self, *args, **kwargs):
        return self.evaluate(*args, **kwargs)

    def is_false_alarm(self, event, *args, **kwargs):
        return is_false_alarm(event, *args, false_log_path=self.false_log_path,
                              cooldown_path=self.cooldown_path,
                              cooldown_minutes=self.cooldown_minutes, **kwargs)


def _wita(now=None) -> datetime.datetime:
    moment = _now(now)
    if moment.tzinfo is None:
        return moment.replace(tzinfo=WITA)
    return moment.astimezone(WITA)


def _wita_label(moment: datetime.datetime) -> str:
    return (f"{HARI_ID[moment.weekday()]}, {moment.day} "
            f"{BULAN_ID[moment.month - 1]} {moment.year}, "
            f"{moment.strftime('%H:%M')} WITA")


def _accuracy_value(event) -> str:
    event = event or {}
    custom = _norm_text(event.get("accuracy_text"))
    if custom:
        return custom
    raw = event.get("accuracy")
    if raw is None:
        raw = event.get("confidence")
    if raw is None:
        raw = event.get("confidence_pct")
    if raw is None:
        confs = [_confidence(f.get("confidence")) for f in _frames(event)
                 if f.get("confidence") is not None]
        raw = min(confs) if confs else None
    if raw is None:
        return "belum terbaca"
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return "belum terbaca"
    if 0 < value <= 1:
        value *= 100
    return f"{round(value)}%"


def _camera_online(event) -> bool:
    event = event or {}
    flag = event.get("online")
    if isinstance(flag, bool):
        return flag
    raw = _norm_text(event.get("camera_status") or event.get("state")
                     or event.get("status") or event.get("connection")
                     or event.get("alert_type")).upper()
    return raw in ("ONLINE", "ON", "HIDUP", "CONNECTED", "AKTIF", "PULIH",
                   "RECOVERED", "ONLINE_KEMBALI")


def build_emergency_message(event, now=None) -> str:
    """Card alert Agent Oyyo (4 jenis) dengan WITA realtime dan Unicode escape."""
    event = event or {}
    kind = _event_kind(event)
    if kind not in ("fire", "water_level", "motion", "camera_status"):
        kind = "fire" if "fire" in kind else "water_level"
    camera = _camera(event) or "kamera"
    site_id = _site(event) or "site"
    moment = _wita(now or event.get("now"))
    when = _wita_label(moment)
    greet = random.choice(GREETING_TITLES)
    accuracy = _accuracy_value(event)

    if kind == "fire":
        header = ("\U0001f6a8\U0001f525 "
                  "PERINGATAN DARURAT: API & ASAP TERDETEKSI!")
        lead = (f"{greet}! Oyyo mendeteksi indikasi api/asap di lokasi, "
                "segera cek visual terlampir!")
        details = [
            f"\U0001f4cd Site: {site_id}",
            f"\U0001f4f9 Kamera: {camera}",
            f"\U0001f552 Waktu: {when}",
            "\U0001f525 Status: BAHAYA (Indikasi Api & Asap)",
            f"\U0001f3af Akurasi Deteksi: {accuracy}",
            "",
            "\U0001f4a1 Saran Oyyo: Segera periksa titik kamera dan pastikan "
            "sumber listrik atau kompor aman.",
            f"\U0001f3ac Balas \"klip {camera}\" untuk minta video 15 detik.",
        ]
    elif kind == "water_level":
        header = "\U0001f6a8\U0001f30a PERINGATAN LEVEL AIR MENINGKAT!"
        lead = (f"{greet}! Oyyo mendeteksi permukaan air naik melewati batas "
                "normal, segera cek visual terlampir!")
        details = [
            f"\U0001f4cd Site: {site_id}",
            f"\U0001f4f9 Kamera: {camera}",
            f"\U0001f552 Waktu: {when}",
            "\U0001f4a7 Level Air: SIAGA TINGGI (Melewati Garis Batas)",
            f"\U0001f3af Akurasi Deteksi: {accuracy}",
            "",
            "\U0001f4a1 Saran Oyyo: Cek saluran pembuangan air dan amankan "
            "barang elektronik di lantai bawah ya.",
            f"\U0001f3ac Balas \"klip {camera}\" untuk minta video 15 detik.",
        ]
    elif kind == "motion":
        label = _norm_text(event.get("label") or event.get("object")
                          or event.get("objek") or event.get("object_label")
                          or "Gerakan mencurigakan")
        header = "\u26a0\ufe0f\U0001f441\ufe0f DETEKSI GERAKAN MENCURIGAKAN"
        lead = (f"{greet}! Oyyo mendeteksi pergerakan mencurigakan di area "
                "pengawasan, segera cek visual terlampir!")
        details = [
            f"\U0001f4cd Site: {site_id}",
            f"\U0001f4f9 Kamera: {camera}",
            f"\U0001f552 Waktu: {when}",
            f"\U0001f3af Objek Terdeteksi: {label} (Akurasi {accuracy})",
            "",
            "\U0001f4a1 Saran Oyyo: Cek tangkapan layar dan pastikan area "
            "pengawasan aman.",
            f"\U0001f3ac Balas \"klip {camera}\" untuk minta video 15 detik.",
        ]
    else:
        online = _camera_online(event)
        if online:
            header = "\u2705\U0001f4f9 STATUS KONEKSI KAMERA PULIH"
            lead = f"{greet}! Oyyo mengabarkan koneksi kamera sudah pulih."
            details = [
                f"\U0001f4cd Site: {site_id}",
                f"\U0001f4f9 Perangkat: {camera}",
                f"\U0001f552 Waktu: {when}",
                "\u2705 Status: ONLINE KEMBALI",
                "",
                "\U0001f4a1 Saran Oyyo: Pemantauan aktif kembali, tidak perlu "
                "tindakan tambahan.",
            ]
        else:
            header = "\u26a0\ufe0f\U0001f4f9 STATUS KONEKSI KAMERA BERUBAH"
            lead = f"{greet}! Oyyo mendeteksi koneksi kamera terputus."
            details = [
                f"\U0001f4cd Site: {site_id}",
                f"\U0001f4f9 Perangkat: {camera}",
                f"\U0001f552 Waktu: {when}",
                "\u274c Status: OFFLINE (Aliran RTSP terputus)",
                "",
                "\U0001f4a1 Saran Oyyo: Periksa adaptor daya dan koneksi "
                "jaringan kamera.",
            ]

    return "\n".join([header, lead, "", *details])


# Alias pesan.
emergency_text = build_emergency_message
build_alert = build_emergency_message
alert_text = build_emergency_message


def send_emergency_alert(event, client, access=None, snapshot_path=None,
                         now=None, owner_chat_ids=None, client_chat_ids=None) -> dict:
    """Kirim peringatan darurat ke klien pemilik site dan tembusan Owner."""
    event = event or {}
    if event.get("accepted") is True or event.get("alert") is True or str(event.get("status", "")).upper() == "ACCEPTED":
        evaluation = {"accepted": True, "alert": True}
    else:
        evaluation = evaluate(event, now=now, log=False)
    if not evaluation.get("accepted") or not evaluation.get("alert"):
        return {"ok": False, "reason": "NOT_EMERGENCY", "sent": 0}

    site_id = _site(event) or evaluation.get("site_id")
    camera = _camera(event) or evaluation.get("camera")
    text = build_emergency_message(event, now=now)

    recipients = []
    if access is not None:
        try:
            for record in access.records():
                if record.get("role") == "owner":
                    recipients.append(record["chat_id"])
                elif site_id and record.get("site_id") == site_id:
                    recipients.append(record["chat_id"])
        except Exception:
            recipients = []
    if not recipients:
        if owner_chat_ids is not None:
            recipients.extend(str(x) for x in owner_chat_ids)
        if client_chat_ids is not None:
            recipients.extend(str(x) for x in client_chat_ids)
    if not recipients and access is None:
        # fallback: kirim ke semua pemilik site yang cocok tidak diketahui.
        pass

    # Hilangkan duplikat sambil menjaga urutan.
    seen = set()
    unique = []
    for chat_id in recipients:
        key = str(chat_id)
        if key and key not in seen:
            seen.add(key)
            unique.append(key)

    sent = 0
    send_as_text = _event_kind(event) == "camera_status"
    for chat_id in unique:
        try:
            if (not send_as_text and snapshot_path
                    and Path(snapshot_path).exists()
                    and hasattr(client, "send_photo")):
                response = client.send_photo(
                    chat_id, snapshot_path, caption=text[:CAPTION_MAX_CHARS])
            else:
                response = client.send_message(chat_id, text)
            if isinstance(response, dict) and response.get("ok"):
                sent += 1
            elif response is True:
                sent += 1
        except Exception:
            continue
    return {"ok": sent > 0, "sent": sent, "recipients": unique, "text": text}


# Alias pengiriman.
push_alert = send_emergency_alert
dispatch_alert = send_emergency_alert
notify_emergency = send_emergency_alert
send_alert = send_emergency_alert
emergency_alert = send_emergency_alert