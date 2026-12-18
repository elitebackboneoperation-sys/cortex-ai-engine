"""Pemeriksaan kesehatan operasional (operational health check). Baca murni.

Memverifikasi integritas berkas di config\\ dan logs\\:
- setiap *.json di config dan logs harus JSON valid
- setiap *.jsonl dan *.log: setiap baris non-kosong harus JSON valid (dihitung baris dan baris rusak)
- kill switch external_actions.json dibaca lewat load_external_config (nilai boolean saja)

Keluaran hanya nama berkas, jumlah, status valid, dan alasan kill switch. Isi berkas tidak pernah
dikembalikan. Tidak menulis atau memodifikasi apa pun. Folder yang tidak ada dilaporkan, tidak dibuat.
"""

import json
from pathlib import Path

from core.external_config import load_external_config

LINE_FILES = (".jsonl", ".log")


def _json_valid(path: Path) -> bool:
    try:
        json.loads(path.read_text(encoding="utf-8-sig"))
        return True
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return False


def _lines_report(path: Path) -> dict:
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return {"name": path.name, "lines": 0, "invalid": 1, "readable": False}
    lines = [ln for ln in raw.splitlines() if ln.strip()]
    invalid = 0
    for ln in lines:
        try:
            json.loads(ln)
        except json.JSONDecodeError:
            invalid += 1
    return {"name": path.name, "lines": len(lines), "invalid": invalid, "readable": True}


def ops_health(config_dir: Path, logs_dir: Path) -> dict:
    config_files = []
    config_missing = not config_dir.is_dir()
    if not config_missing:
        for p in sorted(config_dir.glob("*.json")):
            if p.is_file():
                config_files.append({"name": p.name, "valid": _json_valid(p)})

    log_files = []
    logs_missing = not logs_dir.is_dir()
    if not logs_missing:
        for p in sorted(logs_dir.iterdir()):
            if not p.is_file():
                continue
            if p.suffix == ".json":
                log_files.append({"name": p.name, "valid": _json_valid(p)})
            elif p.suffix in LINE_FILES:
                rep = _lines_report(p)
                log_files.append({"name": p.name, "valid": rep["invalid"] == 0 and rep["readable"],
                                  "lines": rep["lines"], "invalid_lines": rep["invalid"]})

    kill = load_external_config(config_dir / "external_actions.json")
    all_files = config_files + log_files
    warnings = []
    if config_missing:
        warnings.append("CONFIG_DIR_MISSING")
    if logs_missing:
        warnings.append("LOGS_DIR_MISSING")
    if any(not f["valid"] for f in all_files):
        warnings.append("INVALID_FILE")
    return {
        "config": config_files,
        "logs": log_files,
        "kill_switch": {"enabled": kill.enabled, "reason": kill.reason},
        "warnings": warnings,
        "all_valid": not warnings,
    }


def format_ops_text(r: dict) -> str:
    lines = [
        f"Kesehatan operasional : {'VALID' if r['all_valid'] else 'PERLU PERIKSA'} ({', '.join(r['warnings']) or '-'})",
        f"Kill switch           : {'aktif' if r['kill_switch']['enabled'] else 'mati'} ({r['kill_switch']['reason']})",
        f"Berkas config         : {len(r['config'])}",
        f"Berkas logs           : {len(r['logs'])}",
    ]
    for f in r["config"] + r["logs"]:
        lines.append(f"  - {f['name']}: {'valid' if f['valid'] else 'RUSAK'}"
                     + (f" (baris {f['lines']}, rusak {f['invalid_lines']})" if "lines" in f else ""))
    return "\n".join(lines)
