"""Snapshot telemetri live untuk konteks chat Agent Oyyo.

Mengumpulkan ringkasan keadaan saat ini sebelum prompt dikirim ke model:
- waktu lokal (pagi/siang/sore/malam) + jam
- port Mini PC: 8787 (ingest) dan 8790 (dashboard)
- status stream go2rtc (RTSP kamera)
- beberapa event log terakhir

Aturan:
- Hanya baca. Tidak mengubah berkas, tidak mengirim data keluar.
- Semua probe boleh disuntikkan agar uji tidak membuka jaringan.
- Kegagalan probe tidak melempar exception: nilainya dilaporkan sebagai False/-.
"""

import datetime
import json
import os
import socket
import urllib.request
from pathlib import Path

import core.logging_utils as lu
from core.log_format import clean

BASE_DIR = Path(__file__).resolve().parent.parent
GO2RTC_URL = "http://127.0.0.1:1984/api/streams"
WEATHER_URL = "https://api.open-meteo.com/v1/forecast?latitude=-8.65&longitude=115.22&current_weather=true"
BRIDGE_RESULT_MAX = 240
EVENT_LOG = "internal_notices"
PORT_INGEST = 8787
PORT_DASHBOARD = 8790
MAX_EVENTS = 3
USER_AGENT = "CortexCam-Oyyo/1.0"
_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def part_of_day(now: datetime.datetime | None = None) -> str:
    """pagi 04-10, siang 11-14, sore 15-18, malam 19-03."""
    hour = (now or datetime.datetime.now()).hour
    if 4 <= hour <= 10:
        return "pagi"
    if 11 <= hour <= 14:
        return "siang"
    if 15 <= hour <= 18:
        return "sore"
    return "malam"


def port_open(host: str, port: int, timeout: float = 0.5) -> bool:
    """True bila port menerima koneksi TCP. Tidak mengirim data apa pun."""
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except (OSError, ValueError):
        return False


def go2rtc_streams(url: str | None = None, timeout: float = 2.0) -> dict:
    """Baca daftar stream go2rtc. Kembalikan ringkasan teks pendek."""
    target = url or os.environ.get("GO2RTC_URL") or GO2RTC_URL
    try:
        req = urllib.request.Request(target, headers={"User-Agent": USER_AGENT})
        with _DIRECT_OPENER.open(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return {"ok": False, "text": "go2rtc tidak terjangkau", "streams": 0}
    if not isinstance(data, dict) or not data:
        return {"ok": True, "text": "tidak ada stream terdaftar", "streams": 0}
    parts = []
    for name, info in data.items():
        info = info or {}
        producers = len(info.get("producers") or [])
        consumers = len(info.get("consumers") or [])
        parts.append(f"{name} {'aktif' if producers else 'mati'} "
                     f"({producers} producer, {consumers} consumer)")
    return {"ok": True, "text": "; ".join(parts), "streams": len(data)}



def fetch_weather(url: str | None = None, timeout: float = 5.0) -> dict:
    """Ambil cuaca Bali dari Open-Meteo. Kembalikan ringkasan teks."""
    target = url or WEATHER_URL
    try:
        req = urllib.request.Request(target, headers={"User-Agent": USER_AGENT})
        with _DIRECT_OPENER.open(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return {"ok": False, "text": "cuaca tidak terjangkau"}
    current = (data or {}).get("current_weather") or {}
    temp = current.get("temperature")
    wind = current.get("windspeed")
    code = current.get("weathercode")
    parts = []
    if temp is not None:
        parts.append(f"{temp} C")
    if wind is not None:
        parts.append(f"angin {wind} km/h")
    if code is not None:
        parts.append(f"kode {code}")
    text = ", ".join(parts) if parts else "data cuaca belum terbaca"
    return {"ok": True, "text": text, "temperature": temp, "windspeed": wind,
            "weathercode": code}


def read_bridge_result(path: str | None = None, max_chars: int = BRIDGE_RESULT_MAX) -> str:
    """Baca ringkasan hasil Buffy dari outbox/latest_result.md."""
    try:
        from core import oyyo_bridge
        target = path or str(oyyo_bridge.LATEST_RESULT_PATH)
    except Exception:
        target = path
    try:
        text = Path(target).read_text(encoding="utf-8")
    except OSError:
        return ""
    text = text.strip()
    if len(text) > max_chars:
        text = text[:max_chars] + "..."
    return text


def last_events(limit: int = MAX_EVENTS) -> list[str]:
    """Ambil ringkasan beberapa baris terakhir logs/internal_notices.log."""
    path = lu.LOGS_DIR / f"{EVENT_LOG}.log"
    if not path.exists():
        return []
    try:
        lines = [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    except OSError:
        return []
    out = []
    for line in lines[-limit:]:
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        stamp = str(obj.get("timestamp") or "")[11:16]
        body = obj.get("event") or obj.get("note") or obj.get("status") or "-"
        cam = obj.get("camera_id") or "-"
        out.append(clean(f"{stamp} {cam} {body}", 90))
    return out


def snapshot(now: datetime.datetime | None = None, port_probe=None, streams_probe=None,
             events_reader=None, weather_probe=None, bridge_reader=None) -> dict:
    """Kumpulkan snapshot telemetri. Semua probe bisa diganti saat uji."""
    moment = now or datetime.datetime.now()
    probe = port_probe or port_open
    streams = streams_probe or go2rtc_streams
    reader = events_reader or last_events
    try:
        stream_info = streams()
    except Exception:
        stream_info = {"ok": False, "text": "go2rtc gagal dibaca", "streams": 0}
    try:
        events = list(reader())
    except Exception:
        events = []
    weather_fn = weather_probe or fetch_weather
    bridge_fn = bridge_reader or read_bridge_result
    try:
        weather_info = weather_fn()
    except Exception:
        weather_info = {"ok": False, "text": "cuaca tidak terjangkau"}
    try:
        bridge_text = bridge_fn()
    except Exception:
        bridge_text = ""
    return {
        "generated_at": moment.isoformat(timespec="seconds"),
        "clock": moment.strftime("%H:%M"),
        "time_of_day": part_of_day(moment),
        "node": os.environ.get("CORTEX_NODE_NAME") or "mini-pc",
        "ports": {
            "ingest_8787": bool(probe("127.0.0.1", PORT_INGEST)),
            "dashboard_8790": bool(probe("127.0.0.1", PORT_DASHBOARD)),
        },
        "rtsp": stream_info if isinstance(stream_info, dict) else {"ok": False, "text": "-"},
        "events": events,
        "weather": weather_info if isinstance(weather_info, dict) else {"ok": False, "text": str(weather_info)},
        "bridge": bridge_text,
    }


def format_for_prompt(snap: dict) -> str:
    """Teks pendek siap suntik ke system prompt."""
    snap = snap if isinstance(snap, dict) else {}
    ports = snap.get("ports") or {}
    rtsp = snap.get("rtsp") or {}
    weather = snap.get("weather") or {}
    lines = [
        f"Waktu: {snap.get('time_of_day', '-')} ({snap.get('clock', '-')}) di {snap.get('node', '-')}",
        "Port: ingest 8787 {} | dashboard 8790 {}".format(
            "HIDUP" if ports.get("ingest_8787") else "MATI",
            "HIDUP" if ports.get("dashboard_8790") else "MATI"),
        f"RTSP/go2rtc: {clean(rtsp.get('text', '-'), 160)}",
        f"Cuaca Bali: {clean(weather.get('text', '-'), 120)}",
    ]
    events = snap.get("events") or []
    lines.append("Event terakhir: " + ("; ".join(events) if events else "belum ada"))
    bridge = snap.get("bridge")
    if bridge:
        lines.append("Antrean Buffy: " + clean(str(bridge).splitlines()[0] if isinstance(bridge, str) else str(bridge), 160))
    text = "\n".join(lines)
    return text[:900]
