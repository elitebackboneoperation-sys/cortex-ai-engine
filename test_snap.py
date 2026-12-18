import os, sys
from pathlib import Path
root = Path(__file__).resolve().parent
for line in (root / ".env").read_text(encoding="utf-8").splitlines():
    line=line.strip()
    if line and not line.startswith("#") and "=" in line:
        k,v=line.split("=",1); os.environ.setdefault(k.strip(),v.strip())
sys.path.insert(0,str(root))
from core import oyyo_media
print(oyyo_media.fetch_snapshot("xiaomi_cam1"))
