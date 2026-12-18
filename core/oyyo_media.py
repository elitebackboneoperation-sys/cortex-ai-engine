"""Permintaan foto/klip dan rekaman lampau lewat Agen Oyyo.

Mode Hybrid:
- Template manual presisi detik: ``rekaman xiaomi_cam1 2026-12-15 22:23:15``
  atau form berlabel ``Kamera: ... Tanggal: ... Jam: ... Menit: ... Detik: ...``.
- Bahasa bebas natural: ``minta rekaman xiaomi_cam1 15 desember jam 10 malam
  lewat 23 menit`` atau ``2 hari lalu jam 22:23:10``.
- Jam ambigu tanpa keterangan pagi/siang/sore/malam tidak ditebak; modul
  meminta klarifikasi.

Pengamanan:
- Batas riwayat maksimal 14 hari dari waktu realtime WITA.
- Kamera divalidasi terhadap daftar kamera yang diizinkan untuk pengirim.
- Klip lampau dipotong dari (target - 5 detik), durasi 30-35 detik, ukuran
  akhir harus di bawah 45 MB, dan berkas sementara dihapus setelah dikirim.
- Modul ini tidak mengirim ke Telegram.
"""

import datetime
import difflib
import json
import os
import re
import shutil
import subprocess
import tempfile
import urllib.request
from pathlib import Path
try:
    from zoneinfo import ZoneInfo
    WITA = ZoneInfo("Asia/Makassar")
except Exception:  # noqa: BLE001
    WITA = datetime.timezone(datetime.timedelta(hours=8))

import core.logging_utils as lu
from core import cctv_control, media_clip
from core.log_format import clean

BASE_DIR = Path(__file__).resolve().parent.parent
PTZ_CONFIG = BASE_DIR / "config" / "cameras_ptz.json"
STREAMS_BACKUP = BASE_DIR / "config" / "go2rtc_streams_backup.json"
FRAME_DIR = BASE_DIR / "reports" / "frames"
GO2RTC_FRAME = "http://127.0.0.1:1984/api/frame.jpeg?src={camera}"
MAX_CLIP_SECONDS = 15
MIN_CLIP_SECONDS = 12
DEFAULT_CLIP_SECONDS = 12
MAX_BYTES = 20 * 1024 * 1024
ARCHIVE_WINDOW_MINUTES = 5
MAX_HISTORY_DAYS = 14
PRE_ROLL_SECONDS = 5
HISTORY_CLIP_SECONDS = 32
HISTORY_MIN_SECONDS = 30
HISTORY_MAX_SECONDS = 35
HISTORY_MAX_BYTES = 45 * 1024 * 1024
RANGE_MAX_SECONDS = 120
LOG_NAME = "oyyo_telegram"
USER_AGENT = "CortexCam-Oyyo/1.0"
_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
NO_WINDOW = 0x08000000 if os.name == "nt" else 0

_CLOCK_WORD_RE = re.compile(
    r"\bjam\s*(\d{1,2})"
    r"(?:\s*[:.]\s*(\d{2})(?:\s*[:.]\s*(\d{2}))?)?"
    r"(?:\s+(pagi|siang|sore|malam|subuh|dini\s+hari))?"
    r"(?:\s+lewat\s+(\d{1,2})(?:\s*menit)?"
    r"(?:\s+(\d{1,2})\s*detik)?)?",
    re.IGNORECASE,
)
_CLOCK_COLON_RE = re.compile(r"(?<![\d:])(\d{1,2}):(\d{2})(?::(\d{2}))?(?![\d:])")
_FULL_DATETIME_RE = re.compile(
    r"\b(\d{4})-(\d{1,2})-(\d{1,2})[ T](\d{1,2}):(\d{2})(?::(\d{2}))?\b",
    re.IGNORECASE,
)
_FORM_FIELD_RE = re.compile(
    r"\b(kamera|tanggal|jam|menit|detik)\s*[:=]\s*(.*?)"
    r"(?=(?:\s+(?:kamera|tanggal|jam|menit|detik)\s*[:=])|[\n;,]|$)",
    re.IGNORECASE,
)
_CAM_TOKEN_RE = re.compile(r"\b([a-z]{3,})[_-]?cam\s*(\d{1,2})\b", re.IGNORECASE)
_CAM_NUM_RE = re.compile(r"(?:kamera|cam|cctv)\s*(\d{1,2})\b", re.IGNORECASE)
_RANGE_RE = re.compile(
    r"(?<![\d:])(\d{1,2}):(\d{2})(?::(\d{2}))?"
    r"\s*(?:-|\u2013|\u2014|sampai|s/d)\s*"
    r"(\d{1,2}):(\d{2})(?::(\d{2}))?(?![\d:])",
    re.IGNORECASE,
)
_DMY_DASH_RE = re.compile(r"\b(\d{1,2})-(\d{1,2})-(\d{4})\b")
_CLIP_WORDS = ("klip", "clip", "video", "potongan", "potong", "rekam")
_PHOTO_WORDS = ("foto", "photo", "snapshot", "gambar", "capture", "screenshot")
_MONTHS = {
    "januari": 1, "january": 1, "jan": 1,
    "februari": 2, "february": 2, "feb": 2,
    "maret": 3, "march": 3, "mar": 3,
    "april": 4, "apr": 4,
    "mei": 5, "may": 5,
    "juni": 6, "june": 6, "jun": 6,
    "juli": 7, "july": 7, "jul": 7,
    "agustus": 8, "august": 8, "agu": 8, "agt": 8, "aug": 8,
    "september": 9, "sept": 9, "sep": 9,
    "oktober": 10, "october": 10, "okt": 10, "oct": 10,
    "november": 11, "nopember": 11, "nov": 11,
    "desember": 12, "december": 12, "des": 12, "dec": 12,
}
_MONTH_PATTERN = "|".join(sorted(_MONTHS, key=len, reverse=True))
_DATE_TEXT_RE = re.compile(
    rf"\b(\d{{1,2}})\s+({_MONTH_PATTERN})\b(?:\s+(\d{{4}}))?",
    re.IGNORECASE,
)


def _now() -> datetime.datetime:
    return datetime.datetime.now()


def _now_wita() -> datetime.datetime:
    return datetime.datetime.now(WITA)


# ------------------------------------------------------------------ parsing

def _camera_from_text(text: str) -> str | None:
    low = str(text or "").lower()
    match = _CAM_TOKEN_RE.search(low)
    if match:
        prefix, number = match.group(1), int(match.group(2))
        if prefix == "xiaomi" or difflib.SequenceMatcher(None, prefix, "xiaomi").ratio() >= 0.6:
            return f"xiaomi_cam{number}"
        return f"{prefix}_cam{number}"
    num = _CAM_NUM_RE.search(low)
    if num:
        return f"xiaomi_cam{int(num.group(1))}"
    return None


def _parse_date_value(raw: str, now_ref: datetime.datetime) -> dict:
    text = str(raw or "").strip().lower()
    full = _FULL_DATETIME_RE.search(text)
    if full:
        try:
            value = datetime.date(int(full.group(1)), int(full.group(2)), int(full.group(3)))
            return {"date": value.isoformat()}
        except ValueError:
            pass
    iso = re.search(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b", text)
    if iso:
        try:
            value = datetime.date(int(iso.group(1)), int(iso.group(2)), int(iso.group(3)))
            return {"date": value.isoformat()}
        except ValueError:
            pass
    dmy_dash = _DMY_DASH_RE.search(text)
    if dmy_dash:
        try:
            value = datetime.date(int(dmy_dash.group(3)), int(dmy_dash.group(2)),
                                  int(dmy_dash.group(1)))
            return {"date": value.isoformat()}
        except ValueError:
            pass
    dmy = re.search(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b", text)
    if dmy:
        try:
            value = datetime.date(int(dmy.group(3)), int(dmy.group(2)), int(dmy.group(1)))
            return {"date": value.isoformat()}
        except ValueError:
            pass
    month = _DATE_TEXT_RE.search(text)
    if month:
        day = int(month.group(1))
        mon = _MONTHS.get(month.group(2).lower())
        year = int(month.group(3)) if month.group(3) else now_ref.year
        if mon:
            try:
                value = datetime.date(year, mon, day)
                if not month.group(3) and value > now_ref.date() + datetime.timedelta(days=1):
                    try:
                        value = datetime.date(year - 1, mon, day)
                    except ValueError:
                        pass
                return {"date": value.isoformat()}
            except ValueError:
                pass
    relative = re.search(r"\b(\d{1,3})\s+hari\s+(?:yang\s+)?lalu\b", text)
    if relative:
        return {"relative_days": int(relative.group(1))}
    if "kemarin" in text or "yesterday" in text:
        return {"day": "kemarin", "relative_days": 1}
    if "tadi" in text or "barusan" in text:
        return {"day": "tadi", "relative_days": 0}
    return {}


def _apply_period(hour: int, period: str) -> int:
    p = (period or "").lower().strip()
    if p in ("pagi", "subuh") or "dini" in p:
        return 0 if hour == 12 else hour
    if p == "malam":
        if hour == 12:
            return 0
        return hour + 12 if hour < 12 else hour
    if p == "sore":
        return hour + 12 if 1 <= hour < 12 else hour
    if p == "siang":
        if 1 <= hour <= 5:
            return hour + 12
        return hour
    return hour


def _format_clock(hour: int, minute: int, second: int, with_seconds: bool) -> str:
    if with_seconds:
        return f"{hour:02d}:{minute:02d}:{second:02d}"
    return f"{hour:02d}:{minute:02d}"


def _ambiguous_clock(hour: int, minute: int, second: int) -> dict:
    with_sec = second > 0
    suffix = f":{second:02d}" if with_sec else ""
    if hour == 12:
        first = f"12:{minute:02d}{suffix} WITA (Siang)"
        second_txt = f"00:{minute:02d}{suffix} WITA (Malam)"
    else:
        first = f"{hour:02d}:{minute:02d}{suffix} WITA (Pagi)"
        second_txt = f"{hour + 12:02d}:{minute:02d}{suffix} WITA (Malam)"
    return {
        "hour": hour,
        "minute": minute,
        "second": second,
        "candidates": [first, second_txt],
        "question": (f"Maksud jam {first} atau {second_txt}, Bosku? "
                     "Silakan tulis pilihan Anda."),
    }


def _parse_clock_text(text: str) -> tuple:
    """Kembalikan (clock, ambiguous, span) dari teks bebas."""
    low = str(text or "").lower()
    match = _CLOCK_WORD_RE.search(low)
    if match:
        hour = int(match.group(1))
        if hour > 23:
            return None, None, None
        minute = int(match.group(2)) if match.group(2) else 0
        second = int(match.group(3)) if match.group(3) else 0
        if match.group(5):
            minute = int(match.group(5))
        if match.group(6):
            second = int(match.group(6))
        if minute > 59 or second > 59:
            return None, None, None
        period = match.group(4)
        with_seconds = bool(match.group(3) is not None or match.group(6))
        if period:
            hour = _apply_period(hour, period)
            return _format_clock(hour, minute, second, with_seconds), None, match.span()
        if 1 <= hour <= 12:
            return None, _ambiguous_clock(hour, minute, second), match.span()
        return _format_clock(hour, minute, second, with_seconds), None, match.span()
    colon = _CLOCK_COLON_RE.search(low)
    if colon:
        hour, minute = int(colon.group(1)), int(colon.group(2))
        second = int(colon.group(3)) if colon.group(3) else 0
        if hour <= 23 and minute <= 59 and second <= 59:
            with_seconds = colon.group(3) is not None
            return _format_clock(hour, minute, second, with_seconds), None, colon.span()
    return None, None, None


def _parse_time_range(text: str) -> dict | None:
    """Baca rentang jam HH:MM:SS-HH:MM:SS dan hitung durasinya (detik)."""
    low = str(text or "").lower()
    match = _RANGE_RE.search(low)
    if not match:
        return None
    try:
        h1, mi1 = int(match.group(1)), int(match.group(2))
        s1 = int(match.group(3)) if match.group(3) else 0
        h2, mi2 = int(match.group(4)), int(match.group(5))
        s2 = int(match.group(6)) if match.group(6) else 0
    except (TypeError, ValueError):
        return {"range": True, "error": "INVALID_RANGE"}
    if not (0 <= h1 <= 23 and 0 <= mi1 <= 59 and 0 <= s1 <= 59
            and 0 <= h2 <= 23 and 0 <= mi2 <= 59 and 0 <= s2 <= 59):
        return {"range": True, "error": "INVALID_RANGE"}
    start_clock = f"{h1:02d}:{mi1:02d}:{s1:02d}"
    end_clock = f"{h2:02d}:{mi2:02d}:{s2:02d}"
    start_sec = h1 * 3600 + mi1 * 60 + s1
    end_sec = h2 * 3600 + mi2 * 60 + s2
    if end_sec <= start_sec:
        return {"range": True, "clock": start_clock, "end_clock": end_clock,
                "error": "INVALID_RANGE"}
    duration = end_sec - start_sec
    result = {"range": True, "clock": start_clock, "end_clock": end_clock,
              "seconds": duration}
    if duration > RANGE_MAX_SECONDS:
        result["error"] = "RANGE_TOO_LONG"
    return result


def _parse_form_fields(text: str) -> dict:
    fields = {}
    for match in _FORM_FIELD_RE.finditer(str(text or "")):
        value = match.group(2).strip().strip(" ,;")
        if value:
            fields[match.group(1).lower()] = value
    return fields


def _parse_form(text: str, now_ref: datetime.datetime) -> dict:
    fields = _parse_form_fields(text)
    if not fields or not ("tanggal" in fields or "jam" in fields):
        return {}
    result = {"structured": True}
    if "tanggal" in fields:
        result.update(_parse_date_value(fields["tanggal"], now_ref))
    cam = fields.get("kamera")
    if cam:
        found = _camera_from_text(cam.lower())
        if found:
            result["camera_number"] = found
    if "jam" in fields:
        raw = fields["jam"].strip().lower()
        raw = re.sub(r"^jam\s*", "", raw)
        period_match = re.search(r"\b(pagi|siang|sore|malam|subuh|dini\s+hari)\b", raw)
        period = period_match.group(1) if period_match else ""
        clock_match = re.search(r"(\d{1,2})(?::(\d{2}))?(?::(\d{2}))?", raw)
        if clock_match:
            hour = int(clock_match.group(1))
            minute = int(clock_match.group(2)) if clock_match.group(2) else 0
            second = int(clock_match.group(3)) if clock_match.group(3) else 0
            if "menit" in fields and fields["menit"].isdigit():
                minute = int(fields["menit"])
            if "detik" in fields and fields["detik"].isdigit():
                second = int(fields["detik"])
            if period:
                hour = _apply_period(hour, period)
            if hour <= 23 and minute <= 59 and second <= 59:
                with_seconds = bool("detik" in fields or clock_match.group(3) is not None)
                result["clock"] = _format_clock(hour, minute, second, with_seconds)
    return result


def parse_request(text: str, now: datetime.datetime | None = None) -> dict:
    """Baca permintaan media dari teks terstruktur maupun bahasa bebas."""
    raw = str(text or "")
    low = raw.lower()
    now_ref = now or _now_wita()
    kind = None
    if any(w in low for w in _CLIP_WORDS):
        kind = "clip"
    elif any(w in low for w in _PHOTO_WORDS):
        kind = "photo"

    fields = _parse_form_fields(raw)
    form = _parse_form(raw, now_ref)
    full = _FULL_DATETIME_RE.search(low)
    time_range = _parse_time_range(low)
    clock = None
    ambiguous = None
    date_info = {}
    structured = False
    clock_span = None

    if time_range is not None:
        structured = True
        date_info = _parse_date_value(low, now_ref)
        clock = time_range.get("clock")
        range_match = _RANGE_RE.search(low)
        if range_match:
            clock_span = range_match.span()
        structured_cam = None
        if kind is None:
            kind = "clip"
    elif form:
        structured = True
        clock = form.get("clock")
        date_info = {k: form[k] for k in ("date", "day", "relative_days") if k in form}
        if "camera_number" in form:
            structured_cam = form["camera_number"]
        else:
            structured_cam = None
        if kind is None:
            kind = "clip"
    elif full:
        structured = True
        try:
            value = datetime.date(int(full.group(1)), int(full.group(2)), int(full.group(3)))
            hour, minute = int(full.group(4)), int(full.group(5))
            second = int(full.group(6)) if full.group(6) else 0
            if hour <= 23 and minute <= 59 and second <= 59:
                date_info = {"date": value.isoformat()}
                clock = _format_clock(hour, minute, second, full.group(6) is not None)
                clock_span = full.span()
        except ValueError:
            pass
        structured_cam = None
    else:
        date_info = _parse_date_value(low, now_ref)
        clock, ambiguous, clock_span = _parse_clock_text(low)
        structured_cam = None
        if kind is None and (date_info or ambiguous or
                             (clock and str(clock).count(":") == 2)):
            # Permintaan dengan tanggal/jam presisi dianggap klip rekaman bila
            # jenis tidak disebut, agar pengambilan lampau memakai potongan video.
            kind = "clip"

    seconds = None
    if not structured and not fields:
        scan_text = low
        if clock_span:
            start, end = clock_span
            scan_text = (low[:start] + " " + low[end:]).strip()
        sec = re.search(r"\b(\d{1,3})\s*(?:detik|detikan|second|sekon)\b", scan_text)
        if sec:
            seconds = int(sec.group(1))
        else:
            for match in re.finditer(r"\b(\d{1,3})\s*menit\b", scan_text):
                before = scan_text[max(0, match.start() - 8):match.start()]
                if "lewat" not in before:
                    seconds = int(match.group(1)) * 60
                    break

    if time_range is not None and time_range.get("seconds") is not None:
        seconds = time_range.get("seconds")

    cam = _camera_from_text(low)
    if structured_cam:
        cam = structured_cam
    return {
        "kind": kind,
        "clock": clock,
        "date": date_info.get("date"),
        "day": date_info.get("day"),
        "relative_days": date_info.get("relative_days"),
        "seconds": seconds,
        "camera_number": cam,
        "structured": structured,
        "ambiguous": ambiguous,
        "form": bool(fields),
        "range": bool(time_range),
        "end_clock": (time_range or {}).get("end_clock"),
        "range_error": (time_range or {}).get("error"),
        "text": low,
    }


def is_media_request(text: str) -> bool:
    return parse_request(text)["kind"] is not None


def camera_aliases(path: Path | None = None) -> dict:
    """Peta kata kunci -> nama kamera dari label di config/cameras_ptz.json."""
    target = Path(path) if path else PTZ_CONFIG
    try:
        data = json.loads(target.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    cameras = (data or {}).get("cameras") or {}
    aliases = {}
    for name, info in cameras.items():
        label = str((info or {}).get("name") or "")
        for word in re.split(r"[^A-Za-z]+", label.lower()):
            if len(word) >= 4:
                aliases.setdefault(word, str(name))
    return aliases


def resolve_camera(request: dict, allowed: list | tuple, aliases: dict | None = None) -> str | None:
    """Tentukan kamera dari nomor/nama. None bila ambigu/tidak diizinkan."""
    allowed = [str(c) for c in (allowed or [])]
    number = request.get("camera_number")
    if number:
        return number if number in allowed else None
    text = request.get("text") or ""
    explicit = _camera_from_text(text)
    if explicit:
        return explicit if explicit in allowed else None
    table = aliases if isinstance(aliases, dict) else camera_aliases()
    for word, camera in table.items():
        if re.search(rf"(?<![a-z]){re.escape(word)}(?![a-z])", text):
            return camera if camera in allowed else None
    if len(allowed) == 1:
        return allowed[0]
    return None


# --------------------------------------------------------------- validasi

def requested_moment(request: dict, now: datetime.datetime | None = None) -> tuple:
    """Kembalikan (datetime target, is_historical) dengan acuan WITA."""
    base = now or _now_wita()
    moment = base
    date_str = request.get("date")
    if date_str:
        try:
            day = datetime.date.fromisoformat(str(date_str))
            moment = moment.replace(year=day.year, month=day.month, day=day.day)
        except (TypeError, ValueError):
            pass
    else:
        if request.get("relative_days") is not None:
            try:
                moment = moment - datetime.timedelta(days=int(request["relative_days"]))
            except (TypeError, ValueError):
                pass
        elif request.get("day") == "kemarin":
            moment = moment - datetime.timedelta(days=1)
    clock = request.get("clock")
    if clock:
        try:
            parts = [int(x) for x in str(clock).split(":")]
            hour = parts[0] if len(parts) > 0 else 0
            minute = parts[1] if len(parts) > 1 else 0
            second = parts[2] if len(parts) > 2 else 0
            moment = moment.replace(hour=hour, minute=minute, second=second, microsecond=0)
        except (TypeError, ValueError):
            pass
    historical = base - moment > datetime.timedelta(minutes=ARCHIVE_WINDOW_MINUTES)
    return moment, historical


def _archive_roots(archive_dir: Path | None = None) -> list:
    if archive_dir:
        return [Path(archive_dir)]
    roots = []
    env_dir = os.environ.get("CORTEX_ARCHIVE_DIR")
    if env_dir:
        roots.append(Path(env_dir))
    default_dir = BASE_DIR / "reports" / "archive"
    if default_dir not in roots:
        roots.append(default_dir)
    local_recordings = BASE_DIR / "recordings"
    if local_recordings not in roots:
        roots.append(local_recordings)
    try:
        from core import hybrid_recorder
        rec_root = hybrid_recorder.recordings_root()
        if rec_root not in roots:
            roots.append(rec_root)
    except Exception:  # noqa: BLE001
        pass
    return roots


def _segment_start_from_path(path: Path, moment: datetime.datetime) -> datetime.datetime | None:
    name = path.name
    tz = moment.tzinfo
    # xiaomi_cam1_20261213_190000.mp4 atau 2026-12-13_19-00-00.mp4
    match = re.search(
        r"(\d{4})[-_]?(\d{2})[-_]?(\d{2})[_-](\d{2})[-_:]?(\d{2})[-_:]?(\d{2})",
        name,
    )
    if match:
        try:
            return datetime.datetime(
                int(match.group(1)), int(match.group(2)), int(match.group(3)),
                int(match.group(4)), int(match.group(5)), int(match.group(6)),
                tzinfo=tz,
            )
        except ValueError:
            pass
    # Segmen hybrid: <tanggal folder>/HH-MM-SS.mp4
    match = re.search(r"(?:^|[_-])(\d{2})-(\d{2})-(\d{2})(?:\.(?:mp4|ts))?$", name)
    if match:
        date_match = re.search(r"(\d{4})[-_]?(\d{2})[-_]?(\d{2})", str(path.parent))
        if not date_match:
            return None
        try:
            return datetime.datetime(
                int(date_match.group(1)), int(date_match.group(2)), int(date_match.group(3)),
                int(match.group(1)), int(match.group(2)), int(match.group(3)),
                tzinfo=tz,
            )
        except ValueError:
            pass
    return None


def find_archive_segment(camera: str, moment: datetime.datetime,
                         archive_dir: Path | None = None) -> tuple:
    """Cari berkas arsip terdekat dan waktu mulai segmen (bila terbaca)."""
    stamp_compact = moment.strftime("%Y%m%d")
    stamp_dash = moment.strftime("%Y-%m-%d")
    best = None
    best_score = None
    for root in _archive_roots(archive_dir):
        try:
            exists = root.exists()
        except OSError:
            exists = False
        if not exists:
            continue
        for path in root.rglob("*"):
            if not path.is_file() or path.suffix.lower() not in (".mp4", ".ts", ".jpg", ".jpeg"):
                continue
            path_text = str(path)
            if camera not in path.name and camera not in str(path.parent):
                continue
            if (stamp_compact not in path.name and stamp_compact not in path_text
                    and stamp_dash not in path_text):
                continue
            start = _segment_start_from_path(path, moment)
            if start is not None:
                delta = (moment - start).total_seconds()
                if delta >= 0:
                    score = 1_000_000.0 - delta
                else:
                    score = -abs(delta)
            else:
                try:
                    score = float(path.stat().st_mtime)
                except OSError:
                    score = 0.0
            if best is None or score > best_score:
                best = path
                best_score = score
                best_start = start
    if best is None:
        return None, None
    return str(best), best_start


def find_archive(camera: str, moment: datetime.datetime, archive_dir: Path | None = None) -> str | None:
    path, _ = find_archive_segment(camera, moment, archive_dir)
    return path


def plan(request: dict, allowed: list | tuple, now: datetime.datetime | None = None,
         aliases: dict | None = None, archive_dir: Path | None = None,
         privacy_fn=None) -> dict:
    """Putuskan boleh/tidak, tanpa mengambil media."""
    if request.get("kind") is None:
        return {"ok": False, "reason": "NOT_MEDIA", "reply": ""}
    range_error = request.get("range_error")
    if range_error:
        if range_error == "RANGE_TOO_LONG":
            msg = (f"Durasi rentang waktu maksimal {RANGE_MAX_SECONDS} detik "
                   "agar ukuran video tetap di bawah 45 MB Telegram.")
        else:
            msg = "Waktu selesai harus lebih besar dari waktu mulai."
        return {"ok": False, "reason": range_error,
                "camera": request.get("camera_number"), "reply": msg}
    camera = resolve_camera(request, allowed, aliases)
    if camera is None:
        daftar = ", ".join(str(c) for c in allowed) or "belum ada"
        return {"ok": False, "reason": "CAMERA_NOT_ALLOWED", "camera": None,
                "reply": (f"Kamera itu tidak tersedia untuk akun Anda. "
                          f"Kamera yang bisa saya layani: {daftar}.")}
    ambiguous = request.get("ambiguous")
    if ambiguous:
        question = (ambiguous.get("question") if isinstance(ambiguous, dict) else "")
        if not question:
            question = "Maksud jam yang Anda tulis pagi atau malam? Silakan sebutkan WITA."
        return {"ok": False, "reason": "AMBIGUOUS_TIME", "camera": camera,
                "ambiguous": ambiguous, "reply": question}
    base_now = now or _now_wita()
    moment, historical = requested_moment(request, base_now)
    if moment > base_now + datetime.timedelta(seconds=60):
        return {"ok": False, "reason": "FUTURE_TIME", "camera": camera,
                "reply": ("Maaf, waktu yang diminta ada di masa depan. "
                          "Silakan periksa tanggal dan jam WITA.")}
    if base_now - moment > datetime.timedelta(days=MAX_HISTORY_DAYS):
        return {"ok": False, "reason": "TOO_OLD", "camera": camera,
                "reply": ("Maaf, rekaman hanya bisa diambil maksimal 14 hari ke belakang "
                          "dari waktu sekarang (WITA).")}
    check_privacy = privacy_fn or cctv_control.is_private_now
    if check_privacy(camera, moment):
        return {"ok": False, "reason": "PRIVACY_WINDOW", "camera": camera,
                "reply": (f"Mohon maaf, {camera} sedang dalam jam privasi pada "
                          f"{moment.strftime('%H:%M')}. Media tidak bisa saya kirim.")}
    if historical:
        path, seg_start = find_archive_segment(camera, moment, archive_dir)
        if not path:
            return {"ok": False, "reason": "ARCHIVE_MISSING", "camera": camera,
                    "reply": ("Mohon maaf, arsip rekaman untuk waktu itu tidak tersimpan. "
                              "Saya bisa kirim kondisi kamera saat ini bila Bapak/Ibu mau.")}
        if request.get("kind") == "clip":
            is_range = bool(request.get("range"))
            if seg_start is not None:
                if is_range:
                    if moment < seg_start:
                        return {"ok": False, "reason": "ARCHIVE_MISSING", "camera": camera,
                                "reply": ("Mohon maaf, arsip rekaman untuk waktu itu tidak tersimpan. "
                                          "Saya bisa kirim kondisi kamera saat ini bila Bapak/Ibu mau.")}
                    offset = max(0.0, (moment - seg_start).total_seconds())
                else:
                    offset = max(0.0, (moment - datetime.timedelta(seconds=PRE_ROLL_SECONDS)
                                        - seg_start).total_seconds())
            else:
                if is_range:
                    return {"ok": False, "reason": "ARCHIVE_MISSING", "camera": camera,
                            "reply": ("Mohon maaf, arsip rekaman untuk waktu itu tidak tersimpan. "
                                      "Saya bisa kirim kondisi kamera saat ini bila Bapak/Ibu mau.")}
                offset = 0.0
            if is_range:
                duration = int(request.get("seconds") or HISTORY_CLIP_SECONDS)
                duration = max(1, min(RANGE_MAX_SECONDS, duration))
            else:
                duration = HISTORY_CLIP_SECONDS
            return {"ok": True, "reason": "ARCHIVE_READY", "camera": camera,
                    "path": path, "source": path, "kind": "historical_clip",
                    "moment": moment.isoformat(timespec="seconds"),
                    "segment_start": seg_start.isoformat() if seg_start else None,
                    "start_offset": round(offset, 3),
                    "seconds": duration,
                    "range": is_range}
        return {"ok": True, "reason": "ARCHIVE_READY", "camera": camera,
                "path": path, "kind": "archive",
                "moment": moment.isoformat(timespec="seconds")}
    seconds = request.get("seconds") or DEFAULT_CLIP_SECONDS
    seconds = max(MIN_CLIP_SECONDS, min(MAX_CLIP_SECONDS, int(seconds)))
    return {"ok": True, "reason": "LIVE_READY", "camera": camera, "kind": "live",
            "seconds": seconds if request.get("kind") == "clip" else None,
            "moment": moment.isoformat(timespec="seconds")}


# --------------------------------------------------------------- ambil media

def stream_url(camera: str) -> str | None:
    """URL RTSP kamera dari backup go2rtc."""
    try:
        data = json.loads(STREAMS_BACKUP.read_text(encoding="utf-8-sig"))
        return (data.get("streams") or {}).get(camera)
    except (OSError, ValueError):
        return None


def fetch_snapshot(camera: str, timeout: int = 15, dir_path: Path | None = None,
                   fetcher=None) -> dict:
    """Ambil satu frame dari go2rtc dan simpan ke reports/frames."""
    folder = Path(dir_path) if dir_path else FRAME_DIR
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"oyyo-{camera}-{_now().strftime('%Y%m%d-%H%M%S')}.jpg"
    url = GO2RTC_FRAME.format(camera=camera)
    try:
        if fetcher is not None:
            data = fetcher(url, timeout)
        else:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with _DIRECT_OPENER.open(req, timeout=timeout) as resp:
                data = resp.read()
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "reason": "SNAPSHOT_FAILED", "error": type(exc).__name__}
    if not data:
        return {"ok": False, "reason": "SNAPSHOT_EMPTY"}
    target.write_bytes(data)
    if target.stat().st_size == 0:
        return {"ok": False, "reason": "SNAPSHOT_EMPTY"}
    return {"ok": True, "path": str(target), "bytes": target.stat().st_size}


def build_historical_cut_cmd(ffmpeg, source, out_path, start_offset,
                             duration=HISTORY_CLIP_SECONDS, has_audio=False):
    """Perintah FFmpeg potong klip lampau presisi detik (re-encode H.264 yuv420p)."""
    seconds = max(1, min(RANGE_MAX_SECONDS, int(duration or HISTORY_CLIP_SECONDS)))
    offset = max(0.0, float(start_offset or 0.0))
    cmd = [
        ffmpeg, "-hide_banner", "-loglevel", "error",
        "-fflags", "+genpts",
        "-ss", f"{offset:.3f}",
        "-i", str(source),
        "-t", str(seconds),
        "-map", "0:v:0",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "26",
        "-maxrate", "8M", "-bufsize", "16M",
        "-pix_fmt", "yuv420p",
        "-profile:v", "main", "-level", "3.1",
    ]
    if has_audio:
        cmd += ["-map", "0:a:0?", "-c:a", "aac", "-b:a", "64k"]
    else:
        cmd += ["-an"]
    cmd += ["-movflags", "+faststart", "-y", str(out_path)]
    return cmd


def _ffprobe_binary(ffmpeg: str | None = None) -> str | None:
    found = shutil.which("ffprobe")
    if found:
        return found
    if ffmpeg:
        candidate = Path(ffmpeg).with_name("ffprobe.exe" if os.name == "nt" else "ffprobe")
        if candidate.exists():
            return str(candidate)
    return None


def probe_media(path, ffprobe: str | None = None, timeout: int = 30) -> dict:
    """Baca ringkasan stream media; dict kosong bila gagal."""
    binary = ffprobe or _ffprobe_binary()
    if not binary or not Path(path).exists():
        return {}
    try:
        result = subprocess.run(
            [binary, "-v", "error", "-show_format", "-show_streams",
             "-of", "json", str(path)],
            capture_output=True, text=True, timeout=timeout, creationflags=NO_WINDOW)
    except Exception:  # noqa: BLE001
        return {}
    if getattr(result, "returncode", 1) != 0:
        return {}
    try:
        data = json.loads(result.stdout or "{}")
    except ValueError:
        return {}
    streams = data.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    fmt = data.get("format") or {}
    try:
        duration = float(fmt.get("duration"))
    except (TypeError, ValueError):
        duration = None
        if video:
            try:
                duration = float(video.get("duration"))
            except (TypeError, ValueError):
                duration = None
    return {
        "probed": True,
        "has_video": video is not None,
        "has_audio": audio is not None,
        "codec_name": (video or {}).get("codec_name"),
        "pix_fmt": (video or {}).get("pix_fmt"),
        "width": (video or {}).get("width"),
        "height": (video or {}).get("height"),
        "duration": duration,
        "size": Path(path).stat().st_size,
    }


def _first_frame_luma(ffmpeg, path, timeout: int = 30):
    """Rata-rata kecerahan (0-255) frame pertama; None bila gagal."""
    try:
        result = subprocess.run(
            [ffmpeg, "-hide_banner", "-v", "error", "-i", str(path),
             "-frames:v", "1", "-vf", "scale=16:9,format=gray",
             "-f", "rawvideo", "-"],
            capture_output=True, timeout=timeout, creationflags=NO_WINDOW)
    except Exception:  # noqa: BLE001
        return None
    data = result.stdout or b""
    if not data:
        return None
    return sum(data) / len(data)


def _make_thumbnail(ffmpeg, video_path: Path, timeout: int = 30) -> str | None:
    target = video_path.with_suffix(".jpg")
    try:
        subprocess.run(
            [ffmpeg, "-hide_banner", "-v", "error", "-i", str(video_path),
             "-frames:v", "1", "-vf", "scale=320:-2", "-q:v", "4", "-y", str(target)],
            capture_output=True, timeout=timeout, creationflags=NO_WINDOW)
    except Exception:  # noqa: BLE001
        return None
    try:
        if target.exists() and target.stat().st_size > 0:
            return str(target)
    except OSError:
        pass
    return None


def _default_runner(cmd, timeout):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                          creationflags=NO_WINDOW)


def extract_historical_clip(source: str, moment: datetime.datetime,
                            out_path: Path | None = None,
                            segment_start: datetime.datetime | str | None = None,
                            runner=None, ffmpeg: str | None = None,
                            duration: int = HISTORY_CLIP_SECONDS,
                            dir_path: Path | None = None,
                            timeout: int = 180,
                            exact_start: bool = False) -> dict:
    """Potong klip lampau mulai (target - 5 detik), durasi 30-35 detik."""
    src = Path(source)
    if not src.exists():
        return {"ok": False, "reason": "ARCHIVE_MISSING"}
    binary = ffmpeg or shutil.which("ffmpeg")
    if not binary:
        return {"ok": False, "reason": "FFMPEG_NOT_FOUND"}
    if isinstance(moment, str):
        try:
            moment = datetime.datetime.fromisoformat(moment)
        except ValueError:
            return {"ok": False, "reason": "INVALID_MOMENT"}
    if isinstance(segment_start, str) and segment_start:
        try:
            segment_start = datetime.datetime.fromisoformat(segment_start)
        except ValueError:
            segment_start = None
    if segment_start is None:
        segment_start = _segment_start_from_path(src, moment)
    if segment_start is not None:
        if segment_start.tzinfo is None and moment.tzinfo is not None:
            segment_start = segment_start.replace(tzinfo=moment.tzinfo)
        elif segment_start.tzinfo is not None and moment.tzinfo is None:
            segment_start = segment_start.replace(tzinfo=None)
        pre_seconds = 0 if exact_start else PRE_ROLL_SECONDS
        offset = max(0.0, (moment - datetime.timedelta(seconds=pre_seconds)
                           - segment_start).total_seconds())
    else:
        offset = 0.0
    seconds = max(1, min(RANGE_MAX_SECONDS, int(duration or HISTORY_CLIP_SECONDS)))
    ffprobe = _ffprobe_binary(binary)
    src_info = probe_media(src, ffprobe)
    if src_info.get("probed") and not src_info.get("has_video"):
        return {"ok": False, "reason": "ARCHIVE_MISSING"}
    src_duration = src_info.get("duration") if src_info.get("probed") else None
    if src_duration is not None and offset >= max(0.5, src_duration - 1.0):
        return {"ok": False, "reason": "ARCHIVE_MISSING",
                "start_offset": round(offset, 3),
                "segment_duration": round(src_duration, 3)}
    folder = Path(dir_path) if dir_path else (Path(tempfile.gettempdir()) / "oyyo_history")
    folder.mkdir(parents=True, exist_ok=True)
    target = Path(out_path) if out_path else folder / (
        f"oyyo-history-{moment.strftime('%Y%m%d-%H%M%S')}.mp4")
    has_audio = bool(src_info.get("has_audio")) if src_info.get("probed") else False
    cmd = build_historical_cut_cmd(binary, src, target, offset, seconds, has_audio=has_audio)
    run = runner or _default_runner
    try:
        result = run(cmd, timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "reason": "FFMPEG_FAILED", "error": type(exc).__name__}
    code = getattr(result, "returncode", 1)
    if code != 0:
        return {"ok": False, "reason": "FFMPEG_FAILED", "code": code}
    if not target.exists() or target.stat().st_size == 0:
        return {"ok": False, "reason": "OUTPUT_EMPTY"}
    size = target.stat().st_size
    if size >= HISTORY_MAX_BYTES:
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass
        return {"ok": False, "reason": "FILE_TOO_LARGE", "bytes": size}
    out_info = probe_media(target, ffprobe)
    if out_info.get("probed"):
        bad = None
        if not out_info.get("has_video") or out_info.get("duration") is None \
                or out_info.get("duration") < 1.0:
            bad = "INVALID_OUTPUT"
        elif out_info.get("codec_name") != "h264" or out_info.get("pix_fmt") != "yuv420p":
            bad = "INVALID_CODEC"
        else:
            luma = _first_frame_luma(binary, target)
            if luma is not None and luma < 3.0:
                bad = "BLACK_OUTPUT"
        if bad:
            try:
                target.unlink(missing_ok=True)
            except OSError:
                pass
            return {"ok": False, "reason": bad}
    elif size < 2048:
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass
        return {"ok": False, "reason": "OUTPUT_EMPTY"}
    thumbnail = _make_thumbnail(binary, target)
    actual_seconds = seconds
    if out_info.get("duration"):
        actual_seconds = max(1, int(round(float(out_info["duration"]))))
    return {
        "ok": True,
        "reason": "HISTORY_CLIP_READY",
        "path": str(target),
        "thumbnail": thumbnail,
        "kind": "historical_clip",
        "bytes": size,
        "seconds": actual_seconds,
        "start_offset": round(offset, 3),
        "moment": moment.isoformat(timespec="seconds"),
    }


def capture(decision: dict, cutter=None, fetcher=None, dir_path: Path | None = None) -> dict:
    """Ambil media sesuai keputusan `plan`."""
    if not decision.get("ok"):
        return {"ok": False, "reason": decision.get("reason")}
    if decision.get("kind") == "historical_clip":
        source = decision.get("source") or decision.get("path")
        if not source or not Path(source).exists():
            return {"ok": False, "reason": "ARCHIVE_MISSING"}
        try:
            moment = datetime.datetime.fromisoformat(str(decision.get("moment")))
        except (TypeError, ValueError):
            return {"ok": False, "reason": "INVALID_MOMENT"}
        result = extract_historical_clip(
            source, moment,
            segment_start=decision.get("segment_start"),
            runner=cutter,
            duration=int(decision.get("seconds") or HISTORY_CLIP_SECONDS),
            dir_path=dir_path,
            exact_start=bool(decision.get("range")),
        )
        if result.get("ok"):
            result["moment"] = decision.get("moment")
            result["kind"] = "historical_clip"
        return result
    if decision.get("kind") == "archive":
        path = Path(decision["path"])
        if not path.exists():
            return {"ok": False, "reason": "ARCHIVE_MISSING"}
        if path.stat().st_size > MAX_BYTES:
            return {"ok": False, "reason": "FILE_TOO_LARGE"}
        return {"ok": True, "path": str(path), "kind": "archive"}
    camera = decision.get("camera")
    if decision.get("seconds"):
        source = stream_url(camera)
        if not source:
            return {"ok": False, "reason": "STREAM_URL_MISSING"}
        folder = Path(dir_path) if dir_path else (BASE_DIR / "reports" / "clips")
        folder.mkdir(parents=True, exist_ok=True)
        out = folder / f"oyyo-{camera}-{_now().strftime('%Y%m%d-%H%M%S')}.mp4"
        run = cutter or media_clip.cut_clip
        try:
            result = run(source, seconds=int(decision["seconds"]), out_path=out)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "reason": "CLIP_FAILED", "error": type(exc).__name__}
        if not result.get("ok"):
            return {"ok": False, "reason": result.get("reason") or "CLIP_FAILED"}
        path = Path(result.get("path") or out)
        if path.stat().st_size > MAX_BYTES:
            path.unlink(missing_ok=True)
            return {"ok": False, "reason": "FILE_TOO_LARGE"}
        return {"ok": True, "path": str(path), "kind": "clip",
                "seconds": int(decision["seconds"])}
    shot = fetch_snapshot(camera, dir_path=dir_path, fetcher=fetcher)
    if not shot.get("ok"):
        return shot
    return {"ok": True, "path": shot["path"], "kind": "photo"}


def _moment_label(value: str) -> str:
    try:
        moment = datetime.datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return _now_wita().strftime("%d/%m/%Y %H:%M:%S")
    if moment.tzinfo is not None:
        moment = moment.astimezone(WITA)
    return moment.strftime("%d/%m/%Y %H:%M:%S")


def caption(result: dict, camera: str, client_name: str = "") -> str:
    """Keterangan singkat untuk pesan Telegram."""
    who = client_name or "Bapak/Ibu"
    if result.get("kind") == "historical_clip":
        stamp = _moment_label(result.get("moment"))
        return (f"Rekaman {camera} ({result.get('seconds', HISTORY_CLIP_SECONDS)} detik) "
                f"untuk waktu {stamp} WITA, {who}.")
    stamp = _now_wita().strftime("%d/%m %H:%M")
    if result.get("kind") == "clip":
        return f"Klip {camera} ({result.get('seconds')} detik) untuk {who}, {stamp} WITA."
    if result.get("kind") == "archive":
        return f"Arsip {camera} untuk {who}, {stamp} WITA."
    return f"Kondisi terkini {camera} untuk {who}, {stamp} WITA."


def log_delivery(entry: dict) -> str:
    """Catat pengiriman media ke logs/oyyo_telegram.jsonl."""
    data = {
        "event": "media_delivery",
        "chat_id": clean(entry.get("chat_id"), 32),
        "role": clean(entry.get("role"), 16),
        "site_id": clean(entry.get("site_id"), 32),
        "camera": clean(entry.get("camera"), 32),
        "kind": clean(entry.get("kind"), 16),
        "reason": clean(entry.get("reason"), 32),
        "path": clean(entry.get("path"), 120),
        "ok": bool(entry.get("ok")),
    }
    lu.write_log(LOG_NAME, data)
    return clean(json.dumps(data, ensure_ascii=False), 240)
