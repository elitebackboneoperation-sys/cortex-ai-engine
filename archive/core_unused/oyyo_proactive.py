"""SKILL proaktif Agent Oyyo: sapaan 2-3x/minggu, pantun jenaka, soft-selling 1x/minggu.

Aturan:
- Sapaan hanya pukul 09:00-19:00 WITA.
- 2-3 sapaan per minggu, tidak spam: beri jeda minimal 6 jam dari interaksi terakhir
  dan tidak menyapa dua kali di hari yang sama.
- Sekitar 30-40% sapaan diawali pantun jenaka unik (atau rima jenaka Inggris).
- Soft-selling CortexCam AI maksimal 1x per minggu, mengikuti data memory klien.
- State idempoten di logs/oyyo_proactive_state.json.
"""

import datetime
import json
import random
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
STATE_PATH = BASE_DIR / "logs" / "oyyo_proactive_state.json"
WITA = datetime.timezone(datetime.timedelta(hours=8))
WINDOW_START = 9
WINDOW_END = 19
MIN_GAP_HOURS = 6
GREETS_PER_WEEK = (2, 3)
PANTUN_RATIO = 0.40

PANTUN_ID = [
    ("Pagi-pagi makan ketupat,\nminum es kelapa biar segar.\n"
     "Pagi ini Oyyo mau bertanya kabar,\nsudah sarapan atau masih rebahan ya, bosku?"),
    ("Ke pasar beli rambutan,\nsekalian beli buah duku.\n"
     "Udah lama kita nggak ngobrol nih bos,\ngimana kabar proyek kamu, lancar terus?"),
    ("Naik motor lewat jalan raya,\npas lewat depan warung bakso.\n"
     "Oyyo yang ganteng ini menyapa dari sini,\nkamerasama jaringan rutin dicek, kan, bosku?"),
    ("Sore-sore minum teh manis,\nmakan gorengan sambil santai.\n"
     "Kalau kamera CCTV sempat miring,\nOyyo siap bantu benerin, yo!"),
    ("Kucing mengeong di dekat dapur,\nayam berkokok sambil berlari.\n"
     "Sudah berapa kamera yang terpasang tuntas?\nKalau belum semua, kita ngobrol lagi ya!"),
    ("Beli kangkung dicampur terong,\ndimasak ibu pakai tempe.\n"
     "Sistem keamanannya udah aman belum, bos?\nKalau perlu cek, Oyyo siap bantu segera!"),
]

PANTUN_EN = [
    ("Morning coffee, toast so fine,\nhere comes Oyyo, doing just fine.\n"
     "I just wanted to say hello today,\nhow is your project going, by the way?"),
    ("A little rhyme before we chat,\neven if it sounds a bit flat.\n"
     "How is your camera and network doing today,\nanything I can help you to allay?"),
    ("Monday comes and Monday goes,\nOyyo is here with a friendly prose.\n"
     "Have you checked the CCTV stream today,\nor shall we take a quick look, okay?"),
]

GREET_BODY = {
    "id": {
        "plain": ("Semoga harimu lancar ya, bosku. Ada kabar baru dari proyek CCTV "
                  "atau jaringan yang lagi kamu kerjakan? Oyyo siap bantu cek kalau perlu."),
        "need": ("Semoga harimu lancar ya, bosku. Terakhir kita sempat bahas {needs}, "
                 "gimana perkembangannya sekarang? Kalau mau Oyyo bantu tata atau cek, "
                 "tinggal bilang."),
    },
    "en": {
        "plain": ("I hope your day goes well. Any update on the CCTV or network project "
                  "you are working on? I am around if you want a quick check."),
        "need": ("I hope your day goes well. Last time we talked about {needs}, "
                 "how is that going now? Tell me if you want me to help check or plan it."),
    },
}

SOFTSELL = {
    "id": ("Bosku, sekadar tanya, pelayanan dan kualitas sistem CortexCam AI yang "
           "berjalan sekarang masih pas di hati? Kalau ada kebutuhan baru, mulai "
           "pantauan cam yang makin banyak sampai deteksi api dan banjir, solusi "
           "CortexCam AI siap kami sesuaikan hemat buat kamu. Ada yang pengin "
           "dipertimbangkan?"),
    "en": ("Quick check, is the CortexCam AI system and our service still up to "
           "your needs? If you have new sites or want to add more cameras, fire and "
           "flood detection included, we can tailor a CortexCam AI plan for you. "
           "Anything you would like me to look into?"),
}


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


def _week_key(moment: datetime.datetime) -> str:
    year, week, _ = moment.isocalendar()
    return f"{year}-W{week:02d}"


def _in_window(moment: datetime.datetime) -> bool:
    return WINDOW_START <= moment.hour < WINDOW_END


def build_greeting(name: str, language: str = "id", needs: list[str] | None = None,
                   pantun: bool = False) -> str:
    lang = "en" if str(language).lower().startswith("en") else "id"
    if lang == "id":
        head = f"Halo {name}," if name else "Halo bosku,"
    else:
        head = f"Hello {name}," if name else "Hello there,"
    if pantun:
        pool = PANTUN_EN if lang == "en" else PANTUN_ID
        body = random.choice(pool) + "\n\n" + head
        body += (" " + GREET_BODY[lang]["plain"]) if lang == "en" else (" " + GREET_BODY[lang]["plain"])
        return body
    body = GREET_BODY[lang]["need"].format(needs=", ".join(needs)) if needs \
        else GREET_BODY[lang]["plain"]
    return f"{head} {body}"


def build_softsell(language: str = "id") -> str:
    return SOFTSELL["en" if str(language).lower().startswith("en") else "id"]


def _chat_meta(record: dict, prefs_fn=None) -> dict:
    chat_id = str(record.get("chat_id") or "").strip()
    prefs = {}
    if prefs_fn and chat_id:
        try:
            prefs = prefs_fn(chat_id) or {}
        except Exception:  # noqa: BLE001
            prefs = {}
    lang = prefs.get("language") or record.get("language") or "id"
    if lang not in ("id", "en"):
        lang = "id"
    return {"chat_id": chat_id, "name": record.get("client_name") or "",
            "language": lang, "role": record.get("role") or "client"}


def _needs_for(chat_id: str) -> list[str]:
    try:
        from core import oyyo_memory
        for row in oyyo_memory._read_opps():  # noqa: SLF001
            if row["chat_id"] == str(chat_id) and row["needs"]:
                return [n.strip() for n in row["needs"].split(",") if n.strip()]
    except Exception:  # noqa: BLE001
        pass
    return []


def run(bot, now: datetime.datetime | None = None, rng=None) -> dict:
    """Cek dan kirim sapaan proaktif / soft-selling. Dipanggil berkala oleh layanan."""
    moment = now or datetime.datetime.now(WITA)
    if getattr(moment, "tzinfo", None) is None:
        moment = moment.replace(tzinfo=WITA)
    rnd = rng or random
    if not _in_window(moment):
        return {"ok": True, "sent": [], "reason": "OUTSIDE_WINDOW"}
    if not bot.external_enabled():
        return {"ok": True, "sent": [], "reason": "EXTERNAL_DISABLED"}
    try:
        from core import oyyo_memory, oyyo_user_prefs, telegram_access
        access = bot.access if hasattr(bot, "access") else telegram_access.TelegramAccess()
        records = access.records() if hasattr(access, "records") else []
    except Exception:  # noqa: BLE001
        return {"ok": True, "sent": [], "reason": "NO_ACCESS"}
    state = _load_state()
    week = _week_key(moment)
    today = moment.date().isoformat()
    sent: list[dict] = []
    changed = False
    for record in records:
        meta = _chat_meta(record, getattr(bot, "_prefs", None))
        chat_id = meta["chat_id"]
        if not chat_id or meta["role"] != "client":
            continue
        item = state.setdefault(chat_id, {})
        if item.get("week") != week:
            item.clear()
            item["week"] = week
            item["greets"] = []
            changed = True
        # --- sapaan proaktif ---
        greets = item.get("greets") or []
        target = item.get("target")
        if target not in GREETS_PER_WEEK:
            target = rnd.choice(GREETS_PER_WEEK) if hasattr(rnd, "choice") \
                else GREETS_PER_WEEK[0]
            item["target"] = target
            changed = True
        last_int = oyyo_memory.last_interaction(chat_id)
        if last_int is not None and getattr(last_int, "tzinfo", None) is None:
            last_int = last_int.replace(tzinfo=WITA)
        gap_ok = (last_int is None or
                  (moment - last_int) >= datetime.timedelta(hours=MIN_GAP_HOURS))
        if (today not in greets and len(greets) < target and gap_ok
                and rnd.random() < 0.35):
            pantun = rnd.random() < PANTUN_RATIO
            text = build_greeting(meta["name"], meta["language"],
                                  _needs_for(chat_id), pantun=pantun)
            if bot.send(chat_id, text, role="client").get("ok"):
                greets.append(today)
                item["greets"] = greets
                item["last_greet"] = moment.isoformat(timespec="seconds")
                changed = True
                sent.append({"chat_id": chat_id, "kind": "greeting", "pantun": pantun})
        # --- soft-selling 1x/minggu ---
        if item.get("last_softsell") != week and rnd.random() < 0.15:
            text = build_softsell(meta["language"])
            if bot.send(chat_id, text, role="client").get("ok"):
                item["last_softsell"] = week
                changed = True
                sent.append({"chat_id": chat_id, "kind": "softsell"})
    if changed:
        _save_state(state)
    return {"ok": True, "sent": sent, "reason": "OK" if sent else "NOT_DUE"}
