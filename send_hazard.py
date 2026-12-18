import os, datetime, json, sys
from pathlib import Path
root = Path(__file__).resolve().parent if "__file__" in globals() else Path(".")
sys.path.insert(0, str(root))
# load .env
for line in (root / ".env").read_text(encoding="utf-8").splitlines():
    line = line.strip()
    if not line or line.startswith("#") or "=" not in line:
        continue
    k, v = line.split("=", 1)
    os.environ.setdefault(k.strip(), v.strip())
from core.telegram_access import TelegramAccess
import oyyo_telegram_handler as h
from core import telegram_client
access = TelegramAccess(config=json.loads((root / "config" / "telegram_clients.json").read_text(encoding="utf-8")),
                        env=os.environ)
client = telegram_client.TelegramClient()
bot = h.OyyoTelegram(client=client, access=access, env=os.environ,
                     now_fn=lambda: datetime.datetime.now())
now = datetime.datetime.now()
event = {
    "kind": "fire",
    "camera": "xiaomi_cam1",
    "site_id": "SITE-MINI-PC",
    "confidence": 0.92,
    "frames": [
        {"confidence": 0.92, "timestamp": now.isoformat()},
        {"confidence": 0.90, "timestamp": now.isoformat()},
    ],
    "area_growth": True,
    "growing_area": True,
}
result = bot.handle_hazard(event)
print(json.dumps(result, ensure_ascii=False, indent=2))
