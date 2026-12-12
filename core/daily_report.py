"""Penyusun laporan pagi dan rekap malam untuk klien.

Aturan:
- Teks saja. Tidak memotong media, tidak mengirim, tidak membuka jaringan.
- Fail-closed: fakta kurang atau salah tipe berarti ReportError, bukan laporan kosong.
- Alamat IP dan rahasia diredaksi sebelum teks disusun.
- Laporan memakai label perangkat, bukan alamat internal.
"""

import datetime
import re

from core import log_format

KINDS = {
    "morning_report": ("LAPORAN PAGI", "Ringkasan malam tadi dan kesiapan hari ini."),
    "night_recap": ("REKAP MALAM", "Ringkasan seluruh kejadian hari ini."),
}
DEVICE_KEYS = ("recorder", "stb", "cameras")
DEVICE_LABELS = {"recorder": "NVR/DVR", "dvr": "NVR/DVR", "stb": "STB",
                 "cameras": "Kamera"}
EVENT_KEYS = ("total", "new", "pending")
MAX_NOTES = 5
_IP_RE = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b")


class ReportError(ValueError):
    """Fakta laporan tidak lengkap atau tidak sah."""


def mask(text) -> str:
    """Redaksi rahasia dan alamat IP, satu baris."""
    return _IP_RE.sub("***", log_format.redact(str(text)))


def _require(cond, code):
    if not cond:
        raise ReportError(code)


def validate_facts(facts) -> dict:
    _require(isinstance(facts, dict), "FACTS_NOT_OBJECT")
    location = facts.get("location")
    _require(isinstance(location, str) and location.strip(), "FACTS_INCOMPLETE:location")

    devices = facts.get("devices")
    _require(isinstance(devices, dict), "FACTS_INCOMPLETE:devices")
    # Dukung nama lama "dvr" dan nama baru "recorder" (NVR/DVR).
    if "dvr" in devices and "recorder" not in devices:
        devices["recorder"] = devices["dvr"]
    _require("recorder" in devices or "dvr" in devices,
             "FACTS_INCOMPLETE:devices.recorder")
    for key in ("stb", "cameras"):
        _require(key in devices, f"FACTS_INCOMPLETE:devices.{key}")
    for key in ("recorder", "stb"):
        _require(isinstance(devices[key], str) and devices[key].strip(),
                 f"FACTS_INCOMPLETE:devices.{key}")
    cameras = devices["cameras"]
    _require(isinstance(cameras, dict), "FACTS_INCOMPLETE:devices.cameras")
    for key in ("alive", "total"):
        value = cameras.get(key)
        _require(isinstance(value, int) and not isinstance(value, bool) and value >= 0,
                 f"FACTS_INVALID:devices.cameras.{key}")
    _require(cameras["alive"] <= cameras["total"], "FACTS_INVALID:devices.cameras")

    events = facts.get("events")
    _require(isinstance(events, dict), "FACTS_INCOMPLETE:events")
    for key in EVENT_KEYS:
        value = events.get(key)
        _require(isinstance(value, int) and not isinstance(value, bool) and value >= 0,
                 f"FACTS_INVALID:events.{key}")

    media = facts.get("media")
    _require(isinstance(media, dict), "FACTS_INCOMPLETE:media")
    for key in ("clips", "frames"):
        value = media.get(key)
        _require(isinstance(value, int) and not isinstance(value, bool) and value >= 0,
                 f"FACTS_INVALID:media.{key}")

    notes = facts.get("notes", [])
    _require(isinstance(notes, list) and all(isinstance(n, str) for n in notes),
             "FACTS_INVALID:notes")
    _require(len(notes) <= MAX_NOTES, "FACTS_INVALID:notes_too_many")
    return facts


def overall_status(facts: dict) -> str:
    devices = facts["devices"]
    recorder = devices.get("recorder", devices.get("dvr"))
    if recorder != "OK" or devices["stb"] != "OK":
        return "PERLU PERHATIAN"
    cameras = devices["cameras"]
    if cameras["total"] == 0 or cameras["alive"] < cameras["total"]:
        return "PERLU PERHATIAN"
    return "NORMAL"


def _device_line(key: str, facts: dict) -> str:
    devices = facts["devices"]
    if key == "cameras":
        c = devices["cameras"]
        return f"  {'Kamera':<17}: {c['alive']} dari {c['total']} hidup"
    label = DEVICE_LABELS.get(key, key.upper())
    value = devices.get(key)
    if value is None and key == "recorder":
        value = devices.get("dvr")
    return f"  {label:<17}: {value}"


def _next_step(facts: dict, status: str) -> str:
    if status == "NORMAL":
        return "Tidak ada tindakan darurat. Pantau seperti biasa."
    devices = facts["devices"]
    recorder = devices.get("recorder", devices.get("dvr"))
    if recorder != "OK":
        return "Periksa NVR/DVR. Hubungi pemilik bila tetap mati."
    if devices["stb"] != "OK":
        return "Periksa STB. Cek daya dan jaringan."
    return "Periksa kamera yang mati. Cek kabel dan daya."


def compose(kind, facts, now: datetime.datetime | None = None) -> dict:
    """Susun teks laporan. Tanpa kiriman, tanpa media."""
    if kind not in KINDS:
        raise ReportError("KIND_UNKNOWN")
    data = validate_facts(facts)
    stamp = now or datetime.datetime.now()
    title, subtitle = KINDS[kind]
    status = overall_status(data)
    events, media = data["events"], data["media"]

    lines = [
        f"{title} — {stamp.strftime('%d-%m-%Y')}",
        "=" * 46,
    ]
    if kind == "morning_report":
        lines.append("Selamat pagi. Berikut ringkasan kondisi lokasi Anda hari ini.")
        lines.append("")
    lines += [
        f" Lokasi          : {mask(data['location'])}",
        f" Disusun         : {stamp.strftime('%H:%M')} WIB",
        f" Status          : {status}",
        f" {subtitle}",
        "",
        "KEJADIAN",
        f"  Total event     : {events['total']}",
        f"  Baru            : {events['new']}",
        f"  Menunggu review : {events['pending']}",
        "",
        "PERANGKAT",
    ]
    for key in DEVICE_KEYS:
        if key in ("recorder",) and "recorder" not in data["devices"] and "dvr" not in data["devices"]:
            continue
        lines.append(_device_line(key, data))
    lines += [
        "",
        "MEDIA",
        f"  Klip siap       : {media['clips']} (belum dikirim)",
        f"  Frame tersimpan : {media['frames']}",
        "",
        "CATATAN",
    ]
    if data.get("notes"):
        lines += [f"  - {mask(n)}" for n in data["notes"]]
    else:
        lines.append("  - Tidak ada catatan.")
    lines += [
        "",
        f"Langkah berikutnya: {_next_step(data, status)}",
        "Laporan ini disusun otomatis. Media tidak dikirim tanpa izin.",
    ]
    text = "\n".join(lines)
    return {"ok": True, "kind": kind, "title": title, "status": status, "text": text}


def incident_summary(incidents) -> str:
    """Ringkasan insiden terstruktur untuk laporan harian (teks saja)."""
    if not isinstance(incidents, list):
        return "Tidak ada pemicu insiden."
    counts = {}
    for inc in incidents:
        if isinstance(inc, dict):
            key = str(inc.get("trigger_type") or "UNKNOWN")
            counts[key] = counts.get(key, 0) + 1
    if not counts:
        return "Tidak ada pemicu insiden."
    return "Insiden: " + ", ".join(f"{k}={v}" for k, v in sorted(counts.items())) + " (BLOCKED_NEEDS_APPROVAL)"


def summary_line(report: dict) -> str:
    """Satu baris untuk log standar."""
    first = str(report.get("text", "")).splitlines()[0] if report.get("text") else "-"
    return f"{first} | status {report.get('status', '-')}"
