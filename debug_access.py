import os, json
from pathlib import Path
root = Path(__file__).resolve().parent
for line in (root / ".env").read_text(encoding="utf-8").splitlines():
    line=line.strip()
    if line and not line.startswith("#") and "=" in line:
        k,v=line.split("=",1); os.environ.setdefault(k.strip(),v.strip())
from core.telegram_access import TelegramAccess
a = TelegramAccess(config=json.loads((root/"config"/"telegram_clients.json").read_text(encoding="utf-8")), env=os.environ)
print("records:", a.records())
print("owners:", a.owner_chat_ids())
