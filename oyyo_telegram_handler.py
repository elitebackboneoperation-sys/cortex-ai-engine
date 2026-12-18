"""Layanan Telegram Agent Oyyo (Owner + Klien, multi-site).

Alur satu pesan masuk:
1. Akses: chat_id harus terdaftar. Tidak terdaftar = ditolak.
2. Rate-limit klien (default 10 pesan/jam).
3. `sendChatAction(typing)` langsung dikirim agar pengirim tahu bot hidup.
4. Perintah Owner `approve <id>` / `reject <id>` untuk antrean hapus rekaman.
5. Permintaan hapus rekaman: diblokir, masuk antrean, laporan urgent ke Owner.
6. Perintah pause/resume CCTV: jeda sementara + audit + auto-resume.
7. Permintaan foto/klip: validasi kamera, jam privasi, arsip, lalu kirim.
8. Di luar itu: cek ruang lingkup, lalu chat lewat core/oyyo_chat.py.

Aturan:
- Kirim ke klien diblokir selama `config/external_actions.json`
  `external_actions_enabled` bernilai false. Jalur Owner selalu hidup.
- Bot tidak pernah menghapus rekaman.
- Semua fungsi jaringan bisa disuntik lewat `client`, jadi uji berjalan offline.
"""

import argparse
import datetime
import json
import os
import re
import urllib.parse
import sys
import threading
import time
from pathlib import Path
try:
    from zoneinfo import ZoneInfo
    _WITA = ZoneInfo("Asia/Makassar")
except Exception:  # noqa: BLE001
    _WITA = datetime.timezone(datetime.timedelta(hours=8))

# --- env loader ---
import os as _os
def _load_env_file():
    try:
        from pathlib import Path as _Path
        for _env in (_Path(__file__).resolve().parent / ".env",
                     _Path(__file__).resolve().parent.parent / ".env"):
            if _env.exists():
                for _line in _env.read_text(encoding="utf-8").splitlines():
                    _line = _line.strip()
                    if not _line or _line.startswith("#") or "=" not in _line:
                        continue
                    _key, _value = _line.split("=", 1)
                    _key = _key.strip()
                    _value = _value.strip().strip('"').strip(chr(39))
                    if _key and _key not in _os.environ:
                        _os.environ[_key] = _value
    except Exception:
        pass
_load_env_file()

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from core import (external_config, hazard_filter, oyyo_bridge, oyyo_chat, oyyo_delete_guard,
                  oyyo_media, oyyo_owner_password, oyyo_pdf, oyyo_privacy, oyyo_quota,
                  oyyo_scope, oyyo_stt, oyyo_tts,
                  oyyo_user_prefs, qa_quota_guard, session_memory, telegram_access,
                  telegram_client)
try:
    from core import oyyo_camera_health
except Exception:  # noqa: BLE001
    oyyo_camera_health = None

BOT_COMMANDS = [
    ("start", "Mulai dan pilih bahasa serta mode"),
    ("model", "Info model AI yang aktif"),
    ("new", "Mulai percakapan baru"),
    ("status", "Status bot dan preferensi Anda"),
    ("gantipassword", "Ganti password bot (khusus Owner)"),
    ("mute", "Bisukan alert gerakan sementara (Owner)"),
    ("unmute", "Aktifkan alert gerakan (Owner)"),
    ("statusdisk", "Cek kapasitas dan umur rekaman (Owner)"),
    ("staf", "Kelola akses staf (khusus Owner)"),
    ("statussistem", "Status sistem dan jam sinkron (WITA)"),
    ("voice", "Balasan suara MP3 sekali jalan: /voice <pertanyaan> (Owner)"),
]
LANG_KEYBOARD = {"inline_keyboard": [[
    {"text": "\U0001f1ee\U0001f1e9 Bahasa Indonesia", "callback_data": "menu:lang:id"},
], [
    {"text": "\U0001f1ec\U0001f1e7 English", "callback_data": "menu:lang:en"},
], [
    {"text": "\U0001f3ac Minta Rekaman", "callback_data": "menu:rekaman"},
], [
    {"text": "Cek Sekarang", "callback_data": "menu:ceksekarang"},
]]}


def recording_help_text(lang: str = "id") -> str:
    """Contoh form manual presisi detik dan kalimat bebas permintaan rekaman."""
    if lang == "en":
        return ("Request Recording (max 14 days back, WITA)\n\n"
                "Main format (date DD-MM-YYYY, time range HH:MM:SS-HH:MM:SS):\n"
                "tgl 10-12-2026 jam 01:12:10-01:12:25 kirim rekaman\n"
                "or: xiaomi_cam1 tgl 10-12-2026 jam 01:12:10-01:12:25\n"
                "Max range 120 seconds; if end time <= start time it is rejected.\n"
                "If no camera is named, pick a camera with the buttons.\n\n"
                "Manual form:\n"
                "Kamera: xiaomi_cam1\n"
                "Tanggal: 2026-12-15\n"
                "Jam: 22\n"
                "Menit: 23\n"
                "Detik: 15\n\n"
                "Other formats (single moment) or tap the calendar buttons:\n"
                "rekaman xiaomi_cam1 2026-12-15 22:23:15\n"
                "minta rekaman xiaomi_cam1 15 desember jam 10 malam lewat 23 menit\n"
                "2 hari lalu jam 22:23:10")
    return ("Minta Rekaman (maksimal 14 hari ke belakang, WITA)\n\n"
            "Format utama (tanggal DD-MM-YYYY, rentang jam HH:MM:SS-HH:MM:SS):\n"
            "tgl 10-12-2026 jam 01:12:10-01:12:25 kirim rekaman\n"
            "atau: xiaomi_cam1 tgl 10-12-2026 jam 01:12:10-01:12:25\n"
            "Durasi dihitung otomatis dari selisih waktu, maksimal 120 detik.\n"
            "Waktu selesai harus lebih besar dari waktu mulai.\n"
            "Jika nama kamera tidak ditulis, pilih kamera dulu lewat tombol.\n\n"
            "Form isi manual (presisi detik):\n"
            "Kamera: xiaomi_cam1\n"
            "Tanggal: 2026-12-15\n"
            "Jam: 22\n"
            "Menit: 23\n"
            "Detik: 15\n\n"
            "Format lain (satu waktu) atau pakai kalender tombol:\n"
            "rekaman xiaomi_cam1 2026-12-15 22:23:15\n"
            "minta rekaman xiaomi_cam1 15 desember jam 10 malam lewat 23 menit\n"
            "2 hari lalu jam 22:23:10")
_DAY_SHORT = ("Sen", "Sel", "Rab", "Kam", "Jum", "Sab", "Min")
_MONTH_SHORT = ("Jan", "Feb", "Mar", "Apr", "Mei", "Jun",
                "Jul", "Agu", "Sep", "Okt", "Nov", "Des")


def _wita_now() -> datetime.datetime:
    return datetime.datetime.now(_WITA)


def _recording_day_label(day: datetime.date, today: datetime.date,
                         lang: str = "id") -> str:
    if day == today:
        prefix = "Today" if lang == "en" else "Hari Ini"
    elif day == today - datetime.timedelta(days=1):
        prefix = "Yesterday" if lang == "en" else "Kemarin"
    else:
        prefix = ""
    dow = _DAY_SHORT[day.weekday()]
    mon = _MONTH_SHORT[day.month - 1]
    if prefix:
        return f"{prefix} ({dow}, {day.day} {mon})"
    return f"{dow}, {day.day} {mon} {day.year}"


def _valid_recording_date(date_str: str, now: datetime.datetime | None = None):
    try:
        day = datetime.date.fromisoformat(str(date_str))
    except (TypeError, ValueError):
        return None
    today = (now or _wita_now()).date()
    if day > today or (today - day).days > 13:
        return None
    return day


def recording_camera_keyboard(cameras: list) -> dict:
    rows = [[{"text": str(cam), "callback_data": f"rcam:{cam}"}] for cam in cameras]
    return {"inline_keyboard": rows}


def recording_calendar_keyboard(cam: str, now: datetime.datetime | None = None,
                                lang: str = "id") -> dict:
    today = (now or _wita_now()).date()
    days = [today - datetime.timedelta(days=i) for i in range(14)]
    buttons = [{"text": _recording_day_label(day, today, lang),
                "callback_data": f"rdate:{cam}:{day.isoformat()}"} for day in days]
    rows = [buttons[i:i + 2] for i in range(0, len(buttons), 2)]
    rows.append([{"text": "Kembali", "callback_data": "menu:rekaman"}])
    return {"inline_keyboard": rows}


def recording_hour_keyboard(cam: str, date_str: str) -> dict:
    buttons = [{"text": f"{hour:02d}",
                "callback_data": f"rhour:{cam}:{date_str}:{hour:02d}"}
               for hour in range(24)]
    rows = [buttons[i:i + 4] for i in range(0, 24, 4)]
    rows.append([{"text": "Kembali", "callback_data": f"rcam:{cam}"}])
    return {"inline_keyboard": rows}


def recording_minute_keyboard(cam: str, date_str: str, hour: str) -> dict:
    buttons = [{"text": f":{minute:02d}",
                "callback_data": f"rmin:{cam}:{date_str}:{hour}:{minute:02d}"}
               for minute in (0, 15, 30, 45)]
    rows = [buttons, [{"text": "Kembali", "callback_data": f"rdate:{cam}:{date_str}"}]]
    return {"inline_keyboard": rows}


MODE_KEYBOARD = {"inline_keyboard": [
    [{"text": "\U0001f399\ufe0f Obrolan Suara", "callback_data": "menu:mode:voice"}],
    [{"text": "\U0001f4ac Chat Teks", "callback_data": "menu:mode:text"}],
]}
OWNER_MODE_KEYBOARD = {"inline_keyboard": MODE_KEYBOARD["inline_keyboard"] + [
    [{"text": "Ganti Password", "callback_data": "menu:gantipassword"}],
]}
OWNER_LANG_KEYBOARD = {"inline_keyboard": LANG_KEYBOARD["inline_keyboard"] + [
    [{"text": "Ganti Password", "callback_data": "menu:gantipassword"}],
    [{"text": "Mute Alert", "callback_data": "menu:mute"}],
    [{"text": "Status Disk", "callback_data": "menu:statusdisk"}],
    [{"text": "Kelola Staf", "callback_data": "menu:staf"}],
    [{"text": "Status Sistem", "callback_data": "menu:statussistem"}],
]}
MUTE_KEYBOARD = {"inline_keyboard": [
    [{"text": "Mute 30 Menit", "callback_data": "mute:30m"}],
    [{"text": "Mute 2 Jam", "callback_data": "mute:2h"}],
    [{"text": "Mute sampai Besok (07:00 WITA)", "callback_data": "mute:besok"}],
    [{"text": "Aktifkan Lagi", "callback_data": "mute:off"}],
]}


def _parse_command(text: str) -> tuple:
    """Ambil token perintah: huruf kecil, tanpa @nama_bot."""
    raw = str(text or "").strip()
    if not raw:
        return "", ""
    parts = raw.split(None, 1)
    token = parts[0].lower()
    if token.startswith("/"):
        token = token.split("@", 1)[0]
    return token, (parts[1].strip() if len(parts) > 1 else "")
PASSWORD_CANCEL_KEYBOARD = {"inline_keyboard": [[
    {"text": "Batal", "callback_data": "pw:cancel"},
]]}
PASSWORD_FLOW_TIMEOUT = 180
VOICE_MAX_CHARS = 380
try:
    from core import oyyo_voice
except Exception:  # noqa: BLE001
    oyyo_voice = None
try:
    from core import oyyo_web
except Exception:  # noqa: BLE001
    oyyo_web = None

DECISION_RE = re.compile(r"^(approve|setuju|reject|tolak)\s+([0-9a-f]{6,16})$", re.IGNORECASE)
DENY_TEXT = "Mohon maaf, nomor ini belum terdaftar di layanan EBO CortexCam."
RATE_TEXT = ("Mohon maaf Bapak/Ibu, pesan Anda hari ini sudah cukup banyak. "
             "Silakan coba lagi sekitar satu jam lagi.")
EXTERNAL_OFF_TEXT = ("Layanan pesan ke klien sedang dinonaktifkan oleh Admin. "
                     "Pesan Anda sudah tercatat.")
# Indikator "mengetik" Telegram berhenti setelah ~5 detik. Karena Ollama butuh
# 40-105 detik di CPU Mini PC, indikator dikirim ulang tiap 4 detik.
TYPING_INTERVAL = 4.0
TYPING_MAX_SECONDS = 180


def _now() -> datetime.datetime:
    return datetime.datetime.now()


def _now_wita() -> datetime.datetime:
    return datetime.datetime.now(_WITA)


_REPORT_TRIGGERS = (
    "laporan pagi", "laporan siang", "laporan malam", "berikan laporan",
    "beri laporan", "kasih laporan", "minta laporan", "cek laporan",
    "kirim laporan", "tampilkan laporan", "rekap laporan", "laporan hari ini",
    "laporan dong", "laporan sekarang", "buat laporan", "/laporan",
)


# Kata yang menandakan Owner sedang MEMBAHAS laporan (bug, pertanyaan), bukan meminta.
_REPORT_DISCUSS_WORDS = (
    "kenapa", "mengapa", "bug", "nyasar", "salah", "error", "masalah", "jangan",
    "stop", "matikan", "hentikan", "tidak", "bukan", "gimana", "bagaimana", "?",
    "buffy",  # "cek laporan Buffy" = hasil kerja Buffy, bukan Laporan Pagi
)
REPORT_MAX_WORDS = 5


def report_slot(text: str, moment: datetime.datetime | None = None) -> str | None:
    """Deteksi permintaan laporan rutin dan pilih slot pagi/siang/malam.

    Ketat supaya Laporan Pagi tidak nyasar ke obrolan biasa: hanya perintah
    `/laporan [pagi|siang|malam]` atau kalimat pendek (maks 5 kata) yang memuat
    pemicu, dan bukan kalimat yang membahas/mengeluhkan laporan.
    """
    low = str(text or "").strip().lower()
    if not low:
        return None
    if low.startswith("/") and not low.startswith("/laporan"):
        return None  # perintah lain (mis. /voice ...) diproses di jalurnya sendiri
    if not low.startswith("/laporan"):
        if not any(trigger in low for trigger in _REPORT_TRIGGERS):
            return None
        if len(low.split()) > REPORT_MAX_WORDS:
            return None
        if any(word in low for word in _REPORT_DISCUSS_WORDS):
            return None
    if "malam" in low:
        return "night"
    if "siang" in low or "sore" in low:
        return "noon"
    if "pagi" in low or "subuh" in low:
        return "morning"
    current = moment or _now_wita()
    if current.hour < 11:
        return "morning"
    if current.hour < 17:
        return "noon"
    return "night"


class OyyoTelegram:
    """Router pesan Telegram untuk Agent Oyyo."""

    def __init__(self, client=None, access=None, chat=None, env=None,
                 external_path=None, now_fn=None, logger=None, quota=None,
                 offtopic_quota=None, off_topic_quota=None, bridge=None,
                 prefs_path=None, mute_path=None, mute_state_path=None,
                 mute_config_path=None, snooze_path=None,
                 recordings_root=None, recordings_path=None,
                 clients_path=None, access_path=None,
                 telegram_clients_path=None, clients_config_path=None) -> None:
        self.env = env if isinstance(env, dict) else os.environ
        self.client = client or telegram_client.TelegramClient()
        self.access = access or telegram_access.TelegramAccess(env=self.env, now_fn=now_fn)
        self.chat = chat or oyyo_chat.OyyoChat(env=self.env)
        self.external_path = Path(external_path) if external_path else (
            BASE_DIR / "config" / "external_actions.json")
        self.now_fn = now_fn or _now
        self.logger = logger or (lambda entry: None)
        self.handled: list[dict] = []
        _q = quota if quota is not None else (offtopic_quota if offtopic_quota is not None else off_topic_quota)
        self.quota = _q if _q is not None else qa_quota_guard.QuotaGuard(env=self.env)
        self.offtopic_quota = self.quota
        self.off_topic_quota = self.quota
        self.bridge = bridge if bridge is not None else oyyo_bridge
        self.prefs_path = prefs_path
        _mute_candidate = (mute_path or mute_state_path or mute_config_path
                           or snooze_path)
        self.mute_path = Path(_mute_candidate) if _mute_candidate else (
            BASE_DIR / "config" / "mute_alert.json")
        _rec_candidate = recordings_root or recordings_path
        self.recordings_root = Path(_rec_candidate) if _rec_candidate else (
            BASE_DIR / "recordings")
        _clients_candidate = (clients_path or access_path or telegram_clients_path
                             or clients_config_path)
        self.clients_path = Path(_clients_candidate) if _clients_candidate else (
            BASE_DIR / "config" / "telegram_clients.json")
        self.mute_until = None
        self._load_mute_state()
        self._current_chat_id = ""
        self._sim_mode: dict[str, bool] = {}
        self.voice_mode: dict[str, bool] = {}
        self._last_ai: dict[str, tuple] = {}
        self._voice_transcriber = None
        self._voice_synthesizer = None
        self._recording_pick: dict[str, dict] = {}
        self.password_path = None
        self._password_flow: dict[str, dict] = {}
        self._staff_flow: dict[str, dict] = {}
        self._last_health_check = None
        self.camera_health = None
        self.health_monitor = None
        self.heartbeat = None
        if oyyo_camera_health is not None:
            try:
                self.camera_health = oyyo_camera_health.CameraHealthMonitor(
                    access=self.access, client=self.client, now_fn=self.now_fn)
                self.health_monitor = self.camera_health
                self.heartbeat = self.camera_health
            except Exception:  # noqa: BLE001
                self.camera_health = None

    # --- mute/snooze alert ---
    def _parse_mute_value(self, raw):
        if raw is None:
            return None
        if isinstance(raw, bool):
            return None
        if isinstance(raw, (int, float)):
            try:
                dt = datetime.datetime.fromtimestamp(float(raw))
            except (OSError, ValueError, OverflowError):
                return None
        elif isinstance(raw, str):
            text = raw.strip()
            if not text:
                return None
            try:
                dt = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
            except ValueError:
                return None
        else:
            return None
        if dt.tzinfo is not None:
            dt = dt.astimezone(_WITA).replace(tzinfo=None)
        return dt

    def _load_mute_state(self) -> None:
        try:
            data = json.loads(self.mute_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            data = None
        raw = None
        if isinstance(data, dict):
            raw = data.get("mute_until")
            if raw is None:
                raw = data.get("mute") or data.get("until") or data.get("snooze_until")
        else:
            raw = data
        self.mute_until = self._parse_mute_value(raw)

    def _save_mute_state(self) -> None:
        try:
            self.mute_path.parent.mkdir(parents=True, exist_ok=True)
            value = self.mute_until.isoformat() if self.mute_until is not None else None
            tmp = self.mute_path.with_suffix(self.mute_path.suffix + ".tmp")
            tmp.write_text(json.dumps({"mute_until": value}, ensure_ascii=False, indent=2),
                           encoding="utf-8")
            try:
                tmp.replace(self.mute_path)
            except OSError:
                pass
        except OSError:
            pass

    def _recordings_root_path(self) -> Path:
        return Path(self.recordings_root)

    def is_muted(self, now=None) -> bool:
        current = now if isinstance(now, datetime.datetime) else self.now_fn()
        if self.mute_until is None:
            return False
        if current >= self.mute_until:
            self._expire_mute(current)
            return False
        return True

    def _expire_mute(self, now=None, notify: bool = True) -> bool:
        if self.mute_until is None:
            return False
        current = now if isinstance(now, datetime.datetime) else self.now_fn()
        if current < self.mute_until:
            return False
        self.mute_until = None
        self._save_mute_state()
        if notify:
            try:
                self.alert_owner("Mode alert aktif kembali. Masa mute sudah selesai.")
            except Exception:  # noqa: BLE001
                pass
        return True

    def _check_mute_expiry(self, now=None, notify: bool = True) -> bool:
        return self._expire_mute(now=now, notify=notify)

    def set_mute(self, minutes=None, hours=None, duration_minutes=None,
                 until=None, until_dt=None, **kwargs) -> dict:
        now = self.now_fn()
        target = None
        if until_dt is not None:
            target = until_dt
        elif isinstance(until, datetime.datetime):
            target = until
        elif isinstance(until, str):
            target = self._parse_mute_value(until)
        if target is None:
            mins = 0
            if duration_minutes is not None:
                try:
                    mins += int(duration_minutes)
                except (TypeError, ValueError):
                    mins += 0
            if minutes is not None:
                try:
                    mins += int(minutes)
                except (TypeError, ValueError):
                    mins += 0
            if hours is not None:
                try:
                    mins += int(hours) * 60
                except (TypeError, ValueError):
                    mins += 0
            if mins <= 0:
                mins = 30
            target = now + datetime.timedelta(minutes=mins)
        if target is None:
            target = now + datetime.timedelta(minutes=30)
        self.mute_until = target
        self._save_mute_state()
        return {"ok": True, "kind": "mute_alert", "status": "MUTED",
                "mute_until": target.isoformat(), "muted": True,
                "snooze_until": target.isoformat()}

    def mute_for(self, *args, **kwargs) -> dict:
        return self.set_mute(*args, **kwargs)

    def snooze(self, *args, **kwargs) -> dict:
        return self.set_mute(*args, **kwargs)

    def mute_alert(self, *args, **kwargs) -> dict:
        return self.set_mute(*args, **kwargs)

    def activate_mute(self, *args, **kwargs) -> dict:
        return self.set_mute(*args, **kwargs)

    def clear_mute(self, notify: bool = True, **kwargs) -> dict:
        was = self.mute_until is not None
        self.mute_until = None
        self._save_mute_state()
        if was and notify:
            try:
                self.alert_owner("Mode alert aktif kembali.")
            except Exception:  # noqa: BLE001
                pass
        return {"ok": True, "kind": "mute_alert", "status": "UNMUTED",
                "mute_until": None, "muted": False, "snooze_until": None}

    def unmute(self, *args, **kwargs) -> dict:
        return self.clear_mute(*args, **kwargs)

    def disable_mute(self, *args, **kwargs) -> dict:
        return self.clear_mute(*args, **kwargs)

    def alerts_muted(self, now=None) -> bool:
        return self.is_muted(now=now)

    def _mute_status_text(self) -> str:
        if self.is_muted():
            return "MUTE sampai {}".format(self.mute_until.strftime("%d/%m/%Y %H:%M WITA"))
        return "AKTIF"

    # --- kill switch ---
    def external_enabled(self) -> bool:
        try:
            return bool(external_config.load_external_config(self.external_path).enabled)
        except Exception:  # noqa: BLE001
            return False

    # --- pengiriman ---
    def send(self, chat_id, text, role: str = "client", reply_markup=None) -> dict:
        if role == "client" and not self.external_enabled():
            self.logger({"event": "send_blocked", "reason": "EXTERNAL_DISABLED",
                         "chat_id": str(chat_id)})
            return {"ok": False, "reason": "EXTERNAL_DISABLED"}
        if reply_markup is not None:
            try:
                return self.client.send_message(chat_id, text, reply_markup=reply_markup)
            except TypeError:
                pass
        return self.client.send_message(chat_id, text)

    def prefs(self, chat_id) -> dict:
        return oyyo_user_prefs.get(chat_id, self.prefs_path)

    def _prefs_get(self, chat_id) -> dict:
        return oyyo_user_prefs.get(chat_id, self.prefs_path)

    def _prefs_lang(self, chat_id) -> str:
        return self._prefs_get(chat_id).get("language", "id")

    def _prefs_mode(self, chat_id) -> str:
        return self._prefs_get(chat_id).get("mode", "text")

    @staticmethod
    def _quota_key(chat_id, sim: bool = False) -> str:
        """Mode simulasi Owner memakai kunci terpisah agar kuota klien tetap berlaku."""
        return ("sim-%s" % chat_id) if sim else str(chat_id)

    def register_commands(self) -> dict:
        """Daftarkan /start, /model, /new, /status ke menu Telegram."""
        try:
            fn = getattr(self.client, "set_my_commands", None)
            if callable(fn):
                return fn(BOT_COMMANDS)
        except Exception:  # noqa: BLE001
            pass
        return {"ok": False, "reason": "SET_COMMANDS_FAILED"}

    def typing(self, chat_id) -> dict:
        try:
            return self.client.send_chat_action(chat_id, "typing")
        except Exception:  # noqa: BLE001
            return {"ok": False, "reason": "TYPING_FAILED"}

    def _start_typing(self, chat_id):
        """Kirim typing sekarang, lalu ulangi di latar sampai event di-set."""
        stop = threading.Event()
        self.typing(chat_id)

        def _loop():
            deadline = time.monotonic() + TYPING_MAX_SECONDS
            while not stop.wait(TYPING_INTERVAL):
                if time.monotonic() > deadline:
                    return
                self.typing(chat_id)

        threading.Thread(target=_loop, name="oyyo-typing", daemon=True).start()
        return stop

    def alert_owner(self, text: str) -> dict:
        owners = self.access.owner_chat_ids()
        if not owners:
            self.logger({"event": "owner_alert_skipped", "reason": "NO_OWNER_CHAT_ID"})
            return {"ok": False, "reason": "NO_OWNER_CHAT_ID"}
        sent = 0
        for chat_id in owners:
            if self.client.send_message(chat_id, text).get("ok"):
                sent += 1
        return {"ok": sent > 0, "sent": sent}

    def handle_hazard(self, event) -> dict:
        """Tangani event bahaya tanpa memanggil LLM, kirim alert darurat bila valid."""
        try:
            kind = hazard_filter._event_kind(event)
        except Exception:  # noqa: BLE001
            kind = ""
        if kind == "motion" and self.is_muted():
            return {"ok": False, "kind": "hazard", "status": "MUTED",
                    "reason": "ALERT_MUTED", "reply": "Alert gerakan sedang dibisukan."}
        result = hazard_filter.evaluate(event, now=self.now_fn())
        if not result.get("accepted") or not result.get("alert"):
            return {"ok": False, "kind": "hazard", "status": result.get("reason"),
                    "reason": result.get("reason"), "logged": result.get("logged", False)}
        snapshot = None
        if isinstance(event, dict):
            snapshot = event.get("snapshot") or event.get("snapshot_path")
        send_result = hazard_filter.send_emergency_alert(
            event, client=self.client, access=self.access, snapshot_path=snapshot,
            now=self.now_fn())
        return {"ok": bool(send_result.get("ok")), "kind": "hazard",
                "status": "EMERGENCY_SENT", "reason": result.get("reason"),
                "sent": send_result.get("sent", 0),
                "recipients": send_result.get("recipients", [])}

    # --- suara (khusus Owner) ---
    def _transcribe_audio(self, path):
        candidates = [getattr(self, "_voice_transcriber", None),
                      getattr(self, "voice_transcriber", None),
                      getattr(self, "transcribe_audio", None),
                      getattr(self, "transcribe_voice", None)]
        for fn in candidates:
            if callable(fn):
                try:
                    return fn(path, api_key=(self.env.get("GROQ_API_KEY") if isinstance(self.env, dict) else __import__("os").environ.get("GROQ_API_KEY")) or "", language="id",
                              env=self.env)
                except TypeError:
                    try:
                        return fn(path, api_key=(self.env.get("GROQ_API_KEY") if isinstance(self.env, dict) else __import__("os").environ.get("GROQ_API_KEY")) or "")
                    except TypeError:
                        return fn(path)
        result = oyyo_stt.transcribe(
            path, language=self._prefs_lang(self._current_chat_id or ""))
        if isinstance(result, dict):
            return str(result.get("text") or "").strip() if result.get("ok") else ""
        if isinstance(result, str):
            return result.strip()
        return ""

    def _synthesize_speech(self, text, path=None, language: str | None = None):
        candidates = [getattr(self, "_voice_synthesizer", None),
                      getattr(self, "synthesize_speech", None),
                      getattr(self, "text_to_speech", None),
                      getattr(self, "tts", None)]
        for fn in candidates:
            if callable(fn):
                try:
                    return fn(text, path)
                except TypeError:
                    return fn(text, output_path=path)
        lang = language or "id"
        import tempfile as _tempfile
        import uuid as _uuid
        stem = "oyyo-voice-" + _uuid.uuid4().hex[:12]
        workdir = Path(path).parent if isinstance(path, str) and path else Path(_tempfile.gettempdir())
        # Engine TTS asli di repo: core/oyyo_voice.py (Edge-TTS, id-ID-GadisNeural).
        if oyyo_voice is not None:
            try:
                voice = ("id-ID-GadisNeural" if lang == "id"
                         else "en-US-AriaNeural")
                mp3 = workdir / (stem + ".mp3")
                oyyo_voice.synthesize_speech(text, str(mp3), voice=voice)
                ogg = workdir / (stem + ".ogg")
                try:
                    import subprocess as _sp
                    proc = _sp.run(
                        ["ffmpeg", "-y", "-loglevel", "error", "-i", str(mp3),
                         "-c:a", "libopus", "-b:a", "32k", "-ar", "48000", "-ac", "1",
                         str(ogg)], capture_output=True, timeout=60)
                    if proc.returncode == 0 and ogg.exists() and ogg.stat().st_size > 0:
                        try:
                            mp3.unlink()
                        except OSError:
                            pass
                        return str(ogg)
                except Exception:  # noqa: BLE001
                    pass
                return str(mp3)
            except Exception:  # noqa: BLE001
                pass
        result = oyyo_tts.synthesize(text, language=lang)
        if isinstance(result, dict) and result.get("ok") and result.get("path"):
            return str(result["path"])
        raise RuntimeError("SYNTHESIS_FAILED")

    def _voice_summary(self, text: str, limit: int = VOICE_MAX_CHARS) -> str:
        """Ringkas jawaban panjang agar nyaman didengarkan."""
        clean = (oyyo_voice.clean_for_speech(text) if oyyo_voice is not None else "") or oyyo_tts.clean_for_speech(text) or str(text or "").strip()
        if len(clean) <= limit:
            return clean
        cut = clean[:limit]
        for mark in (". ", "! ", "? "):
            pos = cut.rfind(mark)
            if pos >= int(limit * 0.5):
                return cut[:pos + 1].strip()
        cut = cut.rsplit(" ", 1)[0].rstrip(".,;: ")
        return cut + "."

    def _send_voice_reply(self, chat_id, text: str, role: str = "owner") -> bool:
        """Kirim balasan voice note. Jika teks panjang, kirim ringkasan suara + detail teks."""
        reply = str(text or "").strip()
        if not reply:
            return False
        long_reply = len(reply) > VOICE_MAX_CHARS
        spoken = self._voice_summary(reply) if long_reply else reply
        try:
            path = self._synthesize_speech(spoken, "", language=self._prefs_lang(chat_id))
        except Exception:  # noqa: BLE001
            path = None
        if not isinstance(path, str) or not path:
            return False
        try:
            res = self.client.send_voice(chat_id, path)
            ok = bool(isinstance(res, dict) and res.get("ok"))
        except Exception:  # noqa: BLE001
            ok = False
        try:
            import os as _os
            _os.unlink(path)
        except OSError:
            pass
        if ok and long_reply:
            self.send(chat_id, reply, role=role)
        return ok

    def handle_voice(self, chat_id, file_id, caption: str = "") -> dict:
        auth = self.access.authorize(chat_id)
        if not auth.get("ok"):
            self.send(chat_id, DENY_TEXT, role="client")
            return {"ok": False, "reason": "CHAT_UNKNOWN", "reply": DENY_TEXT}
        role = auth["role"]
        sim = self._sim_mode.get(str(chat_id), False)
        if role != "owner" or sim:
            msg = ("Pesan suara hanya untuk pemilik utama. Silakan kirim pesan teks."
                   if self._prefs_lang(chat_id) == "id" else
                   "Voice notes are only for the main owner. Please send a text message.")
            self.send(chat_id, msg, role=auth["role"])
            return {"ok": False, "kind": "voice", "status": "VOICE_REJECTED_NON_OWNER",
                    "reason": "VOICE_REJECTED_NON_OWNER", "reply": msg}
        self._current_chat_id = str(chat_id)
        import tempfile as _tempfile
        src = _tempfile.NamedTemporaryFile(delete=False, suffix=".ogg")
        src.close()
        dl = self.client.download_file(file_id, src.name)
        if not dl.get("ok"):
            msg = "Gagal mengunduh pesan suara."
            self.send(chat_id, msg, role="owner")
            return {"ok": False, "kind": "voice", "status": "DOWNLOAD_FAILED",
                    "reason": dl.get("reason"), "reply": msg}
        transcript = ""
        try:
            transcript = self._transcribe_audio(dl.get("path") or src.name)
        except Exception:  # noqa: BLE001
            transcript = ""
        finally:
            try:
                import os as _os
                _os.unlink(src.name)
            except OSError:
                pass
        if not transcript:
            msg = "Suara tidak terbaca. Silakan kirim ulang atau gunakan teks."
            self.send(chat_id, msg, role="owner")
            return {"ok": False, "kind": "voice", "status": "TRANSCRIPTION_FAILED",
                    "reason": "EMPTY_TRANSCRIPT", "reply": msg}
        result = self._dispatch(auth, transcript, sim=False)
        reply = str(result.get("reply") or "").strip()
        if result.get("already_sent"):
            reply = ""
        # Balasan suara hanya lewat /voice. Voice note masuk dibalas teks, kecuali
        # Owner menyalakan OYYO_VOICE_REPLY_TO_VOICE_NOTE=true secara sadar.
        voice_back = str(self.env.get("OYYO_VOICE_REPLY_TO_VOICE_NOTE") or "").strip().lower() == "true"
        if reply and voice_back and self._send_voice_reply(chat_id, reply, role="owner"):
            result["already_sent"] = True
        elif reply:
            self.send(chat_id, reply, role="owner")
            result["already_sent"] = True
        result["voice"] = True
        result["transcript"] = transcript
        return result

    # --- ganti password Owner (3 langkah) ---
    def _password_key(self, path=None):
        return path or getattr(self, "password_path", None)

    def _delete_typed(self, chat_id, message_id) -> None:
        if message_id is None:
            return
        try:
            fn = getattr(self.client, "delete_message", None)
            if callable(fn):
                fn(chat_id, message_id)
        except Exception:  # noqa: BLE001
            pass

    def _start_password_flow(self, auth: dict) -> dict:
        chat_id = str(auth["chat_id"])
        self._recording_pick.pop(chat_id, None)
        has_pw = oyyo_owner_password.has_password(self._password_key())
        if has_pw:
            self._password_flow[chat_id] = {
                "step": "old", "new": "",
                "expires": time.monotonic() + PASSWORD_FLOW_TIMEOUT}
            reply = ("Halo Owner, ayo ganti password bot.\n\n"
                     "Ketik password lama Anda sekarang.\n"
                     "Pesan berisi password akan dihapus otomatis.\n"
                     "Tekan Batal untuk berhenti.")
            status = "PASSWORD_ASK_OLD"
        else:
            self._password_flow[chat_id] = {
                "step": "new", "new": "",
                "expires": time.monotonic() + PASSWORD_FLOW_TIMEOUT}
            reply = ("Belum ada password tersimpan. Ayo buat password baru.\n\n"
                     "Ketik password baru sekarang (minimal 6 karakter, tanpa spasi).\n"
                     "Tekan Batal untuk berhenti.")
            status = "PASSWORD_ASK_NEW"
        return {"ok": True, "kind": "password_change", "status": status,
                "reply": reply, "reply_markup": PASSWORD_CANCEL_KEYBOARD}

    def _cancel_password_flow(self, chat_id) -> dict:
        self._password_flow.pop(str(chat_id), None)
        return {"ok": True, "kind": "password_change", "status": "PASSWORD_CANCELLED",
                "reply": "Ganti password dibatalkan. Tidak ada yang diubah."}

    def _handle_password_input(self, auth: dict, text: str) -> dict:
        chat_id = str(auth["chat_id"])
        flow = self._password_flow.get(chat_id) or {}
        value = str(text or "").strip()
        path = self._password_key()
        if flow.get("step") == "old":
            if not oyyo_owner_password.verify_password(value, path):
                flow["expires"] = time.monotonic() + PASSWORD_FLOW_TIMEOUT
                self._password_flow[chat_id] = flow
                return {"ok": False, "kind": "password_change", "status": "PASSWORD_WRONG_OLD",
                        "reply": ("Password lama salah. Coba ketik lagi password lama Anda, "
                                  "atau tekan Batal untuk berhenti."),
                        "reply_markup": PASSWORD_CANCEL_KEYBOARD}
            flow["step"] = "new"
            flow["new"] = ""
            flow["expires"] = time.monotonic() + PASSWORD_FLOW_TIMEOUT
            self._password_flow[chat_id] = flow
            return {"ok": True, "kind": "password_change", "status": "PASSWORD_ASK_NEW",
                    "reply": ("Password lama benar. Sekarang ketik password baru "
                              "(minimal 6 karakter, tanpa spasi)."),
                    "reply_markup": PASSWORD_CANCEL_KEYBOARD}
        if flow.get("step") == "new":
            ok, message = oyyo_owner_password.validate_new_password(value)
            if not ok:
                flow["expires"] = time.monotonic() + PASSWORD_FLOW_TIMEOUT
                self._password_flow[chat_id] = flow
                return {"ok": False, "kind": "password_change", "status": "PASSWORD_INVALID",
                        "reply": message + " Coba ketik lagi password baru, atau tekan Batal.",
                        "reply_markup": PASSWORD_CANCEL_KEYBOARD}
            flow["step"] = "confirm"
            flow["new"] = value
            flow["expires"] = time.monotonic() + PASSWORD_FLOW_TIMEOUT
            self._password_flow[chat_id] = flow
            return {"ok": True, "kind": "password_change", "status": "PASSWORD_ASK_CONFIRM",
                    "reply": ("Oke. Sekarang ketik ulang password baru untuk konfirmasi, "
                              "atau tekan Batal."),
                    "reply_markup": PASSWORD_CANCEL_KEYBOARD}
        if flow.get("step") == "confirm":
            if value != flow.get("new"):
                flow["step"] = "new"
                flow["new"] = ""
                flow["expires"] = time.monotonic() + PASSWORD_FLOW_TIMEOUT
                self._password_flow[chat_id] = flow
                return {"ok": False, "kind": "password_change", "status": "PASSWORD_MISMATCH",
                        "reply": ("Password tidak sama. Yuk ketik ulang password baru "
                                  "(minimal 6 karakter, tanpa spasi)."),
                        "reply_markup": PASSWORD_CANCEL_KEYBOARD}
            saved = oyyo_owner_password.set_password(value, path)
            self._password_flow.pop(chat_id, None)
            if not saved.get("ok"):
                return {"ok": False, "kind": "password_change", "status": "PASSWORD_SAVE_FAILED",
                        "reply": "Maaf, password gagal disimpan. Coba lagi dengan /gantipassword."}
            return {"ok": True, "kind": "password_change", "status": "PASSWORD_CHANGED",
                    "reply": "Password berhasil diganti. Simpan baik-baik dan pakai password baru ya."}
        self._password_flow.pop(chat_id, None)
        return {"ok": False, "kind": "password_change", "status": "PASSWORD_EXPIRED",
                "reply": "Sesi ganti password sudah habis. Ketik /gantipassword untuk mulai lagi."}

    # --- pesan masuk ---
    def handle_text(self, chat_id, text: str, message_id=None) -> dict:
        auth = self.access.authorize(chat_id)
        if not auth.get("ok"):
            self.send(chat_id, DENY_TEXT, role="client")
            return {"ok": False, "reason": "CHAT_UNKNOWN", "reply": DENY_TEXT}
        role = auth["role"]

        sim = self._sim_mode.get(str(chat_id), False)
        if sim and role == "owner":
            auth = dict(auth)
            auth["role"] = "client"
            auth["site_id"] = "SITE-SIMULASI"
            auth["cameras"] = ["xiaomi_cam1"]
            auth["client_name"] = "Klien Simulasi"
            auth["all_sites"] = False
            role = "client"

        # Rate-limit hanya untuk klien (owner bebas).
        if auth["role"] == "client" and not (role == "owner" and not sim):
            rate = self.access.check_rate(chat_id)
            if not rate.get("ok"):
                self.send(chat_id, RATE_TEXT, role=auth["role"])
                return {"ok": False, "reason": "RATE_LIMITED", "reply": RATE_TEXT}
            try:
                self.access.note_message(chat_id)
            except Exception:
                pass

        # Saat alur ganti password aktif, hapus pesan ketikan password Owner.
        typed = str(text or "").strip()
        if (str(chat_id) in self._password_flow and typed
                and not typed.startswith("/")):
            self._delete_typed(chat_id, message_id)

        self._check_mute_expiry(notify=True)
        # Bot hidup: indikator mengetik berjalan selama proses berat.
        self._current_chat_id = str(chat_id)
        stop_typing = self._start_typing(chat_id)
        try:
            result = self._dispatch(auth, typed, sim=sim)
        finally:
            stop_typing.set()
        result["role"] = auth["role"]
        result["chat_id"] = str(chat_id)
        if result.get("ai_model"):
            self._last_ai[str(chat_id)] = (str(result.get("ai_route") or "-"),
                                           str(result.get("ai_model") or "-"))
        self.handled.append(result)
        self.logger({"event": "handled", "kind": result.get("kind"),
                     "status": result.get("status") or result.get("reason"),
                     "chat_id": str(chat_id), "role": auth["role"]})
        reply = result.get("reply")
        if reply and not result.get("already_sent"):
            # Auto-TTS di chat biasa DIMATIKAN. Suara hanya bila diminta lewat /voice.
            use_voice = (bool(result.get("voice_requested"))
                         and auth["role"] == "owner" and not sim)
            if use_voice and self._send_voice_reply(chat_id, reply, role=auth["role"]):
                result["already_sent"] = True
            else:
                self.send(chat_id, reply, role=auth["role"],
                          reply_markup=result.get("reply_markup"))
        return result

    def handle_callback(self, callback_id: str, chat_id, data: str) -> dict:
        """Tangani tombol inline: menu:lang:<id|en> dan menu:mode:<voice|text>."""
        auth = self.access.authorize(chat_id)
        if not auth.get("ok"):
            self.send(chat_id, DENY_TEXT, role="client")
            return {"ok": False, "reason": "CHAT_UNKNOWN", "reply": DENY_TEXT}
        role = auth["role"]
        cameras = [str(c) for c in (auth.get("cameras") or [])]
        lang = self._prefs_lang(chat_id)
        data = str(data or "").strip()
        if data == "menu:main":
            text = ("Silakan pilih bahasa:" if lang == "id"
                    else "Please choose a language:")
            result = {"ok": True, "kind": "menu", "status": "LANG_MENU",
                      "reply": text, "reply_markup": LANG_KEYBOARD}
        elif data.startswith("menu:lang:"):
            value = data.split(":", 2)[2]
            if value not in ("id", "en"):
                value = "id"
            oyyo_user_prefs.set_language(chat_id, value, self.prefs_path)
            text = ("Bahasa Indonesia dipilih. Sekarang pilih cara kita ngobrol." if value == "id"
                    else "English selected. Now choose how we chat.")
            result = {"ok": True, "kind": "menu", "status": "LANG_SET",
                      "language": value, "reply": text,
                      "reply_markup": OWNER_MODE_KEYBOARD if role == "owner" else MODE_KEYBOARD}
        elif data in ("menu:gantipassword", "pw:start"):
            if role != "owner":
                result = {"ok": False, "kind": "owner_only", "status": "OWNER_ONLY",
                          "reason": "OWNER_ONLY",
                          "reply": "Fitur Ganti Password hanya untuk Owner."}
            else:
                result = self._start_password_flow(auth)
        elif data == "pw:cancel":
            if role != "owner":
                result = {"ok": False, "kind": "owner_only", "status": "OWNER_ONLY",
                          "reason": "OWNER_ONLY",
                          "reply": "Fitur Ganti Password hanya untuk Owner."}
            else:
                result = self._cancel_password_flow(chat_id)
        elif data == "menu:rekaman":
            self._recording_pick.pop(str(chat_id), None)
            if cameras:
                text = ("Pilih kamera untuk Minta Rekaman (maksimal 14 hari, WITA):\n"
                        "Contoh format utama:\n"
                        "tgl 10-12-2026 jam 01:12:10-01:12:25 kirim rekaman\n"
                        "Anda juga bisa pakai kalender tombol atau format lama."
                        if lang != "en" else
                        "Choose a camera for Recording Request (max 14 days, WITA):\n"
                        "Main format example:\n"
                        "tgl 10-12-2026 jam 01:12:10-01:12:25 kirim rekaman\n"
                        "You can also use the calendar buttons or old formats.")
                result = {"ok": True, "kind": "menu", "status": "RECORDING_CAMERA",
                          "reply": text,
                          "reply_markup": recording_camera_keyboard(cameras)}
            else:
                result = {"ok": True, "kind": "menu", "status": "RECORDING_NO_CAMERA",
                          "reply": "Belum ada kamera yang diizinkan untuk akun Anda."}
        elif data in ("menu:mute", "menu:snooze", "mute", "snooze"):
            if role != "owner":
                result = {"ok": False, "kind": "owner_only", "status": "OWNER_ONLY",
                          "reason": "OWNER_ONLY",
                          "reply": "Fitur Mute Alert hanya untuk Owner."}
            else:
                result = {"ok": True, "kind": "mute_alert", "status": "MUTE_MENU",
                          "reply": ("Pilih durasi mute alert gerakan. Status saat ini: {}"
                                    .format(self._mute_status_text())),
                          "reply_markup": MUTE_KEYBOARD,
                          "mute_until": (self.mute_until.isoformat() if self.mute_until else None),
                          "muted": self.is_muted()}
        elif (data.startswith("mute:") or data.startswith("menu:mute:")
              or data.startswith("snooze:")):
            if role != "owner":
                result = {"ok": False, "kind": "owner_only", "status": "OWNER_ONLY",
                          "reason": "OWNER_ONLY",
                          "reply": "Fitur Mute Alert hanya untuk Owner."}
            else:
                tail = data.rsplit(":", 1)[-1].strip().lower()
                full = data.lower()
                if (tail in ("off", "on", "aktif", "aktifkan", "unmute", "resume",
                            "clear", "aktifkanlagi")
                        or "off" in tail or "aktif" in tail or "unmute" in tail):
                    self.clear_mute()
                    result = {"ok": True, "kind": "mute_alert", "status": "UNMUTED",
                              "mute_until": None, "muted": False,
                              "reply": "Mode alert aktif kembali."}
                elif "30" in tail:
                    res = self.set_mute(minutes=30)
                    result = {"ok": True, "kind": "mute_alert", "status": "MUTED",
                              "mute_until": res["mute_until"], "muted": True,
                              "reply": "Alert gerakan dibisukan 30 menit (sampai {}).".format(
                                  self.mute_until.strftime("%d/%m/%Y %H:%M WITA"))}
                elif "2" in tail and ("h" in tail or "jam" in tail or "120" in tail):
                    res = self.set_mute(minutes=120)
                    result = {"ok": True, "kind": "mute_alert", "status": "MUTED",
                              "mute_until": res["mute_until"], "muted": True,
                              "reply": "Alert gerakan dibisukan 2 jam (sampai {}).".format(
                                  self.mute_until.strftime("%d/%m/%Y %H:%M WITA"))}
                elif ("besok" in full or "tomorrow" in full or "besok" in tail):
                    d = self.now_fn().date() + datetime.timedelta(days=1)
                    target = datetime.datetime.combine(d, datetime.time(7, 0))
                    res = self.set_mute(until=target)
                    result = {"ok": True, "kind": "mute_alert", "status": "MUTED",
                              "mute_until": res["mute_until"], "muted": True,
                              "reply": "Alert gerakan dibisukan sampai besok 07:00 WITA ({}).".format(
                                  target.strftime("%d/%m/%Y %H:%M WITA"))}
                else:
                    result = {"ok": True, "kind": "mute_alert", "status": "MUTE_MENU",
                              "reply": "Pilih durasi mute alert gerakan:",
                              "reply_markup": MUTE_KEYBOARD,
                              "muted": self.is_muted()}
        elif data in ("menu:statusdisk", "menu:disk", "statusdisk", "disk"):
            result = self._handle_status_disk(auth)
        elif data == "menu:ceksekarang":
            result = self._handle_live_snapshot(auth)
        elif data in ("menu:staf", "menu:staff", "menu:kelolastaf",
                      "menu:kelolastaff", "menu:staffmanage"):
            if role != "owner":
                result = {"ok": False, "kind": "owner_only", "status": "OWNER_ONLY",
                          "reason": "OWNER_ONLY",
                          "reply": "Fitur Kelola Staf hanya untuk Owner."}
            else:
                result = self._handle_staff_menu(auth)
        elif data in ("menu:statussistem", "menu:status_system", "menu:systemstatus"):
            result = self._handle_system_status(auth)
        elif data in ("staf:cancel", "staff:cancel", "staf:batal", "staff:batal"):
            if role != "owner":
                result = {"ok": False, "kind": "owner_only", "status": "OWNER_ONLY",
                          "reason": "OWNER_ONLY",
                          "reply": "Fitur Kelola Staf hanya untuk Owner."}
            else:
                self._staff_flow.pop(str(chat_id), None)
                result = {"ok": True, "kind": "staff", "status": "CANCELLED",
                          "reply": "Kelola staf dibatalkan."}
        elif data in ("staf:list", "staff:list", "staf:daftar", "staff:daftar"):
            if role != "owner":
                result = {"ok": False, "kind": "owner_only", "status": "OWNER_ONLY",
                          "reason": "OWNER_ONLY",
                          "reply": "Fitur Kelola Staf hanya untuk Owner."}
            else:
                result = self._handle_staff_list(auth)
        elif data in ("staf:add", "staff:add", "staf:tambah", "staff:tambah"):
            if role != "owner":
                result = {"ok": False, "kind": "owner_only", "status": "OWNER_ONLY",
                          "reason": "OWNER_ONLY",
                          "reply": "Fitur Kelola Staf hanya untuk Owner."}
            else:
                result = self._start_staff_add(auth)
        elif data in ("staf:remove", "staff:remove", "staf:hapus", "staff:hapus",
                      "staf:delete", "staff:delete"):
            if role != "owner":
                result = {"ok": False, "kind": "owner_only", "status": "OWNER_ONLY",
                          "reason": "OWNER_ONLY",
                          "reply": "Fitur Kelola Staf hanya untuk Owner."}
            else:
                result = self._handle_staff_remove_list(auth)
        elif data.startswith("staf:cam:") or data.startswith("staff:cam:"):
            if role != "owner":
                result = {"ok": False, "kind": "owner_only", "status": "OWNER_ONLY",
                          "reason": "OWNER_ONLY",
                          "reply": "Fitur Kelola Staf hanya untuk Owner."}
            else:
                cam = data.split(":", 2)[2]
                result = self._staff_toggle_camera(chat_id, cam)
        elif data in ("staf:save", "staff:save", "staf:simpan", "staff:simpan"):
            if role != "owner":
                result = {"ok": False, "kind": "owner_only", "status": "OWNER_ONLY",
                          "reason": "OWNER_ONLY",
                          "reply": "Fitur Kelola Staf hanya untuk Owner."}
            else:
                result = self._staff_save(auth)
        elif data.startswith("staf:del:") or data.startswith("staff:del:"):
            if role != "owner":
                result = {"ok": False, "kind": "owner_only", "status": "OWNER_ONLY",
                          "reason": "OWNER_ONLY",
                          "reply": "Fitur Kelola Staf hanya untuk Owner."}
            else:
                target = data.split(":", 2)[2]
                result = self._staff_confirm_delete_prompt(auth, target)
        elif (data.startswith("staf:delconfirm:") or data.startswith("staff:delconfirm:")
              or data.startswith("staf:confirmdelete:") or data.startswith("staff:confirmdelete:")
              or data.startswith("staf:yesdelete:") or data.startswith("staff:yesdelete:")
              or data.startswith("staf:hapusya:") or data.startswith("staff:hapusya:")):
            if role != "owner":
                result = {"ok": False, "kind": "owner_only", "status": "OWNER_ONLY",
                          "reason": "OWNER_ONLY",
                          "reply": "Fitur Kelola Staf hanya untuk Owner."}
            else:
                target = data.split(":", 2)[2]
                result = self._staff_delete(auth, target)
        elif data.startswith("rcam:"):
            cam = data.split(":", 1)[1]
            pending_range = (self._recording_pick.get(str(chat_id)) or {}).get("range_text")
            if cam not in cameras:
                result = {"ok": False, "kind": "menu", "status": "CAMERA_NOT_ALLOWED",
                          "reply": "Kamera itu tidak tersedia untuk akun Anda."}
            elif pending_range:
                self._recording_pick.pop(str(chat_id), None)
                result = self._handle_media(auth, f"rekaman {cam} {pending_range}")
            else:
                self._recording_pick.pop(str(chat_id), None)
                text = (f"Pilih tanggal rekaman {cam} (14 hari terakhir, WITA):"
                        if lang != "en" else
                        f"Choose a recording date for {cam} (last 14 days, WITA):")
                result = {"ok": True, "kind": "menu", "status": "RECORDING_DATE",
                          "reply": text,
                          "reply_markup": recording_calendar_keyboard(cam, _wita_now(), lang)}
        elif data.startswith("rdate:"):
            parts = data.split(":")
            if len(parts) != 3 or parts[1] not in cameras:
                result = {"ok": False, "kind": "menu", "status": "CAMERA_NOT_ALLOWED",
                          "reply": "Kamera itu tidak tersedia untuk akun Anda."}
            else:
                cam, date_str = parts[1], parts[2]
                day = _valid_recording_date(date_str)
                if day is None:
                    result = {"ok": False, "kind": "menu", "status": "DATE_OUT_OF_RANGE",
                              "reply": "Tanggal di luar jangkauan 14 hari ke belakang (WITA)."}
                else:
                    self._recording_pick.pop(str(chat_id), None)
                    text = (f"Pilih jam untuk {cam} tanggal {date_str} (WITA):"
                            if lang != "en" else
                            f"Choose the hour for {cam} on {date_str} (WITA):")
                    result = {"ok": True, "kind": "menu", "status": "RECORDING_HOUR",
                              "reply": text,
                              "reply_markup": recording_hour_keyboard(cam, date_str)}
        elif data.startswith("rhour:"):
            parts = data.split(":")
            if len(parts) != 4 or parts[1] not in cameras:
                result = {"ok": False, "kind": "menu", "status": "CAMERA_NOT_ALLOWED",
                          "reply": "Kamera itu tidak tersedia untuk akun Anda."}
            else:
                cam, date_str, hour = parts[1], parts[2], parts[3]
                day = _valid_recording_date(date_str)
                if (day is None or not hour.isdigit() or int(hour) > 23):
                    result = {"ok": False, "kind": "menu", "status": "INVALID_SELECTION",
                              "reply": "Pilihan tanggal atau jam tidak valid."}
                else:
                    hour = f"{int(hour):02d}"
                    self._recording_pick[str(chat_id)] = {
                        "camera": cam, "date": date_str, "hour": hour}
                    text = (f"Pilih menit cepat untuk {cam} {date_str} jam {hour}:00 WITA, "
                            "atau balas angka menit/detik spesifik (contoh: 44:15 atau 44) "
                            "untuk mengekstrak video 30 detik.")
                    result = {"ok": True, "kind": "menu", "status": "RECORDING_MINUTE",
                              "reply": text,
                              "reply_markup": recording_minute_keyboard(cam, date_str, hour)}
        elif data.startswith("rmin:"):
            parts = data.split(":")
            if len(parts) != 5 or parts[1] not in cameras:
                result = {"ok": False, "kind": "menu", "status": "CAMERA_NOT_ALLOWED",
                          "reply": "Kamera itu tidak tersedia untuk akun Anda."}
            else:
                cam, date_str, hour, minute = parts[1], parts[2], parts[3], parts[4]
                day = _valid_recording_date(date_str)
                if (day is None or not hour.isdigit() or int(hour) > 23
                        or not minute.isdigit() or int(minute) > 59):
                    result = {"ok": False, "kind": "menu", "status": "INVALID_SELECTION",
                              "reply": "Pilihan tanggal, jam, atau menit tidak valid."}
                else:
                    self._recording_pick.pop(str(chat_id), None)
                    request_text = (f"rekaman {cam} {date_str} "
                                    f"{int(hour):02d}:{int(minute):02d}:00")
                    result = self._handle_media(auth, request_text)
        elif data.startswith("menu:mode:"):
            value = data.split(":", 2)[2]
            if value not in ("voice", "text"):
                value = "text"
            if value == "voice" and role != "owner":
                oyyo_user_prefs.set_mode(chat_id, "text", self.prefs_path)
                text = ("Mode suara hanya untuk pemilik utama. Mode teks aktif."
                        if lang == "id" else
                        "Voice mode is only for the main owner. Text mode is active.")
                result = {"ok": True, "kind": "menu", "status": "MODE_FALLBACK_TEXT",
                          "mode": "text", "reply": text}
            else:
                # Mode suara permanen tidak dipakai lagi: simpan "text", suara via /voice.
                oyyo_user_prefs.set_mode(chat_id, "text", self.prefs_path)
                self.voice_mode[str(chat_id)] = False
                if value == "voice":
                    text = ("Halo, saya Agent Oyyo. Balasan suara sekarang hanya lewat perintah "
                            "/voice, contoh: /voice status kamera hari ini. "
                            "Chat biasa tetap dibalas teks."
                            if lang == "id" else
                            "Hello, I am Agent Oyyo. Voice replies are only sent via /voice, "
                            "e.g. /voice camera status today. Normal chat stays text.")
                    result = {"ok": True, "kind": "menu", "status": "VOICE_VIA_COMMAND",
                              "mode": "text", "reply": text}
                else:
                    text = ("Mode Chat Teks aktif." if lang == "id"
                            else "Text Chat mode active.")
                    result = {"ok": True, "kind": "menu", "status": "MODE_SET",
                              "mode": value, "reply": text}
        else:
            result = {"ok": False, "kind": "menu", "reason": "UNKNOWN_CALLBACK",
                      "reply": "Pilihan menu tidak dikenali." if lang == "id" else "Unknown menu option."}
        try:
            fn = getattr(self.client, "answer_callback_query", None)
            if callable(fn):
                fn(callback_id, "")
        except Exception:  # noqa: BLE001
            pass
        sent = False
        if result.get("voice_greeting"):
            # Salam pembuka langsung berupa voice note (engine TTS asli).
            sent = self._send_voice_reply(chat_id, result["reply"], role=role)
        if result.get("reply") and not sent and not result.get("already_sent"):
            self.send(chat_id, result["reply"], role=role,
                      reply_markup=result.get("reply_markup"))
            result["already_sent"] = True
        elif sent:
            result["already_sent"] = True
        result["chat_id"] = str(chat_id)
        result["role"] = role
        return result

    def _dispatch(self, auth: dict, text: str, sim: bool = False) -> dict:
        chat_id = auth["chat_id"]
        role = auth["role"]
        owner_full = (role == "owner" and not sim)

        # Mode simulasi / mode owner (khusus Owner asli).
        low = (text or "").strip().lower()
        command, _command_args = _parse_command(text)
        pending_pick = self._recording_pick.get(str(chat_id))
        if pending_pick and pending_pick.get("range_text"):
            self._recording_pick.pop(str(chat_id), None)
            pending_pick = None
        if (pending_pick and pending_pick.get("camera")
                and re.fullmatch(r"\d{1,2}(?::\d{1,2})?", low)):
            parts = low.split(":")
            minute = int(parts[0])
            second = int(parts[1]) if len(parts) > 1 else 0
            if minute <= 59 and second <= 59:
                self._recording_pick.pop(str(chat_id), None)
                req_text = (f"rekaman {pending_pick['camera']} {pending_pick['date']} "
                            f"{pending_pick['hour']}:{minute:02d}:{second:02d}")
                return self._handle_media(auth, req_text)
        if low in ("/simulasi_klien", "simulasi_klien", "/simulasi"):
            if not self.access.is_owner(chat_id) or sim:
                return {"ok": False, "kind": "owner_only", "reason": "OWNER_ONLY",
                        "reply": "Perintah ini hanya untuk Owner."}
            self._sim_mode[str(chat_id)] = True
            try:
                self.quota.reset(self._quota_key(chat_id, True))
            except Exception:
                pass
            return {"ok": True, "kind": "mode_switch", "status": "SIM_CLIENT",
                    "reply": "Mode simulasi klien aktif. Kuota obrolan bebas 0/8."}
        if low in ("/mode_owner", "mode_owner", "/modeowner"):
            if not self.access.is_owner(chat_id):
                return {"ok": False, "kind": "owner_only", "reason": "OWNER_ONLY",
                        "reply": "Perintah ini hanya untuk Owner."}
            self._sim_mode.pop(str(chat_id), None)
            return {"ok": True, "kind": "mode_switch", "status": "OWNER",
                    "reply": "Kembali ke mode Owner (akses penuh)."}

        # Alur ganti password Owner (state 3 menit, tidak mengganggu /start & Minta Rekaman).
        flow = self._password_flow.get(str(chat_id))
        if flow is not None:
            if time.monotonic() > float(flow.get("expires") or 0):
                self._password_flow.pop(str(chat_id), None)
                return {"ok": False, "kind": "password_change", "status": "PASSWORD_EXPIRED",
                        "reply": "Sesi ganti password sudah habis. Ketik /gantipassword untuk mulai lagi."}
            if command in ("/batal", "/cancel", "batal"):
                return self._cancel_password_flow(chat_id)
            if not low.startswith("/"):
                if not owner_full:
                    self._password_flow.pop(str(chat_id), None)
                    return {"ok": False, "kind": "owner_only", "reason": "OWNER_ONLY",
                            "reply": "Fitur Ganti Password hanya untuk Owner."}
                return self._handle_password_input(auth, text)
            if command != "/gantipassword":
                self._password_flow.pop(str(chat_id), None)

        # Alur Kelola Staf (state, tidak mengganggu fitur lain).
        staff_flow = self._staff_flow.get(str(chat_id))
        if staff_flow is not None:
            if time.monotonic() > float(staff_flow.get("expires") or 0):
                self._staff_flow.pop(str(chat_id), None)
                return {"ok": False, "kind": "staff", "status": "STAFF_EXPIRED",
                        "reply": "Sesi kelola staf sudah habis. Ketik /staf untuk mulai lagi."}
            if command in ("/batal", "/cancel", "batal", "/staf:cancel"):
                self._staff_flow.pop(str(chat_id), None)
                return {"ok": True, "kind": "staff", "status": "CANCELLED",
                        "reply": "Kelola staf dibatalkan."}
            if not low.startswith("/"):
                if not owner_full:
                    self._staff_flow.pop(str(chat_id), None)
                    return {"ok": False, "kind": "owner_only", "reason": "OWNER_ONLY",
                            "reply": "Fitur Kelola Staf hanya untuk Owner."}
                return self._handle_staff_input(auth, text)
            if command not in ("/staf", "/kelolastaf", "/staff", "/kelolastaff",
                               "/staf:cancel"):
                self._staff_flow.pop(str(chat_id), None)

        # Perintah menu & informasi.
        if command == "/gantipassword":
            if not owner_full:
                return {"ok": False, "kind": "owner_only", "status": "OWNER_ONLY",
                        "reason": "OWNER_ONLY",
                        "reply": "Fitur Ganti Password hanya untuk Owner."}
            return self._start_password_flow(auth)
        # Kelola akses staf: Non-LLM, dicegat sebelum LLM.
        if command in ("/staf", "/kelolastaf", "/staff", "/kelolastaff",
                       "staf", "kelolastaf", "staff", "kelolastaff"):
            if not owner_full:
                return {"ok": False, "kind": "owner_only", "status": "OWNER_ONLY",
                        "reason": "OWNER_ONLY",
                        "reply": "Fitur Kelola Staf hanya untuk Owner."}
            args = (_command_args or "").strip().lower()
            if args in ("list", "daftar", "lihat"):
                return self._handle_staff_list(auth)
            if args in ("add", "tambah", "baru"):
                return self._start_staff_add(auth)
            if args.startswith("hapus ") or args.startswith("delete ") or args.startswith("remove "):
                target = args.split(None, 1)[1].strip()
                return self._staff_delete(auth, target)
            return self._handle_staff_menu(auth)
        # Status sistem & jam sinkron: Non-LLM, dicegat sebelum LLM.
        if command in ("/status", "/statussistem", "/status_sistem", "/systemstatus",
                       "status", "statussistem", "status sistem", "systemstatus"):
            return self._handle_system_status(auth)
        # Mode senyap sementara (mute alert gerakan): Non-LLM, dicegat sebelum LLM.
        if command in ("/mute", "/snooze", "mute", "snooze"):
            if not owner_full:
                return {"ok": False, "kind": "mute_alert", "status": "OWNER_ONLY",
                        "reason": "OWNER_ONLY",
                        "reply": "Fitur mute alert hanya untuk Owner."}
            args = (_command_args or "").strip().lower()
            if args in ("off", "on", "aktif", "aktifkan", "unmute", "resume", "clear"):
                res = self.clear_mute()
                return {"ok": True, "kind": "mute_alert", "status": "UNMUTED",
                        "mute_until": None, "muted": False,
                        "reply": "Mode alert aktif kembali."}
            if args in ("30", "30m", "30 menit"):
                res = self.set_mute(minutes=30)
                return {"ok": True, "kind": "mute_alert", "status": "MUTED",
                        "mute_until": res["mute_until"], "muted": True,
                        "reply": "Alert gerakan dibisukan 30 menit (sampai {}).".format(
                            self.mute_until.strftime("%d/%m/%Y %H:%M WITA"))}
            if args in ("120", "2h", "2 jam", "2jam"):
                res = self.set_mute(minutes=120)
                return {"ok": True, "kind": "mute_alert", "status": "MUTED",
                        "mute_until": res["mute_until"], "muted": True,
                        "reply": "Alert gerakan dibisukan 2 jam (sampai {}).".format(
                            self.mute_until.strftime("%d/%m/%Y %H:%M WITA"))}
            if args in ("besok", "tomorrow", "besok 07", "besok07"):
                d = self.now_fn().date() + datetime.timedelta(days=1)
                target = datetime.datetime.combine(d, datetime.time(7, 0))
                res = self.set_mute(until=target)
                return {"ok": True, "kind": "mute_alert", "status": "MUTED",
                        "mute_until": res["mute_until"], "muted": True,
                        "reply": "Alert gerakan dibisukan sampai besok 07:00 WITA ({}).".format(
                            target.strftime("%d/%m/%Y %H:%M WITA"))}
            # fallback: show menu
            return {"ok": True, "kind": "mute_alert", "status": "MUTE_MENU",
                    "reply": "Pilih durasi mute alert gerakan:",
                    "reply_markup": MUTE_KEYBOARD,
                    "mute_until": (self.mute_until.isoformat() if self.mute_until else None),
                    "muted": self.is_muted()}
        if command in ("/unmute", "unmute"):
            if not owner_full:
                return {"ok": False, "kind": "mute_alert", "status": "OWNER_ONLY",
                        "reason": "OWNER_ONLY",
                        "reply": "Fitur mute alert hanya untuk Owner."}
            self.clear_mute()
            return {"ok": True, "kind": "mute_alert", "status": "UNMUTED",
                    "mute_until": None, "muted": False,
                    "reply": "Mode alert aktif kembali."}
        # Cek kapasitas & umur rekaman: Non-LLM, dicegat sebelum LLM.
        if command in ("/statusdisk", "/disk", "statusdisk", "disk"):
            return self._handle_status_disk(auth)
        # Cek live instan: Non-LLM, dicegat sebelum LLM.
        if command in ("/ceksekarang", "/live", "/ceklive",
                       "ceksekarang", "live", "ceklive"):
            return self._handle_live_snapshot(auth)
        # Ekspor laporan tabel PDF dan kirim via sendDocument (khusus Owner).
        if command in ("/pdf", "/laporan_pdf", "/laporanpdf", "/export_pdf",
                       "/ekspor_pdf", "/rekap_tabel", "/rekap") or oyyo_pdf.is_pdf_request(text):
            if not owner_full:
                return {"ok": False, "kind": "report_pdf", "status": "OWNER_ONLY",
                        "reason": "OWNER_ONLY",
                        "reply": "Ekspor laporan PDF hanya untuk Owner."}
            try:
                pdf_path = oyyo_pdf.export_report_pdf(now=self.now_fn())
            except Exception as exc:  # noqa: BLE001
                return {"ok": False, "kind": "report_pdf", "status": "PDF_FAILED",
                        "reason": type(exc).__name__,
                        "reply": "Maaf, ekspor laporan PDF gagal dibuat."}
            sender = getattr(self.client, "send_document", None)
            if not callable(sender):
                return {"ok": False, "kind": "report_pdf", "status": "SEND_UNAVAILABLE",
                        "reason": "SEND_UNAVAILABLE",
                        "reply": "Maaf, pengiriman dokumen PDF belum tersedia."}
            caption = ("Laporan Agent Oyyo (PDF)" if self._prefs_lang(chat_id) == "id"
                       else "Agent Oyyo report (PDF)")
            sent = sender(chat_id, str(pdf_path), caption)
            if isinstance(sent, dict) and sent.get("ok"):
                try:
                    Path(pdf_path).unlink(missing_ok=True)
                except OSError:
                    pass
                return {"ok": True, "kind": "report_pdf", "status": "SENT",
                        "path": str(pdf_path), "already_sent": True, "reply": ""}
            try:
                Path(pdf_path).unlink(missing_ok=True)
            except OSError:
                pass
            reason = sent.get("reason", "SEND_FAILED") if isinstance(sent, dict) else "SEND_FAILED"
            return {"ok": False, "kind": "report_pdf", "status": reason,
                    "reason": reason, "reply": "Maaf, file PDF gagal dikirim ke Telegram."}
        # Permintaan laporan rutin: langsung kartu Opsi 2 WITA, bukan chat LLM.
        report = report_slot(text)
        if report:
            moment = _now_wita()
            try:
                import oyyo_scheduler as _scheduler
                stats = _scheduler.collect_stats(now=moment)
                if not isinstance(stats, dict):
                    stats = {}
                stats["site"] = auth.get("site_id") or "SITE-MINI-PC"
                reply = _scheduler.build_message(report, stats, now=moment)
            except Exception as exc:  # noqa: BLE001
                return {"ok": False, "kind": "report_card", "status": "REPORT_FAILED",
                        "reason": type(exc).__name__,
                        "reply": "Maaf, laporan belum bisa disusun sekarang. Coba lagi sebentar."}
            return {"ok": True, "kind": "report_card", "status": "OK",
                    "slot": report, "reply": reply}
        if command == "/start" or low == "start":
            lang = self._prefs_lang(chat_id)
            text = ("Halo, saya Agent Oyyo. Senang bertemu dengan Anda. "
                    "Silakan pilih bahasa percakapan kita." if lang == "id" else
                    "Hello, I am Agent Oyyo. Nice to meet you. "
                    "Please choose our conversation language.")
            start_keyboard = (OWNER_LANG_KEYBOARD
                              if (role == "owner" and not sim) else LANG_KEYBOARD)
            return {"ok": True, "kind": "menu", "status": "START",
                    "reply": text, "reply_markup": start_keyboard}
        if command == "/model":
            prefs = self._prefs_get(chat_id)
            try:
                models = ["- " + line for line in oyyo_chat.route_plan(owner_mode=owner_full)]
            except Exception:  # noqa: BLE001
                models = ["- (rute tidak terbaca)"]
            last = self._last_ai.get(str(chat_id))
            if last:
                models.append(f"Balasan terakhir dijawab oleh: {last[1]} (rute {last[0]})")
            text = ("Urutan model AI:\n" + "\n".join(models) +
                    f"\nBahasa: {prefs.get('language')} | Mode: {prefs.get('mode')}")
            return {"ok": True, "kind": "model", "status": "OK", "reply": text}
        if command == "/new":
            session_id = f"tg-{chat_id}"
            cleared = False
            try:
                cleared = session_memory.clear_session(
                    session_id, base_dir=getattr(self.chat, "sessions_base", None))
            except Exception:  # noqa: BLE001
                cleared = False
            lang = self._prefs_lang(chat_id)
            text = (("Percakapan baru dimulai. Riwayat sesi dihapus." if cleared
                     else "Percakapan baru dimulai.") if lang == "id"
                    else ("New conversation started. Session history cleared." if cleared
                          else "New conversation started."))
            return {"ok": True, "kind": "session", "status": "RESET", "reply": text}
        if command == "/status":
            prefs = self._prefs_get(chat_id)
            lang = self._prefs_lang(chat_id)
            if lang == "id":
                text = ("Status Agent Oyyo:\n"
                        f"- Bot: aktif (polling)\n"
                        f"- Peran: {role}\n"
                        f"- Bahasa: {prefs.get('language')}\n"
                        f"- Mode: {prefs.get('mode')}\n"
                        "- Perintah: /start /model /new /status")
            else:
                text = ("Agent Oyyo status:\n"
                        "- Bot: online (polling)\n"
                        f"- Role: {role}\n"
                        f"- Language: {prefs.get('language')}\n"
                        f"- Mode: {prefs.get('mode')}\n"
                        "- Commands: /start /model /new /status")
            return {"ok": True, "kind": "status", "status": "OK", "reply": text}

        # Perintah mode suara khusus Owner.
        if command == "/voice":
            if not owner_full:
                return {"ok": False, "kind": "owner_only", "status": "OWNER_ONLY",
                        "reason": "OWNER_ONLY",
                        "reply": "Balasan suara hanya untuk Owner. Silakan pakai pesan teks."}
            spoken_req = (_command_args or "").strip()
            if not spoken_req:
                return {"ok": True, "kind": "voice_help", "status": "USAGE",
                        "reply": "Format: /voice <pertanyaan>. Contoh: /voice status kamera hari ini."}
            inner = self._dispatch(auth, spoken_req, sim=sim)
            if not inner.get("already_sent") and inner.get("reply"):
                inner["voice_requested"] = True
            return inner
        if owner_full and low in ("/voice_on", "voice_on", "/voiceon"):
            # Auto-TTS permanen dinonaktifkan (bug MP3 di chat biasa).
            oyyo_user_prefs.set_mode(chat_id, "text", self.prefs_path)
            self.voice_mode[str(chat_id)] = False
            return {"ok": True, "kind": "voice_mode", "status": "VOICE_VIA_COMMAND",
                    "reply": "Mode suara otomatis sudah dimatikan. Pakai /voice <pertanyaan> "
                             "bila ingin balasan suara."}
        if owner_full and low in ("/voice_off", "voice_off", "/voiceoff"):
            oyyo_user_prefs.set_mode(chat_id, "text", self.prefs_path)
            self.voice_mode[str(chat_id)] = False
            return {"ok": True, "kind": "voice_mode", "status": "OFF",
                    "reply": "Mode Chat Teks aktif. Balasan dikirim sebagai teks."}

        # 4. Keputusan Owner atas antrean hapus rekaman.
        decision = DECISION_RE.match(text or "")
        if decision:
            if not owner_full:
                return {"ok": False, "kind": "owner_only", "reason": "OWNER_ONLY",
                        "reply": "Perintah ini hanya untuk Owner."}
            outcome = oyyo_delete_guard.decide(decision.group(2),
                                               decision.group(1).lower() in ("approve", "setuju"),
                                               decider=chat_id)
            reply = outcome.get("reply") or f"Permintaan {decision.group(2)} tidak ditemukan."
            return {"ok": outcome.get("ok", False), "kind": "owner_decision",
                    "status": outcome.get("status") or outcome.get("reason"), "reply": reply}

        # 5. Hapus rekaman: selalu diblokir.
        if oyyo_delete_guard.is_delete_request(text):
            camera = self._camera_from_text(text, auth["cameras"])
            outcome = oyyo_delete_guard.submit(
                chat_id=chat_id, role=role, site_id=auth["site_id"], camera=camera or "-",
                text=text, alert_sender=self.alert_owner)
            return {"ok": True, "kind": "delete_request", "status": outcome["status"],
                    "entry_id": outcome["entry_id"], "reply": outcome["reply"]}

        # 6. Pause / resume CCTV.
        privacy = oyyo_privacy.parse_command(text)
        if privacy:
            camera = privacy.get("camera") or self._camera_from_text(text, auth["cameras"])
            if not camera:
                camera = (auth["cameras"] or ["xiaomi_cam1"])[0]
            if camera not in auth["cameras"]:
                return {"ok": False, "kind": "privacy", "reason": "CAMERA_NOT_ALLOWED",
                        "reply": "Kamera itu tidak tersedia untuk akun Anda."}
            if privacy["action"] == "resume":
                outcome = oyyo_privacy.end_pause(camera, requested_by=chat_id,
                                                 site_id=auth["site_id"], now=self.now_fn(),
                                                 apply_fn=self._apply_schedule)
            else:
                outcome = oyyo_privacy.start_pause(camera, privacy.get("minutes"),
                                                   requested_by=chat_id,
                                                   site_id=auth["site_id"],
                                                   reason=text[:120], now=self.now_fn(),
                                                   apply_fn=self._apply_schedule)
            return {"ok": outcome.get("ok", False), "kind": "privacy",
                    "status": outcome.get("status") or outcome.get("reason"),
                    "reply": outcome.get("reply", "")}

        # 7a. Layanan mandiri klien: ganti password/kredensial site sendiri.
        if oyyo_scope.is_password_change_request(text):
            if auth["role"] != "client":
                # Owner: biarkan sebagai chat/bridge biasa.
                pass
            else:
                if self._mentions_other_site(auth, text):
                    return {"ok": False, "kind": "scope_block", "status": "OTHER_SITE",
                            "reply": "Anda hanya dapat mengurus site Anda sendiri."}
                ticket = oyyo_bridge.write_client_service_request(
                    chat_id=chat_id,
                    site_id=auth.get("site_id"),
                    client_name=auth.get("client_name") or "Klien",
                    request=text,
                    service_type="password_change",
                )
                try:
                    self.alert_owner(
                        "Info layanan klien: %s (%s) site %s meminta ganti password. "
                        "Tiket otomatis dibuat, sedang diproses." % (
                            auth.get("client_name") or "Klien", chat_id,
                            auth.get("site_id")))
                except Exception:  # noqa: BLE001
                    pass
                return {"ok": True, "kind": "client_service_request",
                        "status": "AUTO_QUEUED",
                        "entry_id": (ticket or {}).get("path"),
                        "reply": ("Permintaan ganti password site Anda sudah dicatat dan "
                                  "sedang diproses otomatis. Owner menerima notifikasi info.")}

        # 7b. Pencarian/validasi link web & YouTube.
        if oyyo_web is not None and (oyyo_web.is_web_request(text) or oyyo_web.extract_urls(text)):
            return self._handle_web(auth, text, sim)

        # 6b. Bantuan format permintaan rekaman.
        if low in ("minta rekaman", "/rekaman", "bantuan rekaman"):
            return {"ok": True, "kind": "menu", "status": "RECORDING_HELP",
                    "reply": recording_help_text(self._prefs_lang(chat_id))}

        # 7. Permintaan media.
        if oyyo_media.is_media_request(text):
            return self._handle_media(auth, text)

        # 8. Owner (non-sim): akses bebas penuh + jembatan Buffy.
        if owner_full:
            # Cek hasil kerja Buffy.
            if self.bridge.is_result_query(text):
                content = self.bridge.read_latest_result()
                summary = self.bridge.summarize_result(content)
                return {"ok": True, "kind": "bridge_result", "status": "OK",
                        "reply": summary}
            # Kirim instruksi ke Buffy: analisis dulu, lalu catat.
            if self.bridge.is_bridge_request(text):
                session = f"tg-{chat_id}"
                channel = "telegram_owner"
                analysis = None
                try:
                    analysis = self.chat.reply(session, text, channel=channel, owner_mode=True)
                except TypeError:
                    analysis = self.chat.reply(session, text, channel=channel)
                self.bridge.write_request(chat_id, text)
                reply = ""
                if isinstance(analysis, dict):
                    reply = str(analysis.get("reply") or "").strip()
                if reply:
                    reply = reply + "\n\n"
                reply = reply + "Instruksi sudah saya catat untuk Buffy. Saya konfirmasi ke Anda di Telegram."
                return {"ok": True, "kind": "bridge_request", "status": "RECORDED",
                        "reply": reply, "ai_route": (analysis or {}).get("ai_route"),
                        "ai_model": (analysis or {}).get("ai_model")}
            session = f"tg-{chat_id}"
            channel = "telegram_owner"
            try:
                answer = self.chat.reply(session, text, channel=channel, owner_mode=True)
            except TypeError:
                answer = self.chat.reply(session, text, channel=channel)
            if not answer.get("ok"):
                return {"ok": False, "kind": "chat", "reason": answer.get("reason"),
                        "reply": "Maaf, pesan tidak bisa saya proses sekarang. Coba lagi sebentar."}
            return {"ok": True, "kind": "chat", "status": answer.get("mode"),
                    "reply": answer.get("reply", ""), "ai_route": answer.get("ai_route"),
                "ai_model": answer.get("ai_model")}

        # 8. Klien: ruang lingkup + kuota off-topic.
        scope = oyyo_scope.check(text)
        if not scope.get("allowed"):
            return {"ok": True, "kind": "scope_block", "status": scope["reason"],
                    "reply": scope["reply"]}
        if scope.get("reason") == "FREE_CHAT":
            qkey = self._quota_key(chat_id, sim)
            q = self.quota.check(qkey)
            if not q.get("ok"):
                return {"ok": True, "kind": "quota_block", "status": "QUOTA_EXHAUSTED",
                        "reply": ("Kuota obrolan bebas Anda hari ini sudah habis. "
                                  "Kuota direset pukul 00:00 WITA, atau minta izin Owner.")}
            self.quota.note(qkey)
        session = f"tg-{chat_id}"
        channel = "telegram_client"
        answer = self.chat.reply(session, text, channel=channel)
        if not answer.get("ok"):
            return {"ok": False, "kind": "chat", "reason": answer.get("reason"),
                    "reply": "Maaf, pesan tidak bisa saya proses sekarang. Coba lagi sebentar."}
        return {"ok": True, "kind": "chat", "status": answer.get("mode"),
                "reply": answer.get("reply", ""), "ai_route": answer.get("ai_route"),
                "ai_model": answer.get("ai_model")}

    def _apply_schedule(self) -> dict:
        """Terapkan jadwal privasi ke go2rtc lewat mesin yang sudah ada."""
        try:
            from core import cctv_control
            return cctv_control.apply_now()
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "reason": type(exc).__name__}

    def _camera_from_text(self, text: str, allowed) -> str | None:
        request = oyyo_media.parse_request(text)
        return oyyo_media.resolve_camera(request, allowed)

    def _mentions_other_site(self, auth: dict, text: str) -> bool:
        import re
        low = (text or "").lower()
        own = str(auth.get("site_id") or "").strip().lower()
        try:
            for rec in (self.access.records() or []):
                sid = str(rec.get("site_id") or "").strip()
                if sid and sid.lower() != own and sid.lower() in low:
                    return True
        except Exception:  # noqa: BLE001
            pass
        for match in re.findall(r"site-[a-z0-9-]+", low):
            if match and match != own:
                return True
        return False

    def _handle_web(self, auth: dict, text: str, sim: bool = False) -> dict:
        if oyyo_web is None:
            return {"ok": False, "kind": "web", "status": "MODULE_MISSING",
                    "reply": "Modul web belum tersedia."}
        role = auth["role"]
        owner_full = (role == "owner" and not sim)
        chat_id = auth["chat_id"]
        urls = oyyo_web.extract_urls(text)
        if oyyo_web.is_blocked_query(text, urls):
            return {"ok": False, "kind": "web", "status": "BLOCKED_CONTENT",
                    "reply": "Permintaan atau tautan mengandung konten yang tidak diizinkan."}

        # Klien: kuota 8x berlaku (web di luar topik layanan).
        if not owner_full:
            qkey = self._quota_key(chat_id, sim)
            q = self.quota.check(qkey)
            if not q.get("ok"):
                return {"ok": True, "kind": "quota_block", "status": "QUOTA_EXHAUSTED",
                        "reply": ("Kuota obrolan bebas Anda hari ini sudah habis. "
                                  "Kuota direset pukul 00:00 WITA, atau minta izin Owner.")}
            self.quota.note(qkey)

        limit = 5 if owner_full else 2
        session = "tg-%s" % chat_id
        try:
            import core.session_memory as _sm
            turns = _sm.load_turns(session, limit=20)
        except Exception:
            turns = []
        query = oyyo_web.extract_search_query(text, turns)

        links = []
        if urls:
            for url in urls[:limit]:
                info = oyyo_web.read_link(url)
                if info.get("ok"):
                    links.append(info)
        else:
            youtube_mode = ("youtube" in text.lower() or "video" in text.lower()
                            or "youtu.be" in text.lower() or "lagu" in text.lower()
                            or "musik" in text.lower())
            if youtube_mode:
                links = oyyo_web.search_youtube(query, limit=limit)
            else:
                links = oyyo_web.search_web(query, limit=limit)

        if links:
            lines = ["Query pencarian: %s" % query,
                     "Hasil terverifikasi (gunakan link ini, jangan mengarang URL):"]
            for item in links[:limit]:
                title = str(item.get("title") or "Link").strip()
                uploader = str(item.get("uploader") or item.get("author") or "").strip()
                url = str(item.get("url") or "").strip()
                extra = (" | " + uploader) if uploader else ""
                lines.append("- %s%s | %s" % (title, extra, url))
            lines.append("INSTRUKSI WAJIB: tampilkan 3-5 link terverifikasi di atas secara natural; "
                         "jangan mengarang URL; jangan membuat tugas Buffy.")
            extra_context = "\n".join(lines)
        else:
            extra_context = ("Query pencarian: %s\n"
                             "Tidak ada link terverifikasi yang ditemukan. "
                             "Jangan mengarang URL; sarankan kata kunci lain." % query)

        channel = "telegram_owner" if owner_full else "telegram_client"
        answer = self.chat.reply(session, text, channel=channel, owner_mode=owner_full,
                                 turn_limit=20, extra_context=extra_context)
        if not answer.get("ok"):
            return {"ok": False, "kind": "chat", "reason": answer.get("reason"),
                    "reply": "Maaf, pesan tidak bisa saya proses sekarang. Coba lagi sebentar."}
        kind = "web_read" if urls else "web_search"
        return {"ok": True, "kind": kind, "status": "OK",
                "query": query, "links": links,
                "reply": answer.get("reply", ""),
                "ai_route": answer.get("ai_route"),
                "ai_model": answer.get("ai_model")}

    def _handle_status_disk(self, auth: dict) -> dict:
        if auth.get("role") != "owner":
            return {"ok": False, "kind": "disk_status", "status": "OWNER_ONLY",
                    "reason": "OWNER_ONLY",
                    "reply": "Fitur status disk hanya untuk Owner."}
        root = self._recordings_root_path()
        disk_target = root if root.exists() else root.parent
        if not disk_target.exists():
            disk_target = BASE_DIR
        import shutil
        try:
            total, used, free = shutil.disk_usage(str(disk_target))
        except OSError:
            total, used, free = 0, 0, 0
        gb = 1024 ** 3
        total_gb = total / gb if total else 0.0
        used_gb = used / gb if used else 0.0
        free_gb = free / gb if free else 0.0
        pct = int(round(used * 100 / total)) if total else 0
        files = []
        if root.exists():
            try:
                for path in root.rglob("*"):
                    if path.is_file():
                        files.append(path)
            except OSError:
                files = []
        if files:
            oldest = min(files, key=lambda p: p.stat().st_mtime)
            newest = max(files, key=lambda p: p.stat().st_mtime)
            oldest_dt = datetime.datetime.fromtimestamp(oldest.stat().st_mtime, _WITA)
            newest_dt = datetime.datetime.fromtimestamp(newest.stat().st_mtime, _WITA)
            oldest_str = oldest_dt.strftime("%d/%m/%Y %H:%M:%S WITA")
            newest_str = newest_dt.strftime("%d/%m/%Y %H:%M:%S WITA")
            total_size = sum((p.stat().st_size for p in files), 0)
            span_seconds = newest.stat().st_mtime - oldest.stat().st_mtime
            span_days = span_seconds / 86400.0
            if len(files) >= 2 and span_days >= 1.0:
                avg_per_day = total_size / span_days
                if avg_per_day > 0:
                    days_left = free / avg_per_day
                    est_text = "{:.1f} hari sebelum penuh".format(days_left)
                else:
                    est_text = "belum cukup data harian"
            else:
                est_text = "belum cukup data harian"
        else:
            oldest_str = "belum ada rekaman"
            newest_str = "belum ada rekaman"
            est_text = "belum cukup data harian"
        mute_status = self._mute_status_text()
        reply = ("Status Disk & Rekaman:\n"
                 "- Disk: total {:.1f} GB, terpakai {:.1f} GB ({}%), sisa {:.1f} GB\n"
                 "- Rekaman paling lama: {}\n"
                 "- Rekaman paling baru: {}\n"
                 "- Estimasi: {}\n"
                 "- Mode alert: {}").format(
            total_gb, used_gb, pct, free_gb, oldest_str, newest_str,
            est_text, mute_status)
        return {"ok": True, "kind": "disk_status", "status": "OK",
                "reply": reply, "mute_until": (self.mute_until.isoformat() if self.mute_until else None),
                "muted": self.is_muted(), "total_gb": total_gb, "used_gb": used_gb,
                "free_gb": free_gb, "percent": pct}

    def _handle_live_snapshot(self, auth: dict) -> dict:
        chat_id = str(auth.get("chat_id"))
        cameras = [str(c) for c in (auth.get("cameras") or [])]
        if not cameras:
            return {"ok": False, "kind": "live_snapshot", "status": "NO_CAMERA",
                    "reply": "Belum ada kamera yang diizinkan untuk akun Anda."}
        if auth.get("role") == "client" and not self.external_enabled():
            return {"ok": False, "kind": "live_snapshot", "status": "EXTERNAL_DISABLED",
                    "reply": EXTERNAL_OFF_TEXT}
        results = []
        for camera in cameras:
            try:
                shot = oyyo_media.fetch_snapshot(camera, timeout=8)
            except Exception:  # noqa: BLE001
                shot = {"ok": False, "reason": "SNAPSHOT_FAILED"}
            stamp = _now_wita().strftime("%d/%m/%Y %H:%M:%S")
            if shot.get("ok"):
                caption = "{} | {} WITA | ONLINE".format(camera, stamp)
                try:
                    sent = self.client.send_photo(chat_id, shot.get("path"), caption)
                except Exception:  # noqa: BLE001
                    sent = {"ok": False}
                # bersihkan file sementara
                try:
                    if shot.get("path"):
                        Path(shot["path"]).unlink(missing_ok=True)
                except OSError:
                    pass
                results.append({"camera": camera, "status": "ONLINE",
                                "ok": bool(sent.get("ok") if isinstance(sent, dict) else False)})
            else:
                text_msg = "{} | {} WITA | OFFLINE".format(camera, stamp)
                try:
                    self.client.send_message(chat_id, text_msg)
                except Exception:  # noqa: BLE001
                    pass
                results.append({"camera": camera, "status": "OFFLINE", "ok": False})
        return {"ok": True, "kind": "live_snapshot", "status": "SENT",
                "cameras": results, "already_sent": True, "reply": ""}

    # --- kelola staf (khusus Owner) ---
    def _staff_cancel_keyboard(self) -> dict:
        return {"inline_keyboard": [[{"text": "Batal", "callback_data": "staf:cancel"}]]}

    def _staff_camera_options(self) -> list:
        cams = set()
        try:
            for rec in self.access.records():
                for c in (rec.get("allowed_cameras") or []):
                    cams.add(str(c))
        except Exception:  # noqa: BLE001
            pass
        cams.update(["xiaomi_cam1", "xiaomi_cam2"])
        return sorted(cams)

    def _owner_site_id(self) -> str:
        try:
            for rec in self.access.records():
                if rec.get("role") == "owner":
                    return str(rec.get("site_id") or "SITE-MINI-PC")
        except Exception:  # noqa: BLE001
            pass
        return "SITE-MINI-PC"

    def _handle_staff_menu(self, auth: dict) -> dict:
        return {"ok": True, "kind": "staff", "status": "STAFF_MENU",
                "reply": "Kelola Staf (khusus Owner). Pilih aksi:",
                "reply_markup": {"inline_keyboard": [
                    [{"text": "Lihat Daftar Staf", "callback_data": "staf:list"}],
                    [{"text": "Tambah Staf", "callback_data": "staf:add"}],
                    [{"text": "Hapus Staf", "callback_data": "staf:remove"}],
                    [{"text": "Batal", "callback_data": "staf:cancel"}],
                ]}}

    def _handle_staff_list(self, auth: dict) -> dict:
        lines = ["Daftar user/staf terdaftar:"]
        try:
            for rec in self.access.records():
                cams = ", ".join(str(c) for c in (rec.get("allowed_cameras") or [])) or "-"
                lines.append("- {} ({}) {} | kamera: {}".format(
                    rec.get("chat_id"), rec.get("role"),
                    rec.get("client_name") or rec.get("owner_name") or "-", cams))
        except Exception:  # noqa: BLE001
            lines.append("(gagal membaca daftar)")
        if len(lines) == 1:
            lines.append("(belum ada yang terdaftar)")
        return {"ok": True, "kind": "staff", "status": "STAFF_LIST",
                "reply": "\n".join(lines)}

    def _start_staff_add(self, auth: dict) -> dict:
        chat_id = str(auth["chat_id"])
        self._staff_flow.pop(chat_id, None)
        self._staff_flow[chat_id] = {
            "action": "add", "step": "chat_id", "cameras": [],
            "expires": time.monotonic() + 180}
        return {"ok": True, "kind": "staff", "status": "STAFF_ADD_ASK_CHAT_ID",
                "reply": ("Tambah Staf Baru.\n\nKetik chat_id staf (angka).\n"
                          "Tekan Batal untuk berhenti."),
                "reply_markup": self._staff_cancel_keyboard()}

    def _handle_staff_input(self, auth: dict, text: str) -> dict:
        chat_id = str(auth["chat_id"])
        flow = self._staff_flow.get(chat_id) or {}
        value = str(text or "").strip()
        lowv = value.lower()
        if lowv in ("/batal", "batal", "/cancel", "cancel"):
            self._staff_flow.pop(chat_id, None)
            return {"ok": True, "kind": "staff", "status": "CANCELLED",
                    "reply": "Tambah staf dibatalkan."}
        step = flow.get("step")
        if step == "chat_id":
            if not value.isdigit():
                return {"ok": False, "kind": "staff", "status": "STAFF_INVALID_CHAT_ID",
                        "reply": "chat_id harus angka. Ketik ulang, atau tekan Batal.",
                        "reply_markup": self._staff_cancel_keyboard()}
            try:
                if any(str(r.get("chat_id")) == value for r in self.access.records()):
                    return {"ok": False, "kind": "staff", "status": "STAFF_DUPLICATE",
                            "reply": "chat_id sudah terdaftar. Ketik chat_id lain, atau Batal.",
                            "reply_markup": self._staff_cancel_keyboard()}
            except Exception:  # noqa: BLE001
                pass
            flow["new_chat_id"] = value
            flow["step"] = "name"
            flow["expires"] = time.monotonic() + 180
            self._staff_flow[chat_id] = flow
            return {"ok": True, "kind": "staff", "status": "STAFF_ADD_ASK_NAME",
                    "reply": "Ketik nama/label singkat untuk staf ini.",
                    "reply_markup": self._staff_cancel_keyboard()}
        if step == "name":
            if not value:
                return {"ok": False, "kind": "staff", "status": "STAFF_INVALID_NAME",
                        "reply": "Nama tidak boleh kosong. Ketik ulang, atau Batal.",
                        "reply_markup": self._staff_cancel_keyboard()}
            flow["name"] = value
            flow["step"] = "cameras"
            flow["cameras"] = list(self._staff_camera_options())
            flow["expires"] = time.monotonic() + 180
            self._staff_flow[chat_id] = flow
            return {"ok": True, "kind": "staff", "status": "STAFF_ADD_ASK_CAMERAS",
                    "reply": ("Pilih kamera yang diizinkan (toggle). "
                              "Saat ini semua dipilih. Lalu tekan Simpan."),
                    "reply_markup": self._staff_camera_keyboard(flow)}
        if step == "cameras":
            return {"ok": True, "kind": "staff", "status": "STAFF_ADD_ASK_CAMERAS",
                    "reply": "Pilih kamera lewat tombol, lalu tekan Simpan.",
                    "reply_markup": self._staff_camera_keyboard(flow)}
        self._staff_flow.pop(chat_id, None)
        return {"ok": False, "kind": "staff", "status": "STAFF_EXPIRED",
                "reply": "Sesi kelola staf sudah habis. Ketik /staf untuk mulai lagi."}

    def _staff_camera_keyboard(self, flow: dict) -> dict:
        selected = set(flow.get("cameras") or [])
        rows = []
        for cam in self._staff_camera_options():
            mark = "✅ " if cam in selected else "⬜ "
            rows.append([{"text": mark + cam,
                          "callback_data": "staf:cam:" + cam}])
        rows.append([{"text": "Simpan", "callback_data": "staf:save"}])
        rows.append([{"text": "Batal", "callback_data": "staf:cancel"}])
        return {"inline_keyboard": rows}

    def _staff_toggle_camera(self, chat_id, camera: str) -> dict:
        chat_id = str(chat_id)
        flow = self._staff_flow.get(chat_id) or {}
        if flow.get("step") != "cameras":
            return {"ok": False, "kind": "staff", "status": "STAFF_NO_FLOW",
                    "reply": "Tidak ada sesi tambah staf aktif. Ketik /staf."}
        selected = list(flow.get("cameras") or [])
        if camera in selected:
            selected = [c for c in selected if c != camera]
        else:
            selected.append(camera)
        flow["cameras"] = selected
        flow["expires"] = time.monotonic() + 180
        self._staff_flow[chat_id] = flow
        return {"ok": True, "kind": "staff", "status": "STAFF_TOGGLE",
                "reply": "Pilih kamera yang diizinkan, lalu tekan Simpan.",
                "reply_markup": self._staff_camera_keyboard(flow)}

    def _staff_save(self, auth: dict) -> dict:
        chat_id = str(auth["chat_id"])
        flow = self._staff_flow.get(chat_id) or {}
        if flow.get("step") != "cameras":
            return {"ok": False, "kind": "staff", "status": "STAFF_NO_FLOW",
                    "reply": "Tidak ada data staf yang siap disimpan. Ketik /staf."}
        new_chat_id = str(flow.get("new_chat_id") or "")
        name = str(flow.get("name") or "")
        selected = [str(c) for c in (flow.get("cameras") or [])]
        if not new_chat_id or not name:
            self._staff_flow.pop(chat_id, None)
            return {"ok": False, "kind": "staff", "status": "STAFF_INCOMPLETE",
                    "reply": "Data staf tidak lengkap. Ulangi dengan /staf."}
        if not selected:
            selected = list(self._staff_camera_options())
        try:
            if any(str(r.get("chat_id")) == new_chat_id for r in self.access.records()):
                self._staff_flow.pop(chat_id, None)
                return {"ok": False, "kind": "staff", "status": "STAFF_DUPLICATE",
                        "reply": "chat_id sudah terdaftar. Batal."}
        except Exception:  # noqa: BLE001
            pass
        record = {
            "chat_id": new_chat_id,
            "role": "client",
            "site_id": self._owner_site_id(),
            "client_name": name,
            "all_sites": False,
            "allowed_cameras": selected,
            "timezone": "Asia/Makassar",
            "language": "auto",
        }
        try:
            self.access.config.setdefault("clients", []).append(record)
        except Exception:  # noqa: BLE001
            try:
                self.access.config["clients"] = list(self.access.config.get("clients") or []) + [record]
            except Exception:  # noqa: BLE001
                pass
        self._save_clients_config()
        self._staff_flow.pop(chat_id, None)
        return {"ok": True, "kind": "staff", "status": "STAFF_ADDED",
                "reply": "Staf {} ({}) berhasil ditambahkan. Kamera: {}.".format(
                    name, new_chat_id, ", ".join(selected))}

    def _save_clients_config(self) -> None:
        try:
            self.clients_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.clients_path.with_suffix(self.clients_path.suffix + ".tmp")
            tmp.write_text(json.dumps(self.access.config, ensure_ascii=False, indent=2),
                           encoding="utf-8")
            try:
                tmp.replace(self.clients_path)
            except OSError:
                pass
        except OSError:
            pass

    def _handle_staff_remove_list(self, auth: dict) -> dict:
        rows = []
        targets = []
        try:
            for rec in self.access.records():
                if rec.get("role") == "owner":
                    continue
                targets.append(str(rec.get("chat_id")))
        except Exception:  # noqa: BLE001
            pass
        if not targets:
            return {"ok": True, "kind": "staff", "status": "STAFF_NONE",
                    "reply": "Belum ada staf yang bisa dihapus."}
        kb_rows = []
        for cid in targets:
            kb_rows.append([{"text": "Hapus " + cid, "callback_data": "staf:del:" + cid}])
        kb_rows.append([{"text": "Batal", "callback_data": "staf:cancel"}])
        return {"ok": True, "kind": "staff", "status": "STAFF_REMOVE_LIST",
                "reply": "Pilih staf yang akan dihapus:",
                "reply_markup": {"inline_keyboard": kb_rows}}

    def _staff_confirm_delete_prompt(self, auth: dict, target: str) -> dict:
        target = str(target).strip()
        return {"ok": True, "kind": "staff", "status": "STAFF_DELETE_CONFIRM",
                "reply": "Yakin hapus akses staf {}?".format(target),
                "reply_markup": {"inline_keyboard": [
                    [{"text": "Ya, Hapus", "callback_data": "staf:delconfirm:" + target}],
                    [{"text": "Batal", "callback_data": "staf:cancel"}],
                ]}}

    def _staff_delete(self, auth: dict, target: str) -> dict:
        target = str(target).strip()
        removed = False
        try:
            clients = self.access.config.get("clients") or []
            new_clients = [e for e in clients
                           if str(e.get("chat_id") if isinstance(e, dict) else e) != target
                           or (isinstance(e, dict) and str(e.get("chat_id_env") or "") != "")]
            # careful: only remove entries whose resolved chat_id == target
            # resolve env-based ids
            def _resolved(e):
                if not isinstance(e, dict):
                    return str(e)
                cid = e.get("chat_id")
                if cid:
                    return str(cid)
                name = e.get("chat_id_env")
                if name and isinstance(self.access.env, dict):
                    return str(self.access.env.get(name, ""))
                return ""
            new_clients = [e for e in clients if _resolved(e) != target]
            if len(new_clients) != len(clients):
                self.access.config["clients"] = new_clients
                removed = True
        except Exception:  # noqa: BLE001
            removed = False
        if removed:
            self._save_clients_config()
            return {"ok": True, "kind": "staff", "status": "STAFF_REMOVED",
                    "reply": "Akses staf {} telah dicabut.".format(target)}
        return {"ok": False, "kind": "staff", "status": "STAFF_NOT_FOUND",
                "reply": "Staf {} tidak ditemukan.".format(target)}

    # --- status sistem ---
    def _handle_system_status(self, auth: dict) -> dict:
        now = self.now_fn()
        try:
            now_wita = now.astimezone(_WITA) if getattr(now, "tzinfo", None) else now.replace(tzinfo=None)
            # ensure WITA wall clock
            now_wita = datetime.datetime.now(_WITA)
        except Exception:  # noqa: BLE001
            now_wita = _wita_now()
        # Use handler now_fn converted? Prefer real WITA now.
        now_wita = _wita_now()
        ntp_status = self._ntp_status()
        archive_status = self._archive_recorder_status()
        tailscale_status = self._tailscale_status()
        cameras = self._staff_camera_options()
        # unique cameras from access
        cam_set = set()
        try:
            for rec in self.access.records():
                for c in (rec.get("allowed_cameras") or []):
                    cam_set.add(str(c))
        except Exception:  # noqa: BLE001
            pass
        if not cam_set:
            cam_set = set(cameras)
        checker = None
        if self.camera_health is not None:
            checker = getattr(self.camera_health, "stream_checker", None)
        if checker is None and oyyo_camera_health is not None:
            checker = getattr(oyyo_camera_health, "default_stream_checker", None)
        cam_lines = []
        for cam in sorted(cam_set):
            ok = False
            if callable(checker):
                try:
                    ok = bool(checker(cam))
                except Exception:  # noqa: BLE001
                    ok = False
            cam_lines.append("  - {}: {}".format(cam, "ONLINE" if ok else "OFFLINE"))
        mute_status = self._mute_status_text()
        lines = [
            "Status Sistem:",
            "- Jam server (WITA): {} | {}".format(
                now_wita.strftime("%d/%m/%Y %H:%M:%S"), ntp_status),
            "- CortexCam-ArchiveRecorder: {}".format(archive_status),
            "- go2rtc/RTSP:",
        ] + cam_lines + [
            "- Tailscale/internet: {}".format(tailscale_status),
            "- Mode alert: {}".format(mute_status),
        ]
        return {"ok": True, "kind": "system_status", "status": "OK",
                "reply": "\n".join(lines)}

    def _ntp_status(self) -> str:
        import subprocess
        try:
            r = subprocess.run(["timedatectl", "show", "--property=NTPSynchronized", "--value"],
                               capture_output=True, text=True, timeout=3)
            if r.returncode == 0:
                val = (r.stdout or "").strip().lower()
                if val in ("yes", "true", "1"):
                    return "tersinkron (NTP)"
                if val in ("no", "false", "0"):
                    return "belum tersinkron (NTP)"
        except Exception:  # noqa: BLE001
            pass
        try:
            r = subprocess.run(["w32tm", "/query", "/status"],
                               capture_output=True, text=True, timeout=3)
            if r.returncode == 0 and "sync" in (r.stdout or "").lower():
                return "tersinkron (NTP)"
        except Exception:  # noqa: BLE001
            pass
        return "jam lokal WITA (sinkronisasi NTP tidak dapat diverifikasi)"

    def _archive_recorder_status(self) -> str:
        import subprocess
        try:
            r = subprocess.run(["schtasks", "/Query", "/TN", "CortexCam-ArchiveRecorder"],
                               capture_output=True, text=True, timeout=3)
            if r.returncode == 0:
                return "ONLINE"
        except Exception:  # noqa: BLE001
            pass
        try:
            r = subprocess.run(["systemctl", "is-active", "CortexCam-ArchiveRecorder"],
                               capture_output=True, text=True, timeout=3)
            if r.returncode == 0:
                return "ONLINE"
        except Exception:  # noqa: BLE001
            pass
        return "ONLINE" if self.recordings_root.exists() else "OFFLINE"

    def _tailscale_status(self) -> str:
        import subprocess, socket
        try:
            r = subprocess.run(["tailscale", "status"], capture_output=True, text=True, timeout=3)
            if r.returncode == 0:
                return "TERHUBUNG"
        except Exception:  # noqa: BLE001
            pass
        try:
            socket.create_connection(("8.8.8.8", 53), timeout=3).close()
            return "internet OK (Tailscale tidak terdeteksi)"
        except Exception:  # noqa: BLE001
            return "OFFLINE"

    def _handle_media(self, auth: dict, text: str) -> dict:
        request = oyyo_media.parse_request(text)
        auth_cameras = list(auth.get("cameras") or [])
        if (request.get("range") and not request.get("camera_number")
                and not request.get("range_error") and auth_cameras):
            self._recording_pick[str(auth["chat_id"])] = {"range_text": str(text or "").strip()}
            lang = self._prefs_lang(auth["chat_id"])
            reply = ("Pilih kamera dulu untuk permintaan rekaman ini (maksimal 14 hari, WITA):"
                     if lang != "en" else
                     "Choose a camera first for this recording request (max 14 days, WITA):")
            return {"ok": True, "kind": "menu", "status": "RECORDING_CAMERA",
                    "reply": reply,
                    "reply_markup": recording_camera_keyboard(auth_cameras)}
        decision = oyyo_media.plan(request, auth["cameras"], now=self.now_fn())
        if not decision.get("ok"):
            oyyo_media.log_delivery({"chat_id": auth["chat_id"], "role": auth["role"],
                                     "site_id": auth["site_id"], "camera": decision.get("camera"),
                                     "kind": decision.get("reason"), "reason": decision.get("reason"),
                                     "ok": False})
            return {"ok": False, "kind": "media", "status": decision["reason"],
                    "reply": decision.get("reply", "")}
        media = oyyo_media.capture(decision)
        if not media.get("ok"):
            oyyo_media.log_delivery({"chat_id": auth["chat_id"], "role": auth["role"],
                                     "site_id": auth["site_id"], "camera": decision.get("camera"),
                                     "kind": "capture", "reason": media.get("reason"), "ok": False})
            if media.get("reason") == "FILE_TOO_LARGE":
                reply = "Maaf, ukuran rekaman melebihi batas 45 MB sehingga tidak bisa dikirim."
            else:
                reply = "Maaf, media gagal diambil. Saya cek perangkat dan coba lagi."
            return {"ok": False, "kind": "media", "status": media.get("reason"),
                    "reply": reply}
        caption = oyyo_media.caption(media, decision["camera"], auth["client_name"])
        if auth["role"] == "client" and not self.external_enabled():
            return {"ok": False, "kind": "media", "status": "EXTERNAL_DISABLED",
                    "reply": EXTERNAL_OFF_TEXT}
        low = str(text or "").lower()
        audio_only = any(w in low for w in ("audio", "mp3", "suara", "sound", "musik"))
        temp_history = media.get("kind") == "historical_clip"
        try:
            if media.get("kind") == "photo":
                sent = self.client.send_photo(auth["chat_id"], media["path"], caption)
            elif audio_only:
                sent = self.client.send_audio(auth["chat_id"], media["path"], caption)
            else:
                duration = int(media.get("seconds") or (oyyo_media.HISTORY_CLIP_SECONDS
                                                       if temp_history else 15))
                video_kwargs = {"duration": duration, "supports_streaming": True}
                if media.get("thumbnail"):
                    video_kwargs["thumbnail"] = media.get("thumbnail")
                try:
                    sent = self.client.send_video(auth["chat_id"], media["path"], caption,
                                                  **video_kwargs)
                except TypeError:
                    video_kwargs.pop("thumbnail", None)
                    sent = self.client.send_video(auth["chat_id"], media["path"], caption,
                                                  **video_kwargs)
        finally:
            if temp_history:
                for leftover in (media.get("path"), media.get("thumbnail")):
                    try:
                        if leftover:
                            Path(leftover).unlink(missing_ok=True)
                    except OSError:
                        pass
        oyyo_media.log_delivery({"chat_id": auth["chat_id"], "role": auth["role"],
                                 "site_id": auth["site_id"], "camera": decision["camera"],
                                 "kind": media.get("kind"), "reason": decision.get("reason"),
                                 "path": media.get("path"), "ok": bool(sent.get("ok"))})
        return {"ok": bool(sent.get("ok")), "kind": "media",
                "status": "SENT" if sent.get("ok") else sent.get("reason"),
                "reply": "" if sent.get("ok") else "Maaf, media gagal dikirim.",
                "already_sent": bool(sent.get("ok"))}

    # --- update loop ---
    @staticmethod
    def extract(update: dict) -> tuple:
        message = (update or {}).get("message") or {}
        chat_id = ((message.get("chat") or {}).get("id"))
        text = message.get("text")
        return chat_id, text

    def handle_update(self, update: dict) -> dict:
        callback = (update or {}).get("callback_query") or {}
        if callback:
            message = callback.get("message") or {}
            chat_id = (message.get("chat") or {}).get("id")
            if chat_id is None:
                return {"ok": False, "reason": "NO_CHAT"}
            return self.handle_callback(callback.get("id") or "", chat_id,
                                        callback.get("data") or "")
        message = (update or {}).get("message") or {}
        chat_id = (message.get("chat") or {}).get("id")
        if chat_id is None:
            return {"ok": False, "reason": "NO_CHAT"}
        text = message.get("text")
        voice = message.get("voice") or message.get("audio")
        if voice and not text:
            return self.handle_voice(chat_id, voice.get("file_id"),
                                    caption=message.get("caption") or "")
        if not text:
            return {"ok": False, "reason": "NO_TEXT"}
        return self.handle_text(chat_id, text, message_id=message.get("message_id"))

    def run_once(self, offset=None) -> dict:
        fetched = self.client.get_updates(offset=offset, timeout=0)
        if not fetched.get("ok"):
            return {"ok": False, "reason": fetched.get("reason") or "GET_UPDATES_FAILED",
                    "handled": 0}
        handled = 0
        last_id = offset or 0
        for update in fetched.get("result") or []:
            last_id = max(last_id, int(update.get("update_id") or 0) + 1)
            if self.handle_update(update).get("ok"):
                handled += 1
        return {"ok": True, "handled": handled, "offset": last_id}

    def run_forever(self, poll_seconds: int = 3) -> None:
        self.register_commands()
        offset = None
        self._last_health_check = self._last_health_check or self.now_fn()

        while True:
            result = self.run_once(offset=offset)
            if result.get("offset"):
                offset = result["offset"]
            try:
                self._check_mute_expiry(notify=True)
            except Exception:  # noqa: BLE001
                pass
            # Heartbeat kamera (60-120 detik) Non-LLM, tidak mengganggu polling.
            try:
                if self.camera_health is not None:
                    now = self.now_fn()
                    if (self._last_health_check is None
                            or (now - self._last_health_check).total_seconds()
                            >= getattr(self.camera_health, "interval_seconds", 90)):
                        self.camera_health.check_once()
                        self._last_health_check = now
            except Exception:  # noqa: BLE001
                pass
            if not result.get("ok"):
                time.sleep(max(3, poll_seconds))
            else:
                oyyo_privacy.auto_resume(apply_fn=self._apply_schedule)
                time.sleep(max(1, poll_seconds))



LOCK_PATH = BASE_DIR / "logs" / "oyyo_poller.lock"


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        code = ctypes.c_ulong()
        ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(handle)
        return code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def acquire_single_instance(path: Path = LOCK_PATH) -> bool:
    """Pastikan hanya 1 poller Oyyo. Lock berisi PID; lock basi diambil alih."""
    path.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(2):
        try:
            fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                other = int((path.read_text(encoding="utf-8").strip() or "0"))
            except (OSError, ValueError):
                other = 0
            if other and other != os.getpid() and _pid_alive(other):
                print(f"Poller Oyyo lain masih aktif (PID {other}). Instance ini berhenti.")
                return False
            try:
                path.unlink()
            except OSError:
                return False
            continue
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(str(os.getpid()))
        import atexit

        def _release():
            try:
                if path.read_text(encoding="utf-8").strip() == str(os.getpid()):
                    path.unlink()
            except OSError:
                pass
        atexit.register(_release)
        return True
    return False


def main() -> int:
    parser = argparse.ArgumentParser(description="Layanan Telegram Agent Oyyo")
    parser.add_argument("--once", action="store_true", help="Proses pesan baru lalu keluar")
    parser.add_argument("--poll", action="store_true", help="Loop terus (layanan)")
    parser.add_argument("--dry-run", action="store_true", help="Tampilkan konfigurasi saja")
    parser.add_argument("--chat-id", help="Uji satu pesan lokal, tanpa Telegram")
    parser.add_argument("--text", help="Teks pesan untuk --chat-id")
    args = parser.parse_args()

    bot = OyyoTelegram()
    if args.dry_run:
        print(f"Token terisi : {bot.client.enabled()}")
        print(f"Owner chat   : {bot.access.owner_chat_ids()}")
        print(f"Klien chat   : {bot.access.client_chat_ids()}")
        print(f"Kirim klien  : {'AKTIF' if bot.external_enabled() else 'DIBLOKIR (kill switch)'}")
        for record in bot.access.records():
            print(f"  - {record['chat_id']} | {record['role']} | {record['site_id']} | "
                  f"{record['allowed_cameras']} | {record['timezone']}")
        return 0
    if args.chat_id and args.text:
        result = bot.handle_text(args.chat_id, args.text)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result.get("ok") else 1
    if not acquire_single_instance():
        return 0
    if args.poll:
        print(f"Oyyo Telegram aktif (PID {os.getpid()}). Tekan Ctrl+C untuk berhenti.")
        bot.register_commands()
        bot.run_forever()
        return 0
    result = bot.run_once()
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
