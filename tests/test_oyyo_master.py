# -*- coding: utf-8 -*-
"""Tests for master task: owner full access, Buffy bridge, 8x client quota, sim mode."""
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import core.logging_utils as lu  # noqa: E402


def make_env(tmp):
    lu.LOGS_DIR = tmp / "logs"
    lu.LOGS_DIR.mkdir(parents=True, exist_ok=True)
    from tests.test_oyyo_telegram import make_access, make_handler, FakeClient
    from core import oyyo_quota
    access = make_access(tmp)
    client = FakeClient()
    bot = make_handler(tmp, client, access)
    bot.quota = oyyo_quota.OffTopicQuota(path=tmp / "logs" / "offtopic_quota.json")
    bot.offtopic_quota = bot.quota
    bot.off_topic_quota = bot.quota
    return tmp, bot, client


def run():
    ok = 0
    total = 0

    def check(name, cond):
        nonlocal ok, total
        total += 1
        if cond:
            ok += 1
        else:
            print("FAIL:", name)

    try:
        Path("logs/offtopic_quota.json").unlink()
    except OSError:
        pass
    tmp = Path(tempfile.mkdtemp())
    tmp, bot, client = make_env(tmp)
    r = bot.handle_text("999", "cuaca hari ini bagaimana?")
    check("owner_free_chat", r.get("kind") == "chat")

    r = bot.handle_text("999", "sampaikan ke Buffy: perbaiki bug login")
    check("bridge_request", r.get("kind") == "bridge_request" and r.get("status") == "RECORDED")
    task = Path("buffy-bridge/inbox/telegram_bridge_task.md")
    check("bridge_task_file", task.exists())

    r = bot.handle_text("999", "cek laporan Buffy")
    check("bridge_result", r.get("kind") == "bridge_result")

    tmp2 = Path(tempfile.mkdtemp())
    tmp2, bot2, _ = make_env(tmp2)
    kinds = []
    for i in range(9):
        rr = bot2.handle_text("555", "apa kabar hari ini")
        kinds.append(rr.get("kind"))
    check("client_8_ok", all(k == "chat" for k in kinds[:8]))
    check("client_9_blocked", kinds[8] == "quota_block")

    tmp3 = Path(tempfile.mkdtemp())
    tmp3, bot3, _ = make_env(tmp3)
    r = bot3.handle_text("999", "/simulasi_klien")
    check("sim_mode_on", r.get("kind") == "mode_switch" and r.get("status") == "SIM_CLIENT")
    r = bot3.handle_text("999", "/mode_owner")
    check("sim_mode_off", r.get("kind") == "mode_switch" and r.get("status") == "OWNER")

    import shutil
    for p in (Path("buffy-bridge/inbox/owner_telegram_requests.jsonl"),
              Path("buffy-bridge/inbox/telegram_bridge_task.md")):
        try:
            p.unlink()
        except FileNotFoundError:
            pass

    print("RINGKASAN: %d/%d lulus" % (ok, total))


if __name__ == "__main__":
    run()
