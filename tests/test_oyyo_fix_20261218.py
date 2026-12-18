"""Uji regresi perbaikan 18 Des 2026: identitas, Laporan Pagi, TTS hanya /voice,
quota guard 00:00 WITA, dan lock poller tunggal. Offline, tanpa Telegram."""

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import oyyo_telegram_handler as h  # noqa: E402
from core import qa_quota_guard  # noqa: E402
from test_oyyo_telegram import FakeChat, FakeClient, make_access, make_handler  # noqa: E402

RESULTS = []


def check(name, cond, detail=""):
    RESULTS.append(bool(cond))
    print(("PASS " if cond else "FAIL ") + name + (f"  [{detail}]" if detail and not cond else ""))


class VoiceClient(FakeClient):
    def send_voice(self, chat_id, path, caption=""):
        self.calls.append({"method": "sendVoice", "chat_id": str(chat_id), "path": str(path)})
        return {"ok": True}


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="oyyo_fix_"))
    # --- Laporan Pagi tidak nyasar ---
    check("REP-1 'laporan pagi' tetap jalan", h.report_slot("laporan pagi") == "morning")
    check("REP-2 '/laporan malam' jalan", h.report_slot("/laporan malam") == "night")
    check("REP-3 keluhan bug tidak memicu laporan",
          h.report_slot("kenapa laporan pagi nyasar ke chat?") is None)
    check("REP-4 kalimat panjang tidak memicu laporan",
          h.report_slot("tolong cek laporan hari ini apakah kamera dua sudah normal kembali") is None)
    check("REP-5 /voice tidak dibajak laporan", h.report_slot("/voice laporan pagi") is None)

    # --- TTS hanya lewat /voice ---
    client = VoiceClient()
    bot = make_handler(tmp, client, make_access(tmp), chat=FakeChat("Kamera aman Bos."))
    bot.prefs_path = tmp / "prefs.json"
    synth = []
    bot._voice_synthesizer = lambda text, path=None: (synth.append(text) or str(tmp / "v.ogg"))
    (tmp / "v.ogg").write_bytes(b"x")
    bot.handle_text("999", "halo oyyo apa kabar")
    check("TTS-1 chat biasa Owner dibalas teks, tanpa suara",
          "sendVoice" not in client.methods() and synth == [], str(client.methods()))
    bot.handle_text("999", "/voice_on")
    client.calls.clear()
    bot.handle_text("999", "halo lagi")
    check("TTS-2 /voice_on tidak lagi menyalakan auto-TTS",
          "sendVoice" not in client.methods(), str(client.methods()))
    (tmp / "v.ogg").write_bytes(b"x")
    client.calls.clear()
    bot.handle_text("999", "/voice status kamera")
    check("TTS-3 /voice <teks> mengirim voice", "sendVoice" in client.methods(), str(client.methods()))
    client.calls.clear()
    bot.handle_text("555", "/voice halo")
    check("TTS-4 klien tidak bisa /voice", "sendVoice" not in client.methods())

    # --- quota guard ---
    env = {"OWNER_TELEGRAM_IDS": "9176514333"}
    check("Q-1 Owner 9176514333 terdeteksi", qa_quota_guard.is_owner("9176514333", env))
    check("Q-2 klien diblokir Haiku", not qa_quota_guard.allow_haiku("555", env=env))
    check("Q-3 handler memakai QuotaGuard default",
          isinstance(h.OyyoTelegram(client=FakeClient(), access=make_access(tmp),
                                    chat=FakeChat(), env={}).quota, qa_quota_guard.QuotaGuard))

    # --- lock poller tunggal ---
    lock = tmp / "poller.lock"
    first = h.acquire_single_instance(lock)
    check("LOCK-1 instance pertama dapat lock", first and lock.read_text().strip() == str(os.getpid()))
    stale = tmp / "stale.lock"
    stale.write_text("999999", encoding="utf-8")
    check("LOCK-2 lock basi (PID mati) diambil alih", h.acquire_single_instance(stale))

    print(f"RINGKASAN: {sum(RESULTS)}/{len(RESULTS)} lulus")
    return 0 if all(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
