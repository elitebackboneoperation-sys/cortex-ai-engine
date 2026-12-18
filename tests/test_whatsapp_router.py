"""Uji offline modul WhatsApp router 3 nomor.

Cakupan:
- pemisahan 3 nomor/channel
- pemblokiran suara ke klien
- antrean approval
- failover ke Ollama lokal

Semua artefak uji di folder TEMP; logs produksi tidak disentuh.
"""
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.whatsapp_router import WhatsAppRouter, load_config

RESULTS = []


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond), detail))
    print(("PASS " if cond else "FAIL ") + name + (f"  [{detail}]" if detail and not cond else ""))


class FakeTransport:
    def __init__(self, ok=True, raise_exc=None, result=None):
        self.ok = ok
        self.raise_exc = raise_exc
        self.result = result
        self.calls = 0
        self.sent = []

    def send(self, text, media=None):
        self.calls += 1
        self.sent.append((text, media))
        if self.raise_exc is not None:
            raise self.raise_exc
        if self.result is not None:
            return self.result
        return self.ok


def env_for_test():
    return {
        "WHATSAPP_MCP_ENABLED": "true",
        "WHATSAPP_MCP_SESSION": "sess-owner",
        "WHATSAPP_MCP_OWNER_NUMBER": "+628111",
        "WHATSAPP_MCP_BRIDGE_URL": "http://127.0.0.1:9",
        "WHATSAPP_OPS_ENABLED": "true",
        "WHATSAPP_OPS_SESSION": "sess-ops",
        "WHATSAPP_OPS_NUMBER": "+628222",
        "WHATSAPP_OPS_BRIDGE_URL": "http://127.0.0.1:9",
        "WHATSAPP_CLIENT_ENABLED": "true",
        "WHATSAPP_CLIENT_BASE_URL": "https://graph.facebook.com",
        "WHATSAPP_CLIENT_TOKEN": "tok",
        "WHATSAPP_CLIENT_PHONE_NUMBER_ID": "123",
        "WHATSAPP_CLIENT_NUMBER": "+628333",
        "WHATSAPP_CLIENT_VERIFY_TOKEN": "verify",
    }


def make_router(tmp, **kw):
    env = env_for_test()
    if "env" in kw:
        env = kw.pop("env")
    transports = kw.pop("transports", None)
    ollama = kw.pop("ollama_caller", None)
    cfg = kw.pop("config", None)
    if cfg is None:
        cfg = load_config(ROOT / "config" / "whatsapp_channels.json")
    return WhatsAppRouter(config=cfg, env=env, queue_path=Path(tmp) / "pending_approval.jsonl",
                         transports=transports or {}, ollama_caller=ollama)


def run_suite():
    import tempfile
    before_logs = {}
    prod_logs = ROOT / "logs"
    if prod_logs.exists():
        before_logs = {p.name: p.stat().st_size for p in prod_logs.iterdir() if p.is_file()}

    with tempfile.TemporaryDirectory(prefix="wa_router_test_") as tmp:
        tmp = Path(tmp)
        assert str(tmp).startswith(str(Path(tempfile.gettempdir())))
        work = tmp
        # --- config validation ---
        r = make_router(work)
        v = r.validate_config()
        check("CFG-1 config valid", v["ok"] is True and v["channels"] == 3, str(v))
        check("CFG-2 three channel ids", r.channel_ids() == ["owner_personal", "internal_ops", "client_ebo"],
              str(r.channel_ids()))
        cfg = load_config(ROOT / "config" / "whatsapp_channels.json")
        # no hardcoded tokens/numbers: env values are var names
        for cid, ch in cfg["channels"].items():
            for k, var in (ch.get("env") or {}).items():
                check(f"CFG-ENV-{cid}-{k}", isinstance(var, str) and var.isupper() and " " not in var, var)
        # --- separation ---
        owner = r.channel("owner_personal")
        ops = r.channel("internal_ops")
        client = r.channel("client_ebo")
        check("SEP-1 owner agent osso", owner["agent"] == "osso")
        check("SEP-2 owner media allowed + voice", owner["media_allowed"] is True and owner["text_and_voice"] is True)
        check("SEP-3 ops internal coordination", ops["internal"] is True and ops["coordination"] is True)
        check("SEP-4 ops no media/voice", ops["media_allowed"] is False and ops["text_and_voice"] is False)
        check("SEP-5 client agent bell", client["agent"] == "bell")
        check("SEP-6 client text-only", client["text_only"] is True and client["media_allowed"] is False)
        check("SEP-7 client requires approval", client["requires_approval"] is True)
        check("SEP-8 client transport cloud", client["transport"] == "whatsapp_cloud_api")
        check("SEP-9 failover model", client["failover_model"] == "qwen2.5:1.5b")
        # --- env resolution / origin mapping ---
        check("ENV-1 owner number resolves", r.resolve_channel_by_origin("+628111") == "owner_personal")
        check("ENV-2 ops number resolves", r.resolve_channel_by_origin("+628222") == "internal_ops")
        check("ENV-3 client number resolves", r.resolve_channel_by_origin("+628333") == "client_ebo")
        check("ENV-4 unknown origin", r.resolve_channel_by_origin("+62999") is None)
        # --- inbound routing ---
        ri_owner = r.route_inbound("+628111", text="halo", media={"type": "voice"})
        check("IN-1 owner inbound agent osso", ri_owner["agent"] == "osso" and ri_owner["channel"] == "owner_personal")
        check("IN-2 owner voice allowed (not blocked)", ri_owner["voice_blocked"] is False)
        ri_ops = r.route_inbound("+628222", text="koordinasi", media={"type": "image"})
        check("IN-3 ops inbound agent internal", ri_ops["agent"] == "internal")
        check("IN-4 ops media stripped", ri_ops["media_stripped"] is True and ri_ops["media"] is None)
        ri_client = r.route_inbound("+628333", text="info", media={"type": "voice"})
        check("IN-5 client inbound agent bell", ri_client["agent"] == "bell")
        check("IN-6 client voice blocked", ri_client["voice_blocked"] is True and ri_client["media"] is None)
        check("IN-7 client text_only flag", ri_client["text_only"] is True)
        ri_unk = r.route_inbound("+62000")
        check("IN-8 unknown origin rejected", ri_unk["ok"] is False and ri_unk["reason"] == "UNKNOWN_CHANNEL")
        # --- voice blocking to client (outbound) ---
        r2 = make_router(work, transports={"client_ebo": FakeTransport()})
        res = r2.send("client_ebo", text="balasan", media={"type": "voice"})
        check("VB-1 client voice blocked", res["voice_blocked"] is True and res["media_blocked"] is True)
        check("VB-2 client voice queued (approval)", res["queued"] is True and res["status"] == "pending_approval")
        # client text-only: image stripped
        res = r2.send("client_ebo", text="foto", media={"type": "image"})
        check("TO-1 client image blocked", res["media_blocked"] is True)
        check("TO-2 client image queued", res["queued"] is True)
        # --- approval queue ---
        qpath = work / "pending_approval.jsonl"
        r3 = make_router(work, transports={"owner_personal": FakeTransport(ok=True)})
        res = r3.send("client_ebo", text="halo klien")
        check("AP-1 client send queued", res["queued"] is True and res["status"] == "pending_approval")
        check("AP-2 approval id present", isinstance(res.get("id"), str) and len(res["id"]) == 12)
        pending = r3.list_pending()
        check("AP-3 queue has entry", len(pending) >= 1)
        check("AP-4 queue entry channel client_ebo", pending[0]["channel"] == "client_ebo" and pending[0]["agent"] == "bell")
        check("AP-5 queue entry status pending", pending[0]["status"] == "pending_approval")
        # system action request on owner channel -> queued
        r4 = make_router(work, transports={"owner_personal": FakeTransport(ok=True)})
        res = r4.send("owner_personal", text="kirim laporan", action_request=True)
        check("AP-6 action request queued", res["queued"] is True and res["status"] == "pending_approval")
        # external api call -> queued
        res = r4.send("owner_personal", text="call api", external_api=True)
        check("AP-7 external api queued", res["queued"] is True)
        # plain owner send with transport -> delivered
        r5 = make_router(work, transports={"owner_personal": FakeTransport(ok=True)})
        res = r5.send("owner_personal", text="status rumah")
        check("DL-1 owner plain delivered", res["delivered"] is True and res["queued"] is False)
        tr = r5.transports["owner_personal"]
        check("DL-2 transport called once", tr.calls == 1)
        # internal ops send with transport -> delivered
        r6 = make_router(work, transports={"internal_ops": FakeTransport(ok=True)})
        res = r6.send("internal_ops", text="koordinasi")
        check("DL-3 ops delivered", res["delivered"] is True)
        # disabled channel
        env_disabled = env_for_test()
        env_disabled["WHATSAPP_CLIENT_ENABLED"] = "false"
        r7 = make_router(work, env=env_disabled)
        res = r7.send("client_ebo", text="halo")
        check("DIS-1 disabled client blocked", res["ok"] is False and res["reason"] == "CHANNEL_DISABLED")
        # --- failover ---
        failing = FakeTransport(raise_exc=TimeoutError("cloud timeout"))
        called = {"n": 0}

        def ollama_caller(prompt, model, url):
            called["n"] += 1
            assert model == "qwen2.5:1.5b"
            return "jawaban lokal"
        r8 = make_router(work, transports={"client_ebo": failing}, ollama_caller=ollama_caller)
        res = r8.send_with_failover("client_ebo", "pertanyaan")
        check("FO-1 failover triggered", res["failover"] is True)
        check("FO-2 failover reply from ollama", res["failover_reply"] == "jawaban lokal")
        check("FO-3 ollama caller invoked", called["n"] == 1)
        check("FO-4 transport attempted", failing.calls == 1)
        # rate limit dict -> failover
        rl = FakeTransport(result={"ok": False, "reason": "RATE_LIMIT"})
        r9 = make_router(work, transports={"client_ebo": rl}, ollama_caller=lambda p, m, u: "fallback")
        res = r9.send_with_failover("client_ebo", "tanya")
        check("FO-5 rate limit failover", res["failover"] is True)
        # success -> no failover
        okt = FakeTransport(ok=True)
        r10 = make_router(work, transports={"client_ebo": okt}, ollama_caller=lambda p, m, u: "x")
        res = r10.send_with_failover("client_ebo", "tanya")
        check("FO-6 success no failover", res["failover"] is False and res["delivered"] is True)
        # --- security hardening & edge cases ---
        r11 = make_router(work, env={"WHATSAPP_MCP_OWNER_NUMBER": ""})
        check("SEC-1 empty origin/env never matches", r11.resolve_channel_by_origin("") is None)
        res = r3.send("client_ebo", text="tes", media="reply.ogg")
        check("SEC-2a client string audio blocked", res["media_blocked"] is True and res["voice_blocked"] is True)
        res = r3.send("client_ebo", text="tes", media={"type": "VOICE", "mime_type": "audio/ogg"})
        check("SEC-2b client uppercase VOICE blocked", res["media_blocked"] is True and res["voice_blocked"] is True)
        res = r3.send("client_ebo", text="tes", meta={"audio_url": "https://example.com/a.mp3"})
        check("SEC-2c client audio_url meta blocked", res["voice_blocked"] is True and res["queued"] is True)
        res = r6.send("internal_ops", text="bocoran", meta={"target_channel": "client_ebo"})
        check("SEC-3a ops cannot leak to client_ebo", res["ok"] is False and res["reason"] == "ISOLATION_VIOLATION")
        res = r6.send("internal_ops", text="koordinasi", meta={"target_agent": "gina"})
        check("SEC-3b ops allows internal agent gina", res["ok"] is True and res["delivered"] is True)
        res = r6.send("internal_ops", text="koordinasi", meta={"target_agent": "stranger"})
        check("SEC-3c ops blocks unknown agent", res["ok"] is False and res["reason"] == "AGENT_NOT_ALLOWED")
        res = r5.send("owner_personal", text="halo", meta={"to": "+628999999999"})
        check("SEC-4 owner channel rejects non-owner recipient", res["ok"] is False and res["reason"] == "OWNER_ONLY_VIOLATION")

    # isolation: production logs unchanged
    after_logs = {}
    if prod_logs.exists():
        after_logs = {p.name: p.stat().st_size for p in prod_logs.iterdir() if p.is_file()}
    check("ISO-1 production logs unchanged", before_logs == after_logs,
          f"before={before_logs} after={after_logs}")

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    print(f"\nRINGKASAN: {passed}/{len(RESULTS)} lulus")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(run_suite())
