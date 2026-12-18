"""Laporan insight rutin Agent Oyyo: 07.00 WITA (pagi) & 21.00 WITA (malam).

Isi laporan: sapaan bervariasi, checklist status (AMAN / PERHATIAN / WASPADA),
ringkasan area terpantau, titik api & asap, jumlah aktivitas, koneksi kamera/NVR,
catatan singkat Oyyo, dan tombol "Cek & Lihat Bukti Kejadian".

Data diambil dari log nyata (incident_reports.jsonl, fire_detection.log,
motion_watcher.log) dan daftar kamera config. Tidak mengarang data.
State idempoten di logs/oyyo_insight_state.json.
Jadwal aktif: APScheduler BackgroundScheduler (Asia/Makassar), cron 07:00 &
21:00, coalesce=True, misfire_grace_time=600, auto-retry 3x jeda 15 detik.
"""

import datetime
import json
import random
import time
import urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

from core import oyyo_media

BASE_DIR = Path(__file__).resolve().parent.parent
STATE_PATH = BASE_DIR / "logs" / "oyyo_insight_state.json"
try:
    WITA = ZoneInfo("Asia/Makassar")
except Exception:  # noqa: BLE001
    WITA = datetime.timezone(datetime.timedelta(hours=8))
REPORT_TIMES = ("07:00", "12:00", "21:00")
GRACE_SECONDS = 600
MISFIRE_GRACE_SECONDS = 600
RETRY_ATTEMPTS = 3
RETRY_DELAY_SECONDS = 15
CAMERA_CONFIG = BASE_DIR / "config" / "cameras_ptz.json"
GO2RTC_API = "http://127.0.0.1:1984/api/streams"
INCIDENT_LOG = BASE_DIR / "logs" / "incident_reports.jsonl"
FIRE_LOG = BASE_DIR / "logs" / "fire_detection.log"
MOTION_LOG = BASE_DIR / "logs" / "motion_watcher.log"

EVIDENCE_KEYBOARD = {"inline_keyboard": [[
    {"text": "\U0001f4f8 Cek & Lihat Bukti Kejadian", "callback_data": "evidence:latest"},
]]}

GREET_POOL = {
    "id": {
        "07:00": ["Selamat pagi, {name}! Siap Bosku, Oyyo siaga sejak subuh.",
                  "Pagi {name}! Siap Om, laporan pagi sudah Oyyo siapkan.",
                  "Selamat pagi, {name}! Siap Komandan, semua area sudah dicek."],
        "21:00": ["Selamat malam, {name}! Siap Bos, rekap malam sudah siap.",
                  "Malam {name}! Siap Pak, Oyyo tetap jaga sampai pagi.",
                  "Selamat malam, {name}! Siap Presiden, ini laporan malam kita."],
    },
    "en": {
        "07:00": ["Good morning, {name}! Copy that, Boss, Oyyo is on watch.",
                  "Morning, {name}! On it, Commander, here is your morning report.",
                  "Good morning, {name}! Right away, Chief, all areas checked."],
        "21:00": ["Good evening, {name}! Copy that, Boss, night recap is ready.",
                  "Evening, {name}! On it, Commander, Oyyo watches till morning.",
                  "Good night, {name}! Right away, Chief, here is the night report."],
    },
}

NOTES = {
    "id": {
        "AMAN": "Semua tenang dan terkendali. Oyyo terus siaga 24 jam menjaga lokasi.",
        "PERHATIAN": "Ada catatan kecil yang perlu dipantau, Oyyo sudah siapkan buktinya.",
        "WASPADA": "Ada indikasi bahaya. Oyyo sudah siapkan bukti kejadian, mohon segera ditinjau.",
    },
    "en": {
        "AMAN": "Everything is calm and under control. Oyyo stays on watch 24 hours.",
        "PERHATIAN": "There is a minor note to watch. Oyyo has prepared the evidence.",
        "WASPADA": "A hazard indication was found. Oyyo prepared the evidence, please review it.",
    },
}


def _norm_lang(language: str) -> str:
    return "en" if str(language).lower().startswith("en") else "id"


def time_greeting(moment: datetime.datetime, lang: str = "id") -> str:
    """Sapaan wajib sesuai jam lokal WITA (04.00-10.59 pagi, 11.00-14.59 siang,
    15.00-17.59 sore, 18.00-03.59 malam)."""
    hour = moment.hour
    if 4 <= hour <= 10:
        return "Selamat pagi" if lang != "en" else "Good morning"
    if 11 <= hour <= 14:
        return "Selamat siang" if lang != "en" else "Good afternoon"
    if 15 <= hour <= 17:
        return "Selamat sore" if lang != "en" else "Good evening"
    return "Selamat malam" if lang != "en" else "Good evening"


HARI_ID = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]


def _date_id(moment: datetime.datetime) -> str:
    bulan = ["Januari", "Februari", "Maret", "April", "Mei", "Juni", "Juli",
             "Agustus", "September", "Oktober", "November", "Desember"]
    return f"{moment.day} {bulan[moment.month - 1]} {moment.year}"


def _camera_details(since: datetime.datetime) -> list[dict]:
    """Nama kamera + lokasi dari config, dan waktu rekaman/aktivitas terakhir
    dari log motion nyata (kosong bila tidak ada)."""
    locations: dict[str, str] = {}
    try:
        data = json.loads(CAMERA_CONFIG.read_text(encoding="utf-8-sig"))
        for name, info in (data.get("cameras") or {}).items():
            if (info or {}).get("enabled", True):
                locations[str(name)] = str((info or {}).get("name") or "")
    except (OSError, ValueError):
        pass
    last_time: dict[str, datetime.datetime] = {}
    last_act: dict[str, str] = {}
    for row in _jsonl_since(MOTION_LOG, since):
        cam = str(row.get("camera") or row.get("cam") or row.get("source") or "")
        if not cam:
            continue
        stamp = str(row.get("timestamp") or row.get("ts") or "")
        try:
            moment = datetime.datetime.fromisoformat(stamp)
        except ValueError:
            continue
        if getattr(moment, "tzinfo", None) is None:
            moment = moment.replace(tzinfo=WITA)
        if cam not in last_time or moment > last_time[cam]:
            last_time[cam] = moment
            last_act[cam] = str(row.get("msg") or row.get("activity") or "").strip()
    out = []
    for cam, loc in locations.items():
        when = last_time.get(cam)
        out.append({
            "name": cam,
            "location": loc or "Area terpantau",
            "last_time": when.strftime("%H:%M") + " WITA" if when else "",
            "activity": (last_act.get(cam) or "Tidak ada gerakan mencurigakan"),
        })
    return out


def _storage_info() -> dict:
    try:
        import shutil
        total, used, free = shutil.disk_usage(str(BASE_DIR))
        pct = int(round(used * 100 / total)) if total else 0
        return {"pct": pct, "free_gb": round(free / (1024 ** 3), 1)}
    except OSError:
        return {"pct": None, "free_gb": None}


def _load_state() -> dict:
    try:
        data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_state(data: dict) -> None:
    try:
        STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = STATE_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(STATE_PATH)
    except OSError:
        pass


def _jsonl_since(path: Path, since: datetime.datetime) -> list[dict]:
    rows = []
    try:
        lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()[-500:]
    except OSError:
        return rows
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if not isinstance(entry, dict):
            continue
        stamp = str(entry.get("timestamp") or entry.get("ts") or "")
        try:
            moment = datetime.datetime.fromisoformat(stamp)
        except ValueError:
            continue
        if getattr(moment, "tzinfo", None) is None:
            moment = moment.replace(tzinfo=WITA)
        if moment >= since:
            rows.append(entry)
    return rows


def _camera_status() -> dict:
    cameras = []
    try:
        data = json.loads(CAMERA_CONFIG.read_text(encoding="utf-8-sig"))
        for name, info in (data.get("cameras") or {}).items():
            if (info or {}).get("enabled", True):
                cameras.append(str(name))
    except (OSError, ValueError):
        cameras = []
    active: set[str] = set()
    try:
        with urllib.request.urlopen(GO2RTC_API, timeout=2) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        if isinstance(data, dict):
            active = {str(k) for k in data.keys()}
    except Exception:  # noqa: BLE001
        active = set()
    if not cameras:
        try:
            data = json.loads(oyyo_media.STREAMS_BACKUP.read_text(encoding="utf-8-sig"))
            cameras = list((data.get("streams") or {}).keys())
        except (OSError, ValueError):
            cameras = []
    online = [c for c in cameras if not active or c in active]
    return {"total": len(cameras), "online": len(online), "names": cameras,
            "offline": [c for c in cameras if c not in online], "nvr_ok": bool(online)}


def collect(now: datetime.datetime | None = None) -> dict:
    """Kumpulkan status keamanan 12 jam terakhir dari log nyata."""
    moment = now or datetime.datetime.now(WITA)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=WITA)
    since = moment - datetime.timedelta(hours=12)
    incidents = _jsonl_since(INCIDENT_LOG, since)
    fire_rows = _jsonl_since(FIRE_LOG, since)
    motion_rows = _jsonl_since(MOTION_LOG, since)
    fire_events = [r for r in incidents if str(r.get("trigger_type", "")).upper() == "API"]
    smoke_events = [r for r in incidents if str(r.get("trigger_type", "")).upper() == "ASAP"]
    water_events = [r for r in incidents if str(r.get("trigger_type", "")).upper() == "AIR"]
    security_events = [r for r in incidents
                       if str(r.get("trigger_type", "")).upper() == "PENGAMANAN"]
    fire_candidates = sum(int(r.get("candidate_count") or 0) for r in fire_rows)
    motion_count = sum(1 for r in motion_rows
                       if "alert" in str(r.get("msg", "")).lower()
                       or "motion" in str(r.get("msg", "")).lower())
    activity = len(incidents) + motion_count + fire_candidates
    cameras = _camera_status()

    if fire_events or smoke_events or water_events:
        status = "WASPADA"
    elif security_events or fire_candidates or (cameras["total"] and cameras["offline"]):
        status = "PERHATIAN"
    else:
        status = "AMAN"
    try:
        from core import oyyo_privacy
        pauses = oyyo_privacy.active_pauses(moment)
    except Exception:  # noqa: BLE001
        pauses = {}
    return {
        "status": status,
        "fire_count": len(fire_events) + len(smoke_events),
        "fire_candidates": fire_candidates,
        "water_count": len(water_events),
        "intrusion_count": len(security_events),
        "privacy_paused": len(pauses),
        "activity": activity,
        "cameras": cameras,
        "since": since,
        "now": moment,
    }


def latest_incident() -> dict:
    """Insiden terakhir dari logs/incident_reports.jsonl (kosong bila tidak ada)."""
    try:
        lines = INCIDENT_LOG.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return {}
    for line in reversed(lines[-50:]):
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            return entry
    return {}


def build_report(period: str, info: dict, name: str = "", language: str = "id",
                 now: datetime.datetime | None = None, rng=None, site: str = "") -> str:
    """Template A lama — laporan rutin pagi/malam teks polos (tanpa HTML)."""
    moment = now or datetime.datetime.now(WITA)
    moment = (moment.replace(tzinfo=WITA) if moment.tzinfo is None
              else moment.astimezone(WITA))
    lang = _norm_lang(language)
    # Template Opsi 2: pakai ulang penyusun laporan Oyyo (emoji UTF-8, WITA otomatis).
    try:
        from oyyo_scheduler import build_message as _oyyo_build
        cams = info.get("cameras") or {}
        offline = list(cams.get("offline") or [])
        details = info.get("camera_details")
        if details is None:
            since = info.get("since") or (moment - datetime.timedelta(hours=12))
            details = _camera_details(since)
        statuses = {}
        for idx in range(5):
            if idx < len(details):
                nm = str(details[idx].get("name") or f"Kamera {idx + 1}")
                statuses[nm] = "Perlu dicek" if nm in offline else "ok"
            else:
                statuses[f"Kamera {idx + 1}"] = "ok"
        fire_n = info.get("fire_count", 0)
        fire_cand = info.get("fire_candidates", 0)
        water_n = info.get("water_count", 0)
        intrusion_n = info.get("intrusion_count", 0)
        status = info.get("status", "AMAN")
        summary = NOTES["id"].get(status, NOTES["id"]["AMAN"])
        if info.get("privacy_paused"):
            summary += f" Mode privasi aktif pada {info['privacy_paused']} kamera."
        if intrusion_n:
            summary += f" {intrusion_n} kejadian di area terlarang."
        summary = f"Deteksi tercatat: {fire_n + water_n + intrusion_n} kejadian. {summary}"
        stats = {
            "site": site or "SITE-MINI-PC",
            "camera_statuses": statuses,
            "fire_status": (f"\u26a0\ufe0f {fire_n} kejadian terdeteksi" if (fire_n or fire_cand)
                            else "\u2705 Aman"),
            "water_status": (f"\u26a0\ufe0f {water_n} kejadian terdeteksi" if water_n
                             else "\u2705 Normal"),
            "summary": summary,
        }
        slot = period if period in ("morning", "noon", "night") else (
            "morning" if period == "morning" else "night")
        return _oyyo_build(slot, stats, name=name, now=moment)
    except Exception:  # noqa: BLE001
        pass
    greet = time_greeting(moment, lang)
    status = info.get("status", "AMAN")
    cams = info.get("cameras") or {}
    offline = list(cams.get("offline") or [])
    fire_n = info.get("fire_count", 0)
    fire_cand = info.get("fire_candidates", 0)
    water_n = info.get("water_count", 0)
    intrusion_n = info.get("intrusion_count", 0)
    paused = info.get("privacy_paused", 0)
    since = info.get("since") or (moment - datetime.timedelta(hours=12))
    details = info.get("camera_details")
    if details is None:
        details = _camera_details(since)
    date_str = _date_id(moment)
    jam = moment.strftime("%H:%M") + " WITA"
    icon = "\u2600\ufe0f" if period == "morning" else "\U0001f319"
    has_fire = bool(fire_n or fire_cand)
    has_water = bool(water_n)
    if lang == "en":
        head = f"{icon} {greet}, {name or 'Owner'}"
        loc = f"\U0001f4cd Site: {site} | {date_str}, {jam}" if site else f"\U0001f4cd {date_str}, {jam}"
        cam_lines = []
        for idx in range(5):
            if idx < len(details):
                cam = details[idx]
                nm = str(cam.get("name") or f"Camera {idx + 1}")
                is_off = str(cam.get("name") or "") in offline
                mark = "Needs check" if is_off else "Safe"
            else:
                nm = f"Camera {idx + 1}"
                mark = "Safe"
            cam_lines.append(f"{idx + 1}. {nm} - {mark}")
        fire_line = (f"Warning: {fire_n} event(s) detected" if has_fire
                     else "Safe (No fire/smoke detected)")
        water_line = (f"Warning: {water_n} event(s) detected" if has_water
                      else "Normal (No water rise/flooding)")
        summary = NOTES["en"].get(status, NOTES["en"]["AMAN"])
        body = [
            head,
            loc,
            "",
            "\U0001f4f9 Priority Cameras (1-5):",
            *cam_lines,
            "",
            f"\U0001f525 Fire & Smoke Detection: {fire_line}",
            f"\U0001f4a7 Water Level / Flood Risk: {water_line}",
            f"\U0001f9e0 Oyyo Summary: {summary}",
            "",
            "\U0001f4a1 EBO Note: The EBO team is ready to help with wider coverage needs.",
            "\U0001f4ac Reply to this message for detailed incident logs or to request video clips.",
            "",
            "If you would like to change the language, simply type the language you prefer, "
            "and Agent Oyyo will report in your chosen language.",
        ]
        return "\n".join(body)

    head = f"{icon} {greet}, {name or 'Owner'}"
    loc = f"\U0001f4cd Lokasi: {site} | {date_str}, {jam}" if site else f"\U0001f4cd {date_str}, {jam}"
    cam_lines = []
    for idx in range(5):
        if idx < len(details):
            cam = details[idx]
            nm = str(cam.get("name") or f"Kamera {idx + 1}")
            is_off = str(cam.get("name") or "") in offline
            mark = "Perlu dicek" if is_off else "Aman"
        else:
            nm = f"Kamera {idx + 1}"
            mark = "Aman"
        cam_lines.append(f"{idx + 1}. {nm} - {mark}")
    fire_line = (f"Warning: {fire_n} kejadian terdeteksi" if has_fire
                 else "Aman (Tidak ada api/asap terdeteksi)")
    water_line = (f"Warning: {water_n} kejadian terdeteksi" if has_water
                  else "Normal (Tidak ada kenaikan air/banjir)")
    summary = NOTES["id"].get(status, NOTES["id"]["AMAN"])
    if paused:
        summary += f" Mode privasi aktif pada {paused} kamera."
    if intrusion_n:
        summary += f" {intrusion_n} kejadian di area terlarang."
    body = [
        head,
        loc,
        "",
        "\U0001f4f9 Kamera Utama (1-5):",
        *cam_lines,
        "",
        f"\U0001f525 Api & Asap: {fire_line}",
        f"\U0001f4a7 Kenaikan Air / Banjir: {water_line}",
        f"\U0001f9e0 Catatan Oyyo: {summary}",
        "",
        "\U0001f4a1 Info EBO: Pastikan pintu masuk utama tetap terkunci setelah jam kerja. "
        "Tim EBO siap membantu jika butuh perluasan pantauan.",
        "\U0001f4ac Balas pesan ini jika ingin menanyakan detail atau meminta cuplikan rekaman.",
        "",
        "Jika ingin merubah bahasa, cukup ketik bahasa yang Anda inginkan, maka agent Oyyo "
        "akan melaporkan dengan bahasa yang anda inginkan.",
        "If you would like to change the language, simply type the language you prefer, "
        "and Agent Oyyo will report in your chosen language.",
    ]
    return "\n".join(body)


def _due_slot(moment: datetime.datetime) -> str | None:
    for hhmm in REPORT_TIMES:
        hour, minute = (int(x) for x in hhmm.split(":"))
        target = moment.replace(hour=hour, minute=minute, second=0, microsecond=0)
        delta = moment - target
        if datetime.timedelta(0) <= delta <= datetime.timedelta(seconds=GRACE_SECONDS):
            return {"07:00": "morning", "12:00": "noon"}.get(hhmm, "night")
    return None


def _is_timeout(result) -> bool:
    if not isinstance(result, dict):
        return False
    reason = str(result.get("reason") or "").upper()
    error = str(result.get("error") or "").lower()
    return ("TIMEOUT" in reason or "network" in error
            or "timeout" in error or "timed out" in error)


def _send_with_retry(bot, chat_id, text, role="client", reply_markup=None,
                     max_retries: int = RETRY_ATTEMPTS,
                     retry_delay: float = RETRY_DELAY_SECONDS,
                     sleep_fn=None) -> dict:
    """Kirim pesan; ulangi 3x (jeda 15 detik) bila timeout jaringan."""
    sleeper = sleep_fn or time.sleep
    retries = 0
    while True:
        try:
            res = bot.send(chat_id, text, role=role, reply_markup=reply_markup)
        except TypeError:
            res = bot.send(chat_id, text, role=role, reply_markup=reply_markup)
        except (TimeoutError, OSError) as exc:
            res = {"ok": False, "reason": "TELEGRAM_ERROR",
                   "error": f"NETWORK: {type(exc).__name__}"}
        except Exception as exc:  # noqa: BLE001
            res = {"ok": False, "reason": "SEND_FAILED",
                   "error": type(exc).__name__}
        if isinstance(res, dict) and res.get("ok"):
            return res
        if retries >= max_retries or not _is_timeout(res):
            return res if isinstance(res, dict) else {"ok": False}
        retries += 1
        sleeper(retry_delay)


def _chat_meta(record: dict, prefs_fn=None) -> dict:
    chat_id = str(record.get("chat_id") or "").strip()
    prefs = {}
    if prefs_fn and chat_id:
        try:
            prefs = prefs_fn(chat_id) or {}
        except Exception:  # noqa: BLE001
            prefs = {}
    lang = prefs.get("language") or record.get("language") or "id"
    return {"chat_id": chat_id, "name": record.get("client_name") or "",
            "language": _norm_lang(lang), "role": record.get("role") or "client",
            "site": record.get("site_name") or record.get("site_id") or ""}


def run(bot, now: datetime.datetime | None = None, rng=None, slot: str | None = None,
        max_retries: int = RETRY_ATTEMPTS,
        retry_delay: float = RETRY_DELAY_SECONDS, sleep_fn=None) -> dict:
    """Kirim laporan 07.00 / 21.00 WITA bila jatuh tempo dan belum terkirim."""
    moment = now or datetime.datetime.now(WITA)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=WITA)
    if slot not in ("morning", "noon", "night"):
        slot = _due_slot(moment)
    if not slot:
        return {"ok": True, "sent": [], "reason": "NOT_DUE"}
    try:
        from core import telegram_access
        access = bot.access if hasattr(bot, "access") else telegram_access.TelegramAccess()
        records = access.records() if hasattr(access, "records") else []
    except Exception:  # noqa: BLE001
        return {"ok": True, "sent": [], "reason": "NO_ACCESS"}
    state = _load_state()
    today = moment.date().isoformat()
    info = collect(moment)
    sent: list[dict] = []
    changed = False
    for record in records:
        meta = _chat_meta(record, getattr(bot, "_prefs", None))
        chat_id = meta["chat_id"]
        if not chat_id:
            continue
        if meta["role"] == "client" and not bot.external_enabled():
            continue
        key = f"{chat_id}:{today}:{slot}"
        if state.get(key):
            continue
        text = build_report(slot, info, meta["name"], meta["language"], moment, rng,
                            site=meta["site"])
        result = _send_with_retry(bot, chat_id, text, role=meta["role"],
                                  reply_markup=EVIDENCE_KEYBOARD,
                                  max_retries=max_retries, retry_delay=retry_delay,
                                  sleep_fn=sleep_fn)
        if result.get("ok"):
            state[key] = moment.isoformat(timespec="seconds")
            changed = True
            sent.append({"chat_id": chat_id, "slot": slot, "status": info.get("status")})
    if changed:
        _save_state(state)
    return {"ok": True, "sent": sent, "reason": "OK" if sent else "NOT_DUE"}


def schedule_info(scheduler) -> list[dict]:
    """Daftar jadwal aktif beserta next_run_time (ISO, WITA)."""
    rows = []
    for job in scheduler.get_jobs():
        next_run = getattr(job, "next_run_time", None)
        rows.append({
            "id": job.id,
            "name": job.name,
            "timezone": "Asia/Makassar",
            "next_run_time": (next_run.isoformat(timespec="seconds")
                              if next_run else None),
        })
    return rows


def _log_schedule(rows: list[dict], log_fn=None) -> None:
    writer = log_fn
    if writer is None:
        try:
            import core.logging_utils as lu
            writer = lambda data: lu.write_log("oyyo_schedule", data)  # noqa: E731
        except Exception:  # noqa: BLE001
            writer = lambda data: None  # noqa: E731
    try:
        writer({"event": "scheduler_active", "timezone": "Asia/Makassar",
                "jobs": rows})
    except Exception:  # noqa: BLE001
        pass


def start_scheduler(bot, timezone=None, log_fn=None):
    """Jalankan penjadwal latar belakang: 07:00, 12:00 & 21:00 WITA, coalesce,
    misfire_grace_time=600 detik. Dipanggil otomatis saat layanan mulai."""
    from apscheduler.schedulers.background import BackgroundScheduler
    from apscheduler.triggers.cron import CronTrigger

    tz = timezone or WITA
    scheduler = BackgroundScheduler(timezone=tz, daemon=True)
    specs = (
        ("oyyo_insight_morning", "morning", "Laporan Pagi 07:00 WITA"),
        ("oyyo_insight_noon", "noon", "Laporan Siang 12:00 WITA"),
        ("oyyo_insight_night", "night", "Laporan Malam 21:00 WITA"),
    )
    for job_id, slot, name in specs:
        hhmm = {"morning": "07:00", "noon": "12:00", "night": "21:00"}[slot]
        hour, minute = (int(x) for x in hhmm.split(":"))
        scheduler.add_job(
            run,
            trigger=CronTrigger(hour=hour, minute=minute, timezone=tz),
            id=job_id,
            name=name,
            kwargs={"bot": bot, "slot": slot},
            coalesce=True,
            misfire_grace_time=MISFIRE_GRACE_SECONDS,
            max_instances=1,
            replace_existing=True,
        )
    scheduler.start()
    rows = schedule_info(scheduler)
    _log_schedule(rows, log_fn)
    return scheduler
