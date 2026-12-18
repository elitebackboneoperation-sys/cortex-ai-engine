"""Helper logging terpusat: setiap log JSONL ditulis ke logs/<nama>.log."""

import datetime
import json
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
LOGS_DIR = BASE_DIR / "logs"


def write_log(log_name: str, entry: dict, encoding: str = "utf-8") -> None:
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    record = {"timestamp": datetime.datetime.now().isoformat(), **entry}
    with (LOGS_DIR / f"{log_name}.log").open("a", encoding=encoding) as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
