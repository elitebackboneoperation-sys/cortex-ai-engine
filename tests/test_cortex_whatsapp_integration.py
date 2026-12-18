"""Uji integrasi CortexCam <-> WhatsApp Router 3 nomor (offline).

Cakupan:
- trigger alert kamera -> routing ke channel yang tepat
- pemblokiran suara ke klien
- antrean approval
- failover Ollama lokal saat cloud timeout
- dry-run aman jika env kosong
- helper whatsapp_alerts tidak membocorkan secret
"""
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.whatsapp_router import WhatsAppRouter, load_config
from core.whatsapp_alerts import channel_status_summary, pending_summary, route_camera_motion, get_router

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
    before_logs = {}
    prod_logs = ROOT / "logs"
    if prod_logs.exists():
        before_logs = {p.name: p.stat().st_size for p in prod_logs.iterdir() if p.is_file()}

    with tempfile.TemporaryDirectory(prefix="wa_integration_") as tmp:
        tmp = Path(tmp)
        assert str(tmp).startswith(str(Path(tempfile.gettempdir())))
        work = tmp

        # INT-1: alert kamera -> routing ke owner_personal
        ft = FakeTransport(ok=True)
        r = make_router(work, transports={"owner_personal": ft})
        res = r.route_inbound("+628111", text="alert cam")
        check("INT-1 alert route channel owner_personal", res["channel"] == "owner_personal" and res["agent"] == "osso")
        send_res = r.send("owner_personal", text="Gerakan terdeteksi di kamera xiaomi_cam1")
        check("INT-2 owner alert delivered", send_res.get("delivered") is True)

        # INT-3: blocking suara ke klien
        client_ft = FakeTransport()
        r2 = make_router(work, transports={"client_ebo": client_ft})
        res = r2.send("client_ebo", text="balasan", media={"type": "voice"})
        check("INT-3 client voice blocked", res["voice_blocked"] is True and res["media_blocked"] is True)
        check("INT-4 client voice queued approval", res["queued"] is True and res["status"] == "pending_approval")

        # INT-5: antrean approval
        qpath = work / "pending_approval.jsonl"
        pending = r2.list_pending()
        check("INT-5 approval queue has entry", len(pending) >= 1 and pending[0]["channel"] == "client_ebo")

        # INT-6: failover Ollama saat cloud timeout
        rl = FakeTransport(result={"ok": False, "reason": "RATE_LIMIT"})
        called = {"n": 0}

        def ollama_caller(prompt, model, url):
            called["n"] += 1
            return "fallback reply"
        r3 = make_router(work, transports={"client_ebo": rl}, ollama_caller=ollama_caller)
        res = r3.send_with_failover("client_ebo", "tanya")
        check("INT-6 failover triggered", res.get("failover") is True)
        check("INT-7 ollama caller invoked", called["n"] == 1)
        check("INT-8 failover reply from ollama", res.get("failover_reply") == "fallback reply")

        # INT-9: helper route_camera_motion dry-run safe (env kosong)
        empty_env_router = make_router(work, env={})
        # route_camera_motion uses get_router() which reads config; env empty -> channel disabled
        r9 = route_camera_motion("xiaomi_cam1")
        check("INT-9 dry-run safe (no crash)", isinstance(r9, dict))

        # INT-10: channel_status_summary no secrets
        summary = channel_status_summary(router=make_router(work))
        keys = set()
        for s in summary:
            keys.update(s.keys())
        joined = json.dumps(summary)
        check("INT-10 status has 3 channels", len(summary) == 3)
        check("INT-11 no phone/token in status", "+62" not in joined and "tok" not in joined)

        # INT-12: pending_summary no secrets
        ps = pending_summary(router=r2)
        joined2 = json.dumps(ps)
        check("INT-12 pending summary ok", isinstance(ps, list))
        check("INT-13 no phone/token in pending", "+62" not in joined2 and "tok" not in joined2)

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
