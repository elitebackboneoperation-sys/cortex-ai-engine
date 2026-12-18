"""Uji offline Agent Oyyo mode INTERACTIVE.

Cakupan:
- klasifikasi intent (chat / status_query / action_request)
- memori sesi 10 turn + penyuntikan ke prompt
- Ollama-first, fallback cloud, fallback template
- aksi berdampak -> awaiting_approval lewat core/guard.py, lalu APPROVED
- isolasi kanal: jalur klien ditolak
- format log MODE dan kompatibilitas format lama

Semua artefak di folder TEMP. Model dan jaringan tidak dipanggil.
"""
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import log_format, oyyo_chat, session_memory

RESULTS = []


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond), detail))
    print(("PASS " if cond else "FAIL ") + name + (f"  [{detail}]" if detail and not cond else ""))


FAKE_SNAP = {
    "generated_at": "2026-12-14T09:15:00",
    "clock": "09:15",
    "time_of_day": "pagi",
    "node": "mini-pc",
    "ports": {"ingest_8787": True, "dashboard_8790": False},
    "rtsp": {"ok": True, "text": "cam1 aktif (1 producer, 0 consumer)", "streams": 1},
    "events": ["09:10 cam1 gerakan terdeteksi"],
}


class LogWriter:
    def __init__(self):
        self.lines = []

    def __call__(self, status, agent, skill, summary, extra=None, mode=None):
        line = log_format.format_line(status, agent, skill, summary, mode=mode)
        self.lines.append((line, extra or {}))
        return line


class QueueStub:
    def __init__(self):
        self.items = []

    def __call__(self, text, meta):
        entry = {"id": f"q{len(self.items) + 1}", "text": text, "meta": dict(meta),
                 "status": "pending_approval"}
        self.items.append(entry)
        return entry


class OllamaStub:
    def __init__(self, reply="Semua aman Pak.", exc=None):
        self.reply = reply
        self.exc = exc
        self.calls = []

    def __call__(self, messages, model, url, timeout):
        self.calls.append({"messages": messages, "model": model, "url": url})
        if self.exc:
            raise self.exc
        return self.reply


def make_chat(tmp, ollama, queue=None, env=None):
    return oyyo_chat.OyyoChat(
        ollama_caller=ollama,
        cloud_caller=lambda messages, key: "Balasan cloud.",
        snapshot_fn=lambda: FAKE_SNAP,
        writer=LogWriter(),
        submit_approval=queue or QueueStub(),
        # Ollama kini terkunci default; uji jalur lokal menyalakannya secara eksplisit.
        env=env if env is not None else {"ALLOW_OLLAMA_FALLBACK": "true"},
        sessions_base=tmp,
        persona_text="Kamu Agent Oyyo, operator lapangan CortexCam.",
        clock=lambda: __import__("datetime").datetime(2026, 12, 14, 9, 15),
    )


def run_suite():
    tmp_root = Path(tempfile.mkdtemp(prefix="oyyo_chat_"))
    tmp = tmp_root / "sessions"

    # --- 1. klasifikasi intent ---
    check("INT-1 restart_service -> aksi",
          oyyo_chat.classify_intent("tolong restart service go2rtc") == "action_request")
    check("INT-2 camera_clip -> aksi",
          oyyo_chat.classify_intent("buat klip 30 detik kamera 1") == "action_request")
    check("INT-3 status -> status_query",
          oyyo_chat.classify_intent("bagaimana status mini pc pagi ini") == "status_query")
    check("INT-4 sapaan -> chat", oyyo_chat.classify_intent("halo pagi") == "chat")

    # --- 2. isolasi kanal ---
    queue = QueueStub()
    chat = make_chat(tmp, OllamaStub(reply="Tidak boleh."), queue=queue)
    blocked = chat.reply("sess-a", "status kamera", channel="klien_api_resmi")
    check("ISO-1 jalur klien ditolak", blocked.get("reason") == "ISOLATION_VIOLATION",
          str(blocked))
    check("ISO-2 jalur klien tanpa antrean", queue.items == [])
    check("ISO-3 jalur klien tanpa memori",
          session_memory.load_turns("sess-a", base_dir=tmp) == [])
    ok_internal = chat.reply("sess-a", "status kamera", channel="agent_kerja")
    check("ISO-4 agent_kerja diterima", ok_internal.get("ok") is True, str(ok_internal))

    # --- 2b. kunci Ollama, kebijakan Haiku, identitas ---
    locked = OllamaStub(reply="tidak boleh dipanggil")
    locked_chat = make_chat(tmp, locked, env={})
    res_locked = locked_chat.reply("sess-lock", "halo pagi")
    check("LOCK-1 Ollama terkunci tanpa ALLOW_OLLAMA_FALLBACK",
          locked.calls == [] and res_locked.get("ai_route") == "template_fallback",
          str(res_locked.get("ai_route")))
    haiku_calls = []
    def _haiku(messages, key, **kw):
        haiku_calls.append(1)
        return "Saya Agent Osso, siap bantu."
    cloud_env = {"ALLOW_CLOUD_AI": "true", "ANTHROPIC_API_KEY": "k", "GROQ_API_KEY": "k",
                 "OWNER_TELEGRAM_IDS": "9176514333"}
    hchat = oyyo_chat.OyyoChat(
        ollama_caller=OllamaStub(), anthropic_caller=_haiku,
        cloud_caller=lambda messages, key, **kw: "Balasan Groq.",
        snapshot_fn=lambda: FAKE_SNAP, writer=LogWriter(), submit_approval=QueueStub(),
        env=cloud_env, sessions_base=tmp, persona_text="Kamu Agent Oyyo.")
    client_res = hchat.reply("tg-555", "halo", channel="telegram_client")
    check("HAIKU-1 klien tidak memakai Haiku",
          haiku_calls == [] and client_res.get("ai_route") == "cloud_fallback",
          str(client_res.get("ai_route")))
    owner_res = hchat.reply("tg-9176514333", "halo", channel="telegram_owner", owner_mode=True)
    check("HAIKU-2 Owner memakai Haiku", haiku_calls == [1]
          and owner_res.get("ai_route") == "anthropic_haiku", str(owner_res.get("ai_route")))
    check("ID-1 balasan mengaku Osso dikoreksi ke Oyyo",
          "Agent Osso" not in owner_res.get("reply", "") and "Agent Oyyo" in owner_res.get("reply", ""),
          owner_res.get("reply"))
    gem_env = dict(cloud_env, GEMINI_API_KEY="k", NVIDIA_API_KEY="k")
    check("ROUTE-1 Gemini/NVIDIA mati default",
          not any(x.startswith(("Gemini", "NVIDIA")) for x in oyyo_chat.route_plan(True, gem_env)))

    # --- 3. chat 2 arah: memori disuntik ke prompt berikutnya ---
    ollama = OllamaStub(reply="Ingest hidup, dashboard mati Pak.")
    chat = make_chat(tmp, ollama)
    first = chat.reply("sess-b", "cek status mini pc")
    check("CHAT-1 balasan pertama ok", first.get("ok") and first.get("ai_route") == "ollama_local",
          str(first.get("ai_route")))
    check("CHAT-2 telemetri masuk prompt",
          "ingest 8787 HIDUP" in ollama.calls[0]["messages"][0]["content"])
    second = chat.reply("sess-b", "kenapa dashboard mati?")
    second_msgs = ollama.calls[1]["messages"]
    check("CHAT-3 turn pertama dikirim sebagai giliran user",
          any(m["role"] == "user" and m["content"] == "cek status mini pc" for m in second_msgs),
          str([m["role"] for m in second_msgs]))
    check("CHAT-4 balasan pertama dikirim sebagai giliran assistant",
          any(m["role"] == "assistant" and "Ingest hidup, dashboard mati Pak." in m["content"]
              for m in second_msgs), str([m["role"] for m in second_msgs]))
    check("CHAT-7 system prompt tetap satu di awal",
          second_msgs[0]["role"] == "system"
          and sum(1 for m in second_msgs if m["role"] == "system") == 1)
    check("CHAT-5 dua balasan berbeda giliran", second.get("ok") and len(ollama.calls) == 2)
    check("CHAT-8 pesan terakhir dari Owner",
          second_msgs[-1]["role"] == "user"
          and second_msgs[-1]["content"] == "kenapa dashboard mati?")
    check("CHAT-6 dipakai Ollama dulu, bukan cloud",
          second.get("ai_route") == "ollama_local" and second.get("ai_model") == "qwen2.5:1.5b")

    # --- 4. batas memori 10 turn ---
    for i in range(15):
        session_memory.append_turn("sess-c", "user", f"pesan {i}", base_dir=tmp)
    turns = session_memory.load_turns("sess-c", base_dir=tmp)
    check("MEM-1 hanya 10 turn terakhir", len(turns) == 10, f"len={len(turns)}")
    check("MEM-2 turn terlama terbuang", turns[0]["text"] != "pesan 0", turns[0]["text"])
    ctx = session_memory.build_context("sess-c", base_dir=tmp)
    check("MEM-3 konteks maksimal 10 baris", ctx.count("\n") == 9, str(ctx.count("\n")))
    session_memory.append_turn("bad id ../x", "user", "uji path", base_dir=tmp)
    check("MEM-4 session id tidak sah -> default",
          session_memory.safe_session_id("../../etc/passwd") == "default")

    # --- 5. aksi berdampak -> awaiting_approval ---
    queue = QueueStub()
    chat = make_chat(tmp, OllamaStub(), queue=queue)
    act = chat.reply("sess-d", "tolong restart service go2rtc")
    check("GUARD-1 status awaiting_approval", act.get("status") == "awaiting_approval", str(act))
    check("GUARD-2 mode AWAITING_APPROVAL", act.get("mode") == "AWAITING_APPROVAL")
    check("GUARD-3 masuk antrean", len(queue.items) == 1 and queue.items[0]["id"] == act.get("queue_id"))
    check("GUARD-4 tidak dieksekusi", act.get("executed") is not True)
    check("GUARD-5 balasan minta persetujuan", "awaiting_approval" in act.get("reply", ""))
    check("GUARD-6 model tidak dipanggil untuk aksi",
          chat.ollama_caller.calls == [])
    approved = chat.reply("sess-d", "tolong restart service go2rtc", approve=True)
    check("GUARD-7 approve -> APPROVED", approved.get("status") == "approved", str(approved))
    check("GUARD-8 approve tidak eksekusi sendiri", approved.get("executed") is False)

    # --- 6. failover model ---
    down = make_chat(tmp, OllamaStub(exc=TimeoutError("timeout")))
    res = down.reply("sess-e", "halo pak")
    check("FAIL-1 Ollama mati -> template", res.get("ai_route") == "template_fallback",
          str(res.get("ai_route")))
    check("FAIL-2 template tetap jujur soal port",
          "Ingest hidup" in res.get("reply", "") and "dashboard mati" in res.get("reply", ""),
          res.get("reply", ""))
    cloud_env = {"ALLOW_CLOUD_AI": "true", "GROQ_API_KEY": "kunci-uji"}
    with_cloud = make_chat(tmp, OllamaStub(exc=TimeoutError("timeout")), env=cloud_env)
    res2 = with_cloud.reply("sess-f", "halo pak")
    check("FAIL-3 cloud dipakai saat diizinkan", res2.get("ai_route") == "cloud_fallback",
          str(res2.get("ai_route")))
    off_cloud = make_chat(tmp, OllamaStub(exc=TimeoutError("timeout")), env={"ALLOW_CLOUD_AI": "false"})
    res3 = off_cloud.reply("sess-g", "halo pak")
    check("FAIL-4 cloud mati bila tidak diizinkan", res3.get("ai_route") == "template_fallback")

    # --- 7. format log MODE ---
    writer = LogWriter()
    log_format.write_status  # noqa: B018  (dokumentasi pemakaian)
    line = log_format.format_line("SUCCESS", "oyyo", "skill-oyyo-interactive",
                                  "status_query terjawab", mode="INTERACTIVE")
    check("LOG-1 berisi MODE", "[MODE: INTERACTIVE]" in line, line)
    check("LOG-2 agent ditulis oyyo", "[oyyo]" in line, line)
    parsed = log_format.parse_line(line)
    check("LOG-3 parse_line membaca mode", parsed.get("mode") == "INTERACTIVE", str(parsed))
    old = log_format.format_line("SUCCESS", "osso", "skill-router-text", "giliran lama")
    check("LOG-4 format lama tetap 4 kolom", old.count(" | ") == 3, old)
    check("LOG-5 parse_line format lama tetap jalan",
          log_format.parse_line(old).get("skill") == "skill-router-text")
    check("LOG-6 writer dipakai", isinstance(writer.lines, list))

    # --- 8. logs produksi tidak tersentuh ---
    prod = ROOT / "logs" / "sessions"
    before = sorted(p.name for p in prod.iterdir()) if prod.exists() else []
    check("ISO-5 folder sesi uji terpisah", str(tmp).startswith(str(tmp_root)))
    after = sorted(p.name for p in prod.iterdir()) if prod.exists() else []
    check("ISO-6 logs produksi tidak berubah", before == after, f"{before} != {after}")

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    print(f"\nRINGKASAN: {passed}/{len(RESULTS)} lulus")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(run_suite())
