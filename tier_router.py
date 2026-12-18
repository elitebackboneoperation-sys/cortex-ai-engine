"""Pemilih tier model 4 tingkat dengan failover berurutan.

Urutan (config/routing_tiers.json):
  Tier 1  deepseek_api  deepseek-flash  router / orkestrasi (butuh --approve-api + DEEPSEEK_API_KEY)
  Tier 2  gemini_api    gemini-2.0-flash cek visual on-demand (butuh --approve-api)
  Tier 3  cli         claude             coding / debug berat
  Tier 4  ollama      qwen2.5:1.5b       fallback offline lokal

Aturan:
- Tier dicoba berurutan menurut nomor tier. Tier pertama yang tersedia dipilih.
- Tier API tidak pernah dipakai tanpa --approve-api.
- Tier API yang menyebut api_key_env hanya tersedia bila kuncinya ada di lingkungan.
- Tier CLI hanya tersedia bila perintahnya ada di PATH.
- Ollama hanya "tersedia" bila endpoint menjawab.
- Bila tidak ada tier yang tersedia, tier ollama tetap dipilih sebagai
  OFFLINE_FALLBACK supaya sistem tidak diam tanpa catatan.
- Pemeriksaan kesehatan disuntik lewat parameter (ollama_check, which) agar
  pengujian tidak melakukan panggilan jaringan.
"""

import argparse
import datetime
import json
import os
import shutil
import urllib.error
import urllib.request
from pathlib import Path

from core.logging_utils import write_log

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config" / "routing_tiers.json"
OLLAMA_DEFAULT = "http://127.0.0.1:11434"


def check_ollama(endpoint: str, timeout: float = 1.5) -> bool:
    url = f"{endpoint.rstrip('/')}/api/tags"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return resp.status == 200
    except (urllib.error.URLError, TimeoutError, ValueError):
        return False


def tier_state(item: dict, approve_api: bool, ollama_check, which,
               env: dict | None = None) -> tuple[bool, str]:
    """Kembalikan (tersedia, alasan) untuk satu tier."""
    if item.get("enabled") is False:
        return False, "DISABLED"
    provider = item.get("provider")
    if provider == "gemini_api" or provider == "deepseek_api" or str(provider or "").endswith("_api"):
        needed = item.get("requires_explicit_api_approval", True)
        if needed and not approve_api:
            return False, "BLOCKED_NEEDS_APPROVAL"
        key_env = item.get("api_key_env")
        if key_env:
            source = env if isinstance(env, dict) else os.environ
            if not str(source.get(key_env) or "").strip():
                return False, "API_KEY_MISSING"
        return True, f"API approved ({provider})"
    if provider == "cli":
        cmd = item.get("command") or ""
        if cmd and which(cmd):
            return True, f"CLI '{cmd}' ditemukan di PATH"
        return False, "CLI_NOT_FOUND"
    if provider == "ollama":
        endpoint = item.get("endpoint") or OLLAMA_DEFAULT
        if ollama_check(endpoint):
            return True, f"Ollama menjawab di {endpoint}"
        return False, "OLLAMA_OFFLINE"
    return False, "UNKNOWN_PROVIDER"


def select_tier(tiers: list[dict], approve_api: bool, ollama_check=check_ollama,
                which=shutil.which, env: dict | None = None) -> dict:
    """Pilih tier pertama yang tersedia; jatuh ke ollama bila semua gagal."""
    ordered = sorted(tiers, key=lambda t: t.get("tier", 0))
    attempts: list[dict] = []
    for item in ordered:
        ok, reason = tier_state(item, approve_api, ollama_check, which, env)
        attempts.append({
            "tier": item.get("tier"),
            "name": item.get("name"),
            "provider": item.get("provider"),
            "available": ok,
            "reason": reason,
        })
        if ok:
            return {
                "selected": item,
                "reason": f"Tier {item.get('tier')} ({item.get('name')}): {reason}",
                "attempts": attempts,
                "fallback": False,
            }
    offline = next((t for t in reversed(ordered) if t.get("provider") == "ollama"), ordered[-1])
    return {
        "selected": offline,
        "reason": (
            f"OFFLINE_FALLBACK: tidak ada tier tersedia, pakai Tier {offline.get('tier')} "
            f"({offline.get('name')})"
        ),
        "attempts": attempts,
        "fallback": True,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="4-Tier Routing & Failover Checker")
    parser.add_argument(
        "--approve-api",
        action="store_true",
        help="Izinkan pemanggilan tier API Gemini",
    )
    parser.add_argument(
        "--task",
        default="Routing check",
        help="Deskripsi tugas singkat untuk dicatat ke log",
    )
    args = parser.parse_args()

    config = json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig"))
    tiers = config["tiers"]
    result = select_tier(tiers, args.approve_api)
    chosen = result["selected"]

    entry = {
        "timestamp": datetime.datetime.now().isoformat(),
        "task": args.task,
        "approve_api": args.approve_api,
        "selected_tier": chosen["tier"],
        "selected_name": chosen["name"],
        "selected_model": chosen.get("model") or chosen.get("command") or "-",
        "fallback": result["fallback"],
        "reason": result["reason"],
        "attempts": result["attempts"],
    }
    write_log("router", entry, encoding="utf-8-sig")
    print(
        f"Tier terpilih: Tier {chosen['tier']} ({chosen['name']}) | Alasan: {result['reason']}"
    )


if __name__ == "__main__":
    main()
