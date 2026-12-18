"""Oyyo - agent AI untuk Cortex Cam AI.

Satu otak, tiga pintu: chat di dashboard, bot Telegram, dan WhatsApp (Meta Cloud API).
- Perintah yang MENGUBAH sesuatu (snooze, aktifkan notifikasi, potong klip) dicocokkan oleh
  kode di bawah, bukan diputuskan oleh model AI.
- Pertanyaan bebas diteruskan ke model AI (API yang kompatibel dengan OpenAI) bila
  OYYO_AI_API_KEY diisi. Model hanya menerima ringkasan status dan tidak bisa mengubah apa pun.
- Telegram dan WhatsApp hanya melayani ID / nomor Owner yang terdaftar.
"""
import hashlib
import hmac
import json
import os
import re
import threading
import time
import urllib.request
from collections import deque

core = None  # modul app, diisi oleh init()


def init(app_module):
    global core
    core = app_module


def env(name, default=""):
    return os.environ.get(name, default).strip()


def id_set(name):
    return {x.strip().lstrip("+") for x in env(name).split(",") if x.strip()}


def telegram_ready():
    return bool(env("OYYO_AGENT_TELEGRAM_TOKEN") and id_set("OYYO_AGENT_TELEGRAM_OWNERS"))


def whatsapp_ready():
    return all(env(k) for k in ("OYYO_WA_TOKEN", "OYYO_WA_PHONE_ID", "OYYO_WA_APP_SECRET",
                                "OYYO_WA_VERIFY_TOKEN")) and bool(id_set("OYYO_WA_OWNERS"))


def status():
    """Aman untuk frontend: hanya boolean, tanpa token atau nomor."""
    return {"ai": bool(env("OYYO_AI_API_KEY")), "telegram": telegram_ready(), "whatsapp": whatsapp_ready()}


# ------------------------------------------------------------------ otak
def t(lang, id_text, en_text):
    return en_text if lang == "en" else id_text


def help_text(lang):
    return t(lang,
             "Halo, saya Oyyo. Yang bisa saya bantu:\n"
             "- status : ringkasan kondisi CCTV\n"
             "- kamera : kamera mana yang online\n"
             "- disk : sisa penyimpanan\n"
             "- snooze 30m / snooze 2h : matikan notifikasi sementara\n"
             "- aktifkan : nyalakan notifikasi lagi\n"
             "- klip cam1 16-12-2026 01:12:10 01:12:25 : potong rekaman",
             "Hi, I'm Oyyo. Here's what I can do:\n"
             "- status : CCTV summary\n"
             "- cameras : which cameras are online\n"
             "- disk : storage left\n"
             "- snooze 30m / snooze 2h : mute alerts for a while\n"
             "- unmute : turn alerts back on\n"
             "- clip cam1 16-12-2026 01:12:10 01:12:25 : cut a recording")


def cameras_text(lang):
    cams = core.camera_status()
    lines = [f"{'🟢' if c['online'] else '🔴'} {c['name']} ({c['location'] or c['id']}) - "
             f"{'online' if c['online'] else 'offline'}" for c in cams]
    return "\n".join(lines) or t(lang, "Belum ada kamera.", "No cameras yet.")


def disk_text(lang):
    d = core.disk_info()
    out = t(lang, f"💾 Sisa {d['free_gb']} GB dari {d['quota_gb']} GB ({d['free_pct']}%).",
            f"💾 {d['free_gb']} GB free of {d['quota_gb']} GB ({d['free_pct']}%).")
    if d["days_left"] is not None:
        out += t(lang, f" Perkiraan cukup {d['days_left']} hari lagi.", f" About {d['days_left']} days remaining.")
    return out


def mute_text(lang, m):
    return (t(lang, f"🔕 Notifikasi mati sampai {m['until']} WITA.", f"🔕 Alerts muted until {m['until']} WITA.")
            if m["muted"] else t(lang, "🔔 Notifikasi aktif.", "🔔 Alerts are on."))


CLIP = re.compile(r"^/?(?:klip|clip)\s+([\w-]+)\s+(\d{2}-\d{2}-\d{4})\s+(\d{2}:\d{2}:\d{2})\s+(\d{2}:\d{2}:\d{2})$")
COMMANDS = {
    "help": {"help", "bantuan", "start", "menu", "halo", "hai", "hi", "hello"},
    "status": {"status", "cek status", "check status"},
    "cameras": {"kamera", "cek kamera", "cameras", "camera"},
    "disk": {"disk", "storage", "penyimpanan"},
    "mute30": {"snooze 30m", "snooze 30", "mute 30m"},
    "mute120": {"snooze 2h", "snooze 2j", "snooze 2 jam", "mute 2h"},
    "unmute": {"aktifkan", "aktifkan lagi", "unmute"},
}


def reply(text, lang, channel, send_clip=None):
    norm = " ".join(text.lower().split()).lstrip("/").rstrip(".!?")
    cmd = next((k for k, words in COMMANDS.items() if norm in words), None)
    try:
        m = CLIP.match(" ".join(text.lower().split()))
        if m:
            cam, date, start, end = m.groups()
            cam = next((c["id"] for c in core.cameras() if c["id"].lower() == cam), cam)
            r = core.run_clip({"camera": cam, "date": date, "start": start, "end": end}, send=send_clip)
            icon = "✅" if r["status"] == "Ready" else "⚠️"
            return f"{icon} {r['camera']} | {r['when']} WITA | {r['duration']}s\n{core.pick(r['message'], lang)}"
        if cmd == "help":
            return help_text(lang)
        if cmd == "status":
            return "\n".join([cameras_text(lang), disk_text(lang), mute_text(lang, core.mute_state())])
        if cmd == "cameras":
            return cameras_text(lang)
        if cmd == "disk":
            return disk_text(lang)
        if cmd in ("mute30", "mute120", "unmute"):
            return mute_text(lang, core.set_mute({"mute30": 30, "mute120": 120, "unmute": 0}[cmd]))
    except ValueError as e:
        return core.pick(e.args[0], lang)
    except core.DataError as e:
        return core.pick(e.msg, lang)
    if env("OYYO_AI_API_KEY"):
        answer = ask_model(text, lang)
        if answer:
            return answer
        return t(lang, "Maaf, layanan AI sedang tidak bisa dihubungi. Perintah dasar tetap jalan, ketik: bantuan",
                 "Sorry, the AI service can't be reached right now. Basic commands still work, type: help")
    return t(lang, "Saya belum paham pesan itu. Ketik *bantuan* untuk melihat yang bisa saya lakukan.",
             "I didn't understand that. Type *help* to see what I can do.")


def ask_model(text, lang):
    try:
        facts = {"cameras": core.camera_status(), "disk": core.disk_info(), "alerts": core.mute_state(),
                 "now_wita": core.now().strftime("%d-%m-%Y %H:%M"), "demo_data": core.DEMO}
    except core.DataError:
        facts = {}
    system = ("You are Oyyo, the friendly assistant of the Cortex Cam AI CCTV dashboard. Answer briefly, in "
              + ("English" if lang == "en" else "Bahasa Indonesia") + ". Use only the status data below for facts; "
              "if it isn't there, say you don't know. You cannot see video and cannot perform actions. For actions, "
              "tell the user the exact command:\n" + help_text(lang) + "\nStatus data: " + json.dumps(facts))
    payload = {"model": env("OYYO_AI_MODEL", "gpt-4o-mini"),
               "messages": [{"role": "system", "content": system}, {"role": "user", "content": text}]}
    url = env("OYYO_AI_BASE_URL", "https://api.openai.com/v1").rstrip("/") + "/chat/completions"
    try:
        out = post_json(url, payload, {"Authorization": "Bearer " + env("OYYO_AI_API_KEY")}, timeout=40)
        return (out["choices"][0]["message"]["content"] or "").strip()
    except Exception:
        return None


def post_json(url, payload, headers=None, timeout=20):
    req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.load(resp)


chat_lang = {}


def handle_chat(sender, text, channel, send_clip=None):
    norm = text.strip().lower().lstrip("/")
    if norm in ("en", "english"):
        chat_lang[sender] = "en"
        return help_text("en")
    if norm in ("id", "indonesia", "bahasa"):
        chat_lang[sender] = "id"
        return help_text("id")
    return reply(text, chat_lang.get(sender, "id"), channel, send_clip)


# ------------------------------------------------------------------ Telegram (long polling)
def tg_call(method, payload, timeout=20):
    base = env("OYYO_TELEGRAM_API", "https://api.telegram.org")
    return post_json(f"{base}/bot{env('OYYO_AGENT_TELEGRAM_TOKEN')}/{method}", payload, timeout=timeout)


def telegram_handle(update):
    msg = update.get("message") or {}
    text, chat = msg.get("text"), msg.get("chat") or {}
    sender = str((msg.get("from") or {}).get("id", ""))
    if not text or chat.get("type") != "private" or sender not in id_set("OYYO_AGENT_TELEGRAM_OWNERS"):
        return
    token = env("OYYO_AGENT_TELEGRAM_TOKEN")
    answer = handle_chat("tg:" + sender, text, "telegram",
                         lambda path, caption: core.send_telegram(path, caption, token, chat["id"]))
    tg_call("sendMessage", {"chat_id": chat["id"], "text": answer[:4000]})


def telegram_loop():
    offset = 0
    while True:
        try:
            out = tg_call("getUpdates", {"offset": offset, "timeout": 25}, timeout=40)
            for update in out.get("result", []):
                offset = update["update_id"] + 1
                if time.time() - (update.get("message") or {}).get("date", time.time()) > 120:
                    continue  # jangan jalankan perintah lama yang menumpuk saat server mati
                try:
                    telegram_handle(update)
                except Exception as e:
                    print("Oyyo/Telegram: gagal memproses pesan:", type(e).__name__)
        except Exception as e:  # jangan cetak URL: memuat token
            print("Oyyo/Telegram: koneksi gagal, coba lagi:", type(e).__name__)
            time.sleep(5)


# ------------------------------------------------------------------ WhatsApp (Meta Cloud API)
_seen = deque(maxlen=500)


def wa_send(to, text):
    base = env("OYYO_WA_API", "https://graph.facebook.com/v23.0")
    post_json(f"{base}/{env('OYYO_WA_PHONE_ID')}/messages",
              {"messaging_product": "whatsapp", "to": to, "type": "text", "text": {"body": text[:4000]}},
              {"Authorization": "Bearer " + env("OYYO_WA_TOKEN")})


def wa_process(payload):
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            for msg in (change.get("value") or {}).get("messages", []):
                sender, mid = str(msg.get("from", "")), msg.get("id")
                if msg.get("type") != "text" or mid in _seen or sender not in id_set("OYYO_WA_OWNERS"):
                    continue
                _seen.append(mid)
                try:
                    wa_send(sender, handle_chat("wa:" + sender, msg["text"]["body"], "whatsapp"))
                except Exception as e:
                    print("Oyyo/WhatsApp: gagal memproses pesan:", type(e).__name__)


def make_webhook_app():
    """Aplikasi terpisah (port sendiri), supaya yang dibuka ke internet hanya webhook, bukan dashboard."""
    from flask import Flask, abort, request
    hook = Flask("oyyo_webhook", static_folder=None)
    hook.config["MAX_CONTENT_LENGTH"] = 256 * 1024

    @hook.get("/webhook/whatsapp")
    def verify():
        given = request.args.get("hub.verify_token", "").encode()
        if hmac.compare_digest(given, env("OYYO_WA_VERIFY_TOKEN").encode()):
            return request.args.get("hub.challenge", ""), 200, {"Content-Type": "text/plain"}
        abort(403)

    @hook.post("/webhook/whatsapp")
    def receive():
        raw = request.get_data()
        want = "sha256=" + hmac.new(env("OYYO_WA_APP_SECRET").encode(), raw, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(want.encode(), request.headers.get("X-Hub-Signature-256", "").encode()):
            abort(403)
        try:
            payload = json.loads(raw)
        except ValueError:
            abort(400)
        threading.Thread(target=wa_process, args=(payload,), daemon=True).start()
        return "ok"

    return hook


def start():
    if telegram_ready():
        threading.Thread(target=telegram_loop, daemon=True).start()
        print("Oyyo: Telegram aktif")
    if whatsapp_ready():
        port = int(env("OYYO_WA_PORT", "8089"))
        hook = make_webhook_app()

        def run():
            try:
                from waitress import serve
                serve(hook, host="127.0.0.1", port=port, threads=4)
            except ImportError:
                hook.run(host="127.0.0.1", port=port)

        threading.Thread(target=run, daemon=True).start()
        print(f"Oyyo: webhook WhatsApp aktif di http://127.0.0.1:{port}/webhook/whatsapp")
