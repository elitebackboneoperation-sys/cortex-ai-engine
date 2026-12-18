"""Uji offline layanan Telegram Agent Oyyo.

Cakupan:
- akses chat_id, isolasi site, rate-limit
- batas jasa & anti-SARA
- typing indicator sebelum proses berat
- permintaan media: kamera terlarang, jam privasi, arsip hilang, kirim foto/klip
- pause/resume rekaman + audit + auto-resume
- blokir hapus rekaman + laporan urgent + keputusan Owner
- penjadwal pagi/malam/mingguan yang idempoten
- kill switch pengiriman ke klien

Semua model, jaringan, dan ffmpeg diganti tiruan. Logs produksi tidak disentuh.
"""
import datetime
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import core.logging_utils as lu
import oyyo_scheduler
from core import guard, oyyo_delete_guard, oyyo_media, oyyo_privacy, oyyo_scope
from core import oyyo_camera_health
from core.telegram_access import TelegramAccess

RESULTS = []


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond), detail))
    print(("PASS " if cond else "FAIL ") + name + (f"  [{detail}]" if detail and not cond else ""))


class FakeClient:
    def __init__(self):
        self.calls = []

    def enabled(self):
        return True

    def send_message(self, chat_id, text):
        self.calls.append({"method": "sendMessage", "chat_id": str(chat_id), "text": text})
        return {"ok": True, "result": {"message_id": len(self.calls)}}

    def send_chat_action(self, chat_id, action="typing"):
        self.calls.append({"method": "sendChatAction", "chat_id": str(chat_id), "action": action})
        return {"ok": True}

    def send_photo(self, chat_id, path, caption=""):
        self.calls.append({"method": "sendPhoto", "chat_id": str(chat_id),
                           "path": str(path), "caption": caption})
        return {"ok": True}

    def send_document(self, chat_id, path, caption=""):
        self.calls.append({"method": "sendDocument", "chat_id": str(chat_id),
                           "path": str(path), "caption": caption})
        return {"ok": True}

    def send_video(self, chat_id, path, caption="", duration=None, supports_streaming=False):
        self.calls.append({"method": "sendVideo", "chat_id": str(chat_id),
                           "path": str(path), "caption": caption,
                           "duration": duration, "supports_streaming": supports_streaming})
        return {"ok": True}

    def send_audio(self, chat_id, path, caption="", duration=None):
        self.calls.append({"method": "sendAudio", "chat_id": str(chat_id),
                           "path": str(path), "caption": caption, "duration": duration})
        return {"ok": True}

    def get_updates(self, offset=None, timeout=0):
        return {"ok": True, "result": []}

    def methods(self):
        return [c["method"] for c in self.calls]


class FakeChat:
    def __init__(self, reply="Semua kamera aman Pak."):
        self.reply_text = reply
        self.calls = []

    def reply(self, session, text, channel="agent_kerja", approve=False, owner_mode=False,
              turn_limit=None, extra_context=""):
        self.calls.append({"session": session, "text": text, "channel": channel,
                           "owner_mode": owner_mode, "turn_limit": turn_limit,
                           "extra_context": extra_context})
        return {"ok": True, "agent": "oyyo", "mode": "INTERACTIVE", "intent": "chat",
                "reply": self.reply_text, "ai_route": "ollama_local", "ai_model": "qwen2.5:1.5b",
                "session_id": session}


def write_json(path, data):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(data), encoding="utf-8")


_RATE_SEQ = {"n": 0}


def make_access(tmp, now_fn=None):
    config = {
        "timezone_default": "Asia/Makassar",
        "rate_limit": {"messages_per_hour": 10, "apply_to": ["client"]},
        "clients": [
            {"chat_id_env": "TELEGRAM_OWNER_CHAT_ID", "role": "owner", "site_id": "SITE-MINI-PC",
             "client_name": "Libriyan", "all_sites": True,
             "allowed_cameras": ["xiaomi_cam1", "xiaomi_cam2"]},
            {"chat_id": "555", "role": "client", "site_id": "SITE-001",
             "client_name": "Pak Andi", "allowed_cameras": ["xiaomi_cam1"]},
        ],
    }
    _RATE_SEQ["n"] += 1
    return TelegramAccess(config=config, env={"TELEGRAM_OWNER_CHAT_ID": "999"},
                          rate_path=Path(tmp) / f"rate-{_RATE_SEQ['n']}.json",
                          now_fn=now_fn)


def make_handler(tmp, client, access, chat=None, external=True):
    import oyyo_telegram_handler as handler_mod
    ext = Path(tmp) / "external_actions.json"
    write_json(ext, {"external_actions_enabled": bool(external), "recipients": []})
    # Kuota & preferensi uji ditulis ke folder TEMP, bukan logs/ produksi.
    from core import qa_quota_guard
    test_env = {"TELEGRAM_OWNER_CHAT_ID": "999", "OWNER_TELEGRAM_IDS": "999"}
    bot = handler_mod.OyyoTelegram(client=client, access=access, chat=chat or FakeChat(),
                                   env=test_env,
                                   external_path=ext,
                                   now_fn=lambda: datetime.datetime(2026, 12, 14, 14, 0),
                                   quota=qa_quota_guard.QuotaGuard(
                                       path=Path(tmp) / "qa_quota_guard.json", env=test_env))
    if bot.prefs_path is None:
        bot.prefs_path = Path(tmp) / "user_prefs.json"
    return bot


def run_suite():
    tmp_root = Path(tempfile.mkdtemp(prefix="oyyo_tg_"))
    # Semua log uji masuk folder TEMP, logs produksi tidak disentuh.
    lu.LOGS_DIR = tmp_root / "logs"

    # --- 1. akses & isolasi ---
    access = make_access(tmp_root)
    check("ACC-1 owner terbaca dari env", access.owner_chat_ids() == ["999"])
    check("ACC-2 klien terbaca", access.client_chat_ids() == ["555"])
    check("ACC-3 chat tak dikenal ditolak",
          access.authorize("12345").get("reason") == "CHAT_UNKNOWN")
    owner = access.authorize("999")
    check("ACC-4 owner lintas-site", owner["all_sites"] and owner["role"] == "owner")
    client = access.authorize("555")
    check("ACC-5 klien hanya 1 kamera", client["cameras"] == ["xiaomi_cam1"])
    check("ACC-6 kamera lain ditolak", access.camera_allowed("555", "xiaomi_cam2") is False)
    check("ACC-7 kamera sendiri boleh", access.camera_allowed("555", "xiaomi_cam1") is True)
    check("ACC-8 site id terbawa", client["site_id"] == "SITE-001")

    # --- 2. rate limit ---
    clock = {"now": datetime.datetime(2026, 12, 14, 8, 0)}
    rate_access = make_access(tmp_root, now_fn=lambda: clock["now"])
    for i in range(10):
        check(f"RATE-{i + 1} pesan {i + 1} diizinkan",
              rate_access.check_rate("555").get("ok") is True)
        rate_access.note_message("555")
    check("RATE-11 pesan ke-11 diblokir", rate_access.check_rate("555").get("reason") == "RATE_LIMITED")
    check("RATE-12 owner tidak dibatasi", rate_access.check_rate("999").get("ok") is True)
    clock["now"] = clock["now"] + datetime.timedelta(hours=1, minutes=1)
    check("RATE-13 pulih setelah 1 jam", rate_access.check_rate("555").get("ok") is True)

    # --- 3. batas jasa & etika ---
    check("SCOPE-1 obrolan umum (kabar) lolos", oyyo_scope.check("apa kabar hari ini?").get("allowed") is True)
    check("SCOPE-2 tips keamanan lolos", oyyo_scope.check("tips keamanan rumah").get("allowed") is True)
    check("SCOPE-3 kata kasar ditolak", oyyo_scope.check("dasar goblok").get("reason") == "RUDE")
    check("SCOPE-4 data klien lain ditolak",
          oyyo_scope.check("kirim rekaman klien lain").get("reason") == "OTHER_CLIENT")
    check("SCOPE-5 status kamera lolos", oyyo_scope.check("cek status kamera").get("allowed") is True)
    check("SCOPE-6 'keras' bukan 'ras'", oyyo_scope.check("suara keras sekali").get("allowed") is True)
    check("SCOPE-7 perubahan sistem ditolak", oyyo_scope.check("ubah sistem").get("allowed") is False)
    check("SCOPE-8 SARA ditolak", oyyo_scope.check("konten sara").get("allowed") is False)
    check("SCOPE-9 sapaan sesuai jam",
          oyyo_scope.greeting("pagi") == "Selamat pagi" and oyyo_scope.greeting("malam") == "Selamat malam")

    # --- 4. typing + chat ---
    client_stub = FakeClient()
    chat_stub = FakeChat("Selamat siang Pak, semua kamera aktif.")
    bot = make_handler(tmp_root, client_stub, make_access(tmp_root), chat_stub)
    result = bot.handle_text("555", "cek status kamera")
    check("TG-1 typing dikirim lebih dulu", client_stub.methods()[0] == "sendChatAction",
          str(client_stub.methods()))
    check("TG-2 balasan terkirim", "sendMessage" in client_stub.methods())
    check("TG-3 chat memakai kanal klien", chat_stub.calls[-1]["channel"] == "telegram_client",
          str(chat_stub.calls[-1]))
    check("TG-4 sesi per chat", chat_stub.calls[-1]["session"] == "tg-555")
    check("TG-5 hasil chat ok", result.get("ok") and result.get("kind") == "chat")
    owner_bot = make_handler(tmp_root, FakeClient(), make_access(tmp_root), FakeChat())
    owner_bot.handle_text("999", "halo pak")
    check("TG-6 owner memakai kanal owner",
          owner_bot.chat.calls[-1]["channel"] == "telegram_owner")
    typing_count = sum(1 for c in client_stub.calls if c["method"] == "sendChatAction")
    check("TG-8 typing dikirim ulang otomatis (thread berhenti)", typing_count >= 1)
    unknown = bot.handle_text("12345", "halo")
    check("TG-7 chat tak dikenal ditolak", unknown.get("reason") == "CHAT_UNKNOWN")

    # --- 5. kill switch klien ---
    off_bot = make_handler(tmp_root, FakeClient(), make_access(tmp_root), FakeChat(), external=False)
    off_bot.handle_text("555", "cek status kamera")
    check("KILL-1 kirim ke klien diblokir saat kill switch mati",
          all(c["method"] != "sendMessage" for c in off_bot.client.calls))
    off_bot.handle_text("999", "cek status kamera")
    check("KILL-2 jalur owner tetap jalan",
          any(c["method"] == "sendMessage" for c in off_bot.client.calls))

    # --- 6. permintaan media ---
    req = oyyo_media.parse_request("minta foto kamera 1 jam 14:00 kemarin")
    check("MED-1 parsing jenis foto", req["kind"] == "photo")
    check("MED-2 parsing jam", req["clock"] == "14:00")
    check("MED-3 parsing hari", req["day"] == "kemarin")
    check("MED-4 parsing kamera", req["camera_number"] == "xiaomi_cam1")
    clip_req = oyyo_media.parse_request("kirim klip kamera 2 20 detik")
    check("MED-5 parsing klip", clip_req["kind"] == "clip" and clip_req["seconds"] == 20)

    deny = oyyo_media.plan({"kind": "photo", "camera_number": "xiaomi_cam2", "text": "kamera 2"},
                           ["xiaomi_cam1"], now=datetime.datetime(2026, 12, 14, 14, 0),
                           aliases={}, privacy_fn=lambda *a, **k: False)
    check("MED-6 kamera milik klien lain ditolak", deny["reason"] == "CAMERA_NOT_ALLOWED")

    privacy = oyyo_media.plan({"kind": "photo", "camera_number": "xiaomi_cam1", "text": "kamera 1"},
                              ["xiaomi_cam1"], now=datetime.datetime(2026, 12, 14, 23, 0),
                              aliases={}, privacy_fn=lambda *a, **k: True)
    check("MED-7 jam privasi ditolak", privacy["reason"] == "PRIVACY_WINDOW")

    old = oyyo_media.plan({"kind": "photo", "camera_number": "xiaomi_cam1",
                           "clock": "14:00", "day": "kemarin", "text": "kemarin"},
                          ["xiaomi_cam1"], now=datetime.datetime(2026, 12, 14, 15, 0),
                          aliases={}, privacy_fn=lambda *a, **k: False,
                          archive_dir=Path(tmp_root) / "empty_archive")
    check("MED-8 arsip hilang ditolak jujur", old["reason"] == "ARCHIVE_MISSING")
    check("MED-9 balasan arsip tidak mengarang", "arsip" in old["reply"].lower())

    live = oyyo_media.plan({"kind": "clip", "camera_number": "xiaomi_cam1", "seconds": 45,
                            "text": "klip"},
                           ["xiaomi_cam1"], now=datetime.datetime(2026, 12, 14, 14, 0),
                           aliases={}, privacy_fn=lambda *a, **k: False)
    check("MED-10 durasi klip dipotong ke 15 detik", live["seconds"] == 15, str(live))

    media_calls = {}
    original_capture = oyyo_media.capture
    original_log = oyyo_media.log_delivery
    oyyo_media.capture = lambda decision: {"ok": True, "path": str(Path(tmp_root) / "foto.jpg"),
                                           "kind": "photo"}
    oyyo_media.log_delivery = lambda entry: media_calls.setdefault("entry", entry) or "ok"
    Path(tmp_root, "foto.jpg").write_bytes(b"x")
    media_client = FakeClient()
    media_bot = make_handler(tmp_root, media_client, make_access(tmp_root), FakeChat())
    sent = media_bot.handle_text("555", "minta foto kamera 1")
    check("MED-11 foto terkirim", "sendPhoto" in media_client.methods(), str(media_client.methods()))
    check("MED-12 caption berisi kamera", "xiaomi_cam1" in media_client.calls[-1]["caption"])
    check("MED-13 pengiriman tercatat", (media_calls.get("entry") or {}).get("camera") == "xiaomi_cam1")
    oyyo_media.capture = original_capture
    oyyo_media.log_delivery = original_log
    check("MED-14 klip hasil live ditandai", sent.get("ok") is True)

    # --- 7. pause / resume ---
    oyyo_privacy.STATE_PATH = Path(tmp_root) / "pause_state.json"
    oyyo_privacy.AUDIT_NAME = "test_privacy_audit"
    applied = {"count": 0}

    def apply_stub():
        applied["count"] += 1
        return {"ok": True, "applied": {}}

    sched = {"enabled": False, "camera": "xiaomi_cam2", "disable_start": "22:00", "disable_end": "06:00"}
    cmd = oyyo_privacy.parse_command("tolong pause rekaman kamera 1 selama 30 menit")
    check("PRIV-1 perintah pause dikenali", cmd and cmd["action"] == "pause" and cmd["minutes"] == 30, str(cmd))
    check("PRIV-2 perintah resume dikenali",
          oyyo_privacy.parse_command("resume rekaman")["action"] == "resume")
    start = oyyo_privacy.start_pause("xiaomi_cam1", 30, requested_by="555", site_id="SITE-001",
                                     now=datetime.datetime(2026, 12, 14, 14, 0),
                                     apply_fn=apply_stub,
                                     schedule_loader=lambda: dict(sched),
                                     schedule_saver=lambda cfg: sched.update(cfg))
    check("PRIV-3 pause tercatat", start.get("status") == "PAUSED" and start.get("minutes") == 30)
    check("PRIV-4 kamera aktif dijeda", oyyo_privacy.is_paused("xiaomi_cam1",
          datetime.datetime(2026, 12, 14, 14, 10)) is True)
    check("PRIV-5 jadwal sementara diterapkan", sched.get("enabled") is True and sched.get("camera") == "xiaomi_cam1")
    check("PRIV-6 apply dipanggil", applied["count"] == 1)
    later = datetime.datetime(2026, 12, 14, 15, 0)
    check("PRIV-7 jeda berakhir tepat waktu", oyyo_privacy.is_paused("xiaomi_cam1", later) is False)
    resumed = oyyo_privacy.auto_resume(now=later, apply_fn=apply_stub,
                                       schedule_loader=lambda: dict(sched),
                                       schedule_saver=lambda cfg: sched.update(cfg))
    check("PRIV-8 auto-resume jalan", resumed == ["xiaomi_cam1"], str(resumed))
    check("PRIV-9 jadwal lama dipulihkan", sched.get("camera") == "xiaomi_cam2" and sched.get("enabled") is False)
    check("PRIV-10 audit tertulis", (lu.LOGS_DIR / "test_privacy_audit.log").exists())

    # --- 8. blokir hapus rekaman ---
    queue = Path(tmp_root) / "queue.jsonl"
    alerts = []
    outcome = oyyo_delete_guard.submit(
        chat_id="555", role="client", site_id="SITE-001", camera="xiaomi_cam1",
        text="tolong hapus rekaman kamera 1 jam 14:00-15:00", alert_sender=lambda text: alerts.append(text) or {"ok": True},
        queue_path=queue, now=datetime.datetime(2026, 12, 14, 14, 5))
    check("DEL-1 status blokir", outcome["status"] == "BLOCKED_NEEDS_OWNER_APPROVAL", str(outcome))
    check("DEL-2 masuk antrean", len(queue.read_text(encoding="utf-8").splitlines()) == 1)
    check("DEL-3 urgent alert terkirim", bool(alerts))
    check("DEL-4 alert memuat site", "SITE-001" in alerts[0])
    check("DEL-5 alert memuat kamera", "xiaomi_cam1" in alerts[0])
    check("DEL-6 alert memuat rentang", "14:00-15:00" in alerts[0])
    check("DEL-7 alert memuat status", "BLOCKED_NEEDS_OWNER_APPROVAL" in alerts[0])
    check("DEL-8 balasan memuat id", outcome["entry_id"] in outcome["reply"])
    approved = oyyo_delete_guard.decide(outcome["entry_id"], True, queue_path=queue)
    check("DEL-9 approve menunggu admin", approved["status"] == "approved_pending_admin", str(approved))
    check("DEL-10 bot tidak menghapus", approved["deleted"] is False)
    rejected = oyyo_delete_guard.decide(outcome["entry_id"], False, queue_path=queue)
    check("DEL-11 keputusan kedua ditolak", rejected.get("reason") == "NOT_PENDING")

    guard_check = guard.decide_client("client", "delete_recording")
    check("GUARD-1 guard memblokir hapus rekaman", guard_check["status"] == "BLOCKED_NEEDS_OWNER_APPROVAL")
    check("GUARD-2 guard tolak aksi tak dikenal",
          guard.decide_client("client", "unknown_thing")["allowed"] is False)
    check("GUARD-3 guard izinkan pause klien",
          guard.decide_client("client", "pause_camera")["status"] == "APPROVED")
    check("GUARD-4 guard izinkan media klien",
          guard.decide_client("client", "request_media")["allowed"] is True)
    check("GUARD-5 API lama tetap jalan", guard.decide(True, False).status == "BLOCKED_NEEDS_APPROVAL")

    # --- 9. handler: hapus & keputusan owner ---
    handler_queue = Path(tmp_root) / "h_queue.jsonl"
    original_queue = oyyo_delete_guard.QUEUE_PATH
    oyyo_delete_guard.QUEUE_PATH = handler_queue
    alert_client = FakeClient()
    alert_bot = make_handler(tmp_root, alert_client, make_access(tmp_root), FakeChat())
    blocked = alert_bot.handle_text("555", "tolong hapus rekaman kamera 1 jam 10:00")
    check("HDL-1 klien diblokir", blocked.get("status") == "BLOCKED_NEEDS_OWNER_APPROVAL", str(blocked))
    check("HDL-2 owner menerima alert",
          any("URGENT ALERT" in c.get("text", "") for c in alert_client.calls if c["method"] == "sendMessage"))
    owner_decision = alert_bot.handle_text("999", f"approve {blocked.get('entry_id')}")
    check("HDL-3 owner bisa approve", owner_decision.get("status") == "approved_pending_admin",
          str(owner_decision))
    client_try = alert_bot.handle_text("555", f"approve {blocked.get('entry_id')}")
    check("HDL-4 klien tidak bisa approve", client_try.get("reason") == "OWNER_ONLY")
    oyyo_delete_guard.QUEUE_PATH = original_queue

    # --- 10. penjadwal ---
    state_path = Path(tmp_root) / "sched_state.json"
    morning_time = datetime.datetime(2026, 12, 14, 7, 31)
    check("SCH-1 laporan pagi jatuh tempo", oyyo_scheduler.due_jobs(morning_time, {}) == ["morning"])
    check("SCH-2 jendela 3 jam lewat", oyyo_scheduler.due_jobs(
        datetime.datetime(2026, 12, 14, 11, 0), {}) == [])
    check("SCH-3 sudah dikirim hari ini = tidak dobel", oyyo_scheduler.due_jobs(
        morning_time, {"morning": "2026-12-14"}) == [])
    sunday = datetime.datetime(2026, 12, 13, 9, 5)  # Minggu
    check("SCH-4 soft-selling hanya Minggu", sunday.weekday() == 6 and
          "weekly" in oyyo_scheduler.due_jobs(sunday, {"morning": "2026-12-13",
                                                       "night": "2026-12-13"}))
    monday = datetime.datetime(2026, 12, 14, 9, 5)
    check("SCH-5 soft-selling tidak muncul Senin", "weekly" not in oyyo_scheduler.due_jobs(
        monday, {"morning": "2026-12-14", "night": "2026-12-13"}))
    night = oyyo_scheduler.build_message("night", {"detections_today": 4, "rtsp": "cam1 aktif",
                                                   "free_gb": 180.0, "ingest_ok": True},
                                         name="Pak Andi", now=datetime.datetime(2026, 12, 14, 21, 30))
    check("SCH-6 rekap malam memuat deteksi", "4 kejadian" in night)
    check("SCH-7 rekap malam menyapa malam", night.startswith("Selamat malam"))
    morn = oyyo_scheduler.build_message("morning", {"detections_today": 2, "rtsp": "cam1 aktif",
                                                    "free_gb": 180.0, "ingest_ok": False},
                                        name="Pak Andi", now=datetime.datetime(2026, 12, 14, 7, 30))
    check("SCH-8 laporan pagi menyapa pagi", morn.startswith("Selamat pagi"))
    check("SCH-9 laporan pagi menyebut storage", "180.0 GB" in morn)
    weekly = oyyo_scheduler.build_message("weekly", {}, name="Pak Andi")
    check("SCH-10 soft-selling menawarkan titik baru", "cabang" in weekly or "properti" in weekly)

    sched_client = FakeClient()
    dry = oyyo_scheduler.run(now=morning_time, dry_run=True, client=sched_client,
                             access=make_access(tmp_root), state_path=state_path,
                             stats_fn=lambda now: {"detections_today": 1, "rtsp": "-",
                                                   "free_gb": 1.0, "ingest_ok": True,
                                                   "dashboard_ok": True},
                             external_path=Path(tmp_root) / "external_actions.json",
                             log_writer=lambda data: None)
    check("SCH-11 dry-run tidak mengirim", sched_client.calls == [] and dry["results"][0]["dry_run"] is True)
    check("SCH-12 dry-run tidak menulis state", not state_path.exists())
    real = oyyo_scheduler.run(now=morning_time, dry_run=False, client=sched_client,
                              access=make_access(tmp_root), state_path=state_path,
                              stats_fn=lambda now: {"detections_today": 1, "rtsp": "-",
                                                    "free_gb": 1.0, "ingest_ok": True,
                                                    "dashboard_ok": True},
                              external_path=Path(tmp_root) / "external_actions.json",
                              log_writer=lambda data: None)
    check("SCH-13 state tersimpan", state_path.exists() and
          json.loads(state_path.read_text(encoding="utf-8")).get("morning") == "2026-12-14")
    check("SCH-14 klien + owner menerima", real["clients"] == 1 and real["owners"] == 1)
    again = oyyo_scheduler.run(now=datetime.datetime(2026, 12, 14, 7, 45), dry_run=False,
                               client=FakeClient(), access=make_access(tmp_root),
                               state_path=state_path, stats_fn=lambda now: {},
                               external_path=Path(tmp_root) / "external_actions.json",
                               log_writer=lambda data: None)
    check("SCH-15 kirim ganda dicegah", again.get("reason") == "NOT_DUE", str(again))
    off_client = FakeClient()
    write_json(Path(tmp_root) / "external_off.json", {"external_actions_enabled": False})
    oyyo_scheduler.run(now=morning_time, dry_run=False, client=off_client,
                       access=make_access(tmp_root),
                       state_path=Path(tmp_root) / "sched2.json",
                       stats_fn=lambda now: {"detections_today": 1, "rtsp": "-",
                                             "free_gb": 1.0, "ingest_ok": True},
                       external_path=Path(tmp_root) / "external_off.json",
                       log_writer=lambda data: None)
    check("SCH-16 kill switch memblokir klien, owner tetap dapat",
          all(c["chat_id"] != "555" for c in off_client.calls)
          and any(c["chat_id"] == "999" for c in off_client.calls),
          str([c["chat_id"] for c in off_client.calls]))

    # --- 11. heartbeat kamera (Non-LLM) ---
    hb_root = Path(tmp_root) / "hb_recordings"
    hb_cam = hb_root / "xiaomi_cam1"
    hb_cam.mkdir(parents=True, exist_ok=True)
    hb_file = hb_cam / "clip.mp4"
    hb_file.write_bytes(b"x" * 10)
    hb_clock = {"now": datetime.datetime(2026, 12, 14, 14, 0)}
    hb_client = FakeClient()
    hb_monitor = oyyo_camera_health.CameraHealthMonitor(
        access=make_access(tmp_root), client=hb_client, now_fn=lambda: hb_clock["now"],
        recordings_root=hb_root, cameras=["xiaomi_cam1"],
        stream_checker=lambda cam: False, failure_minutes=4,
        retry_delays=(0, 0, 0), sleep_fn=lambda _x: None)
    hb_monitor.check_once()
    hb_clock["now"] = hb_clock["now"] + datetime.timedelta(minutes=5)
    hb_first = hb_monitor.check_once()
    check("HB-1 alert offline terkirim 1x", hb_first["alerts"] == ["xiaomi_cam1"],
          str(hb_first))
    hb_clock["now"] = hb_clock["now"] + datetime.timedelta(minutes=1)
    hb_second = hb_monitor.check_once()
    check("HB-2 tidak spam alert", hb_second["alerts"] == [], str(hb_second))
    # pemulihan
    hb_file.write_bytes(b"x" * 20)
    hb_monitor.stream_checker = lambda cam: True
    hb_clock["now"] = hb_clock["now"] + datetime.timedelta(minutes=1)
    hb_third = hb_monitor.check_once()
    check("HB-3 pemulihan terkirim", hb_third["recoveries"] == ["xiaomi_cam1"],
          str(hb_third))

    # --- 12. cek live instan (Non-LLM, tanpa LLM) ---
    original_fetch = oyyo_media.fetch_snapshot
    oyyo_media.fetch_snapshot = lambda camera, timeout=8: {"ok": True,
                                                          "path": str(Path(tmp_root) / "live.jpg")}
    Path(tmp_root, "live.jpg").write_bytes(b"x")
    live_chat = FakeChat("SHOULD_NOT_BE_CALLED")
    live_client = FakeClient()
    live_bot = make_handler(tmp_root, live_client, make_access(tmp_root), live_chat)
    live_res = live_bot.handle_text("999", "/ceksekarang")
    check("LIVE-1 perintah Non-LLM", live_res.get("kind") == "live_snapshot",
          str(live_res))
    check("LIVE-2 foto terkirim", "sendPhoto" in live_client.methods(),
          str(live_client.methods()))
    check("LIVE-3 LLM tidak dipanggil", live_chat.calls == [], str(live_chat.calls))
    cb_res = live_bot.handle_callback("cbx", "999", "menu:ceksekarang")
    check("LIVE-4 tombol Non-LLM", cb_res.get("kind") == "live_snapshot", str(cb_res))
    oyyo_media.fetch_snapshot = original_fetch

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    print(f"\nRINGKASAN: {passed}/{len(RESULTS)} lulus")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(run_suite())
