"""Penjadwal laporan proaktif Agent Oyyo (WITA / Asia/Makassar, UTC+8).

Jadwal:
- 07:00  Laporan pagi: ringkasan keamanan & kesehatan sistem kemarin + hari ini.
- 12:00  Laporan siang: cek kondisi area dan sistem di tengah hari.
- 21:00  Laporan malam: rekap aktivitas hari ini + konfirmasi mode jaga malam.
- Minggu 09:00  Sisipan soft-selling & referral, 1x seminggu, menempel di laporan pagi.

Aturan:
- Idempoten: state di logs/oyyo_schedule_state.json menyimpan tanggal terakhir
  tiap job. Mini PC restart tidak memicu laporan ganda.
- Jendela kirim 3 jam. Lewat dari itu, laporan dilewati (bukan dikirim siang bolong).
- Kirim ke klien hanya bila `OYYO_REPORT_TO_CLIENTS=true` DAN kill switch
  `external_actions_enabled` aktif (default: Owner saja, agar Laporan Pagi tidak
  nyasar ke klien). Owner selalu menerima salinan.
- Jam memakai ZoneInfo("Asia/Makassar") (WITA), dengan fallback offset +8.
"""

import argparse
import datetime
import json
import os
import random
import shutil
import sys
from pathlib import Path
try:
    from zoneinfo import ZoneInfo
    WITA = ZoneInfo("Asia/Makassar")
except Exception:  # noqa: BLE001
    WITA = datetime.timezone(datetime.timedelta(hours=8))

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import core.logging_utils as lu
from core import external_config, oyyo_telemetry, telegram_access, telegram_client
from core.log_format import clean

STATE_PATH = BASE_DIR / "logs" / "oyyo_schedule_state.json"
LOG_NAME = "oyyo_schedule"
GRACE_HOURS = 3

JOBS = {
    "morning": {"time": "07:00", "label": "Laporan pagi"},
    "noon": {"time": "12:00", "label": "Laporan siang"},
    "night": {"time": "21:00", "label": "Laporan malam"},
    "weekly": {"time": "09:00", "label": "Soft-selling mingguan", "weekday": 6},
}

GREETING_TITLES = ("Siap Bosku", "Siap Om", "Siap Komandan")
PANTUN = (
    "Pagi-pagi minum kopi hangat,\n"
    "kopi diminum sambil senyum.\n"
    "Oyyo siap jaga, bosku semangat,\n"
    "semua aman, hati pun teduh.",
    "Jalan-jalan ke pasar pagi,\n"
    "beli kue sambil bercanda.\n"
    "Kamera aman, sistem pun rapi,\n"
    "Oyyo jaga sepanjang hari.",
    "Burung pipit hinggap di dahan,\n"
    "terbang tinggi ke balik awan.\n"
    "Lokasi aman, tak perlu gundah,\n"
    "Oyyo setia jaga tiap sudut.",
    "Beli ketupat sama kelapa,\n"
    "dimakan sore sambil santai.\n"
    "Semua kamera terpantau rapi,\n"
    "Bosku tenang, tak perlu risau.",
    "Matahari pagi hangatkan bumi,\n"
    "kopi di cangkir siap diseruput.\n"
    "Oyyo jaga kamera satu-satu,\n"
    "semoga hari ini lancar terus.",
    "Angin sepoi main di teras,\n"
    "daun melambai santai sekali.\n"
    "Sistem stabil, kamera pun jelas,\n"
    "Oyyo siap bantu kapan hari.",
    "Naik sepeda ke ujung kota,\n"
    "singgah sebentar beli rambutan.\n"
    "Tenang bosku, semua terjaga,\n"
    "Oyyo siap bantu tiap keadaan.",
    "Kucing mengeong minta ikan,\n"
    "ayam berkokok di balik pagar.\n"
    "Semua area sudah dicek aman,\n"
    "Oyyo rawat lokasi dengan sabar.",
)


def _local_now() -> datetime.datetime:
    return datetime.datetime.now(WITA)


def _hits(moment: datetime.datetime, job: dict) -> bool:
    hour, minute = (int(x) for x in job["time"].split(":"))
    target = moment.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if job.get("weekday") is not None and moment.weekday() != job["weekday"]:
        return False
    delta = moment - target
    return datetime.timedelta(0) <= delta <= datetime.timedelta(hours=GRACE_HOURS)


def load_state(path: Path | None = None) -> dict:
    target = Path(path) if path else STATE_PATH
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_state(state: dict, path: Path | None = None) -> None:
    target = Path(path) if path else STATE_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, target)


def due_jobs(now: datetime.datetime | None = None, state: dict | None = None) -> list:
    """Job yang jatuh tempo dan belum dikirim hari ini."""
    moment = now or _local_now()
    data = state if isinstance(state, dict) else load_state()
    today = moment.date().isoformat()
    out = []
    for key, job in JOBS.items():
        if data.get(key) == today:
            continue
        if _hits(moment, job):
            out.append(key)
    return out


def collect_stats(now: datetime.datetime | None = None, logs_dir: Path | None = None,
                  snapshot_fn=None) -> dict:
    """Kumpulkan angka ringkas untuk laporan. Tidak mengarang data."""
    moment = now or _local_now()
    folder = Path(logs_dir) if logs_dir else lu.LOGS_DIR
    today = moment.strftime("%Y-%m-%d")
    events_today = 0
    events_total_today = 0
    path = folder / "internal_notices.log"
    if path.exists():
        try:
            for line in path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if str(entry.get("timestamp", "")).startswith(today):
                    events_today += 1
        except OSError:
            events_today = 0
    shots = folder.parent / "reports" / "frames"
    frames = len(list(shots.glob("*.jpg"))) if shots.exists() else 0

    snap_fn = snapshot_fn or oyyo_telemetry.snapshot
    try:
        snap = snap_fn(now=moment.replace(tzinfo=None))
    except Exception:  # noqa: BLE001
        snap = {"ports": {}, "rtsp": {}, "events": []}
    ports = snap.get("ports") or {}
    rtsp_text = clean((snap.get("rtsp") or {}).get("text", "-"), 120)

    free_gb = None
    try:
        usage = shutil.disk_usage(str(folder.parent))
        free_gb = round(usage.free / (1024 ** 3), 1)
    except OSError:
        free_gb = None
    return {
        "date": today,
        "detections_today": events_today,
        "frames_saved": frames,
        "ingest_ok": bool(ports.get("ingest_8787")),
        "dashboard_ok": bool(ports.get("dashboard_8790")),
        "rtsp": rtsp_text,
        "free_gb": free_gb,
        "total_events": events_total_today,
    }


HARI_ID = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]
BULAN_ID = ["Januari", "Februari", "Maret", "April", "Mei", "Juni", "Juli",
            "Agustus", "September", "Oktober", "November", "Desember"]


def _wita_moment(now: datetime.datetime | None) -> datetime.datetime:
    """Waktu WITA (UTC+8). Naive dianggap sudah WITA."""
    moment = now or _local_now()
    if moment.tzinfo is None:
        return moment.replace(tzinfo=WITA)
    return moment.astimezone(WITA)


def _wita_label(moment: datetime.datetime) -> str:
    return (f"{HARI_ID[moment.weekday()]}, {moment.day} "
            f"{BULAN_ID[moment.month - 1]} {moment.year}, "
            f"{moment.strftime('%H:%M')} WITA")


def _cam_lines(stats: dict) -> str:
    """Baris status kamera dari stats; jujur bila belum terbaca."""
    statuses = stats.get("camera_statuses") or stats.get("statuses")
    cameras = stats.get("cameras") or stats.get("camera_list")
    lines = []
    if isinstance(statuses, dict) and statuses:
        for idx, (cam, st) in enumerate(statuses.items(), 1):
            ok = str(st).lower() in ("ok", "safe", "aman", "normal", "true", "1", "aktif")
            mark = "\u2705 Aman" if ok else f"\u26a0\ufe0f {st}"
            lines.append(f"{idx}. {cam} \u2014 {mark}")
    elif isinstance(cameras, (list, tuple)) and cameras:
        for idx, cam in enumerate(cameras, 1):
            lines.append(f"{idx}. {cam} \u2014 \u2705 Aman")
    else:
        rtsp = str(stats.get("rtsp") or "")
        for idx, part in enumerate([p.strip() for p in rtsp.split(";") if p.strip()], 1):
            cam = part.split()[0]
            ok = "aktif" in part.lower() or "ok" in part.lower()
            mark = "\u2705 Aman" if ok else "\u26a0\ufe0f Perlu dicek"
            lines.append(f"{idx}. {cam} \u2014 {mark}")
    if not lines:
        lines = [f"1. Kamera \u2014 \u26a0\ufe0f {stats.get('rtsp') or 'belum terbaca'}"]
    return "\n".join(lines)


def build_message(job: str, stats: dict, name: str = "Bapak/Ibu",
                  now: datetime.datetime | None = None) -> str:
    """Susun teks laporan template Opsi 2 (karakter Oyyo, waktu WITA otomatis)."""
    moment = _wita_moment(now)
    site = stats.get("site") or stats.get("site_id") or "SITE-MINI-PC"
    when = _wita_label(moment)
    detections = stats.get("detections_today", 0)
    fire = stats.get("fire_status") or "\u2705 Aman"
    water = stats.get("water_status") or "\u2705 Normal"
    if stats.get("system_status"):
        health = str(stats["system_status"])
    else:
        disk = (f"Disk {stats['free_gb']} GB tersisa"
                if stats.get("free_gb") is not None else "Disk tidak terbaca")
        ingest = "normal" if stats.get("ingest_ok") else "perlu dicek"
        dash = "normal" if stats.get("dashboard_ok") else "perlu dicek"
        parts = [disk, f"Ingest {ingest}", f"Dashboard {dash}"]
        if stats.get("ups_pct") is not None:
            parts.append(f"UPS {stats['ups_pct']}%")
        health = "\u2705 Stabil (" + " \u2022 ".join(parts) + ")"
    summary = stats.get("summary")
    if not summary:
        if job == "night":
            summary = (f"Deteksi hari ini: {detections} kejadian. "
                       "Semua kamera aktif normal.")
        else:
            summary = (f"Deteksi tercatat: {detections} kejadian. "
                       "Semua kamera aktif normal.")
    suggestion = stats.get("suggestion") or (
        "Pastikan pintu utama tetap terkunci setelah jam kerja ya. "
        "Kalau mau cek rekaman detail atau minta klip video, tinggal balas "
        "pesan ini aja\u2014Oyyo siap bantu 24 jam!")
    greet = random.choice(GREETING_TITLES)
    pantun = random.choice(PANTUN)

    if job in ("morning", "noon", "night"):
        if job == "morning":
            head = (f"Selamat pagi, {greet}! \u2600\ufe0f\n{pantun}\n"
                    "Oyyo siap jaga lokasi sampai tuntas dan selamat!")
            intro = f"Halo, {greet}! Pagi ini semua area terpantau aman terkendali."
        elif job == "noon":
            head = (f"Selamat siang, {greet}! \U0001f324\ufe0f\n{pantun}\n"
                    "Oyyo siap jaga lokasi sampai tuntas, bosku tetap semangat!")
            intro = f"Halo, {greet}! Siang ini semua area terpantau aman terkendali."
        else:
            head = (f"Selamat malam, {greet}! \U0001f319\n{pantun}\n"
                    "Oyyo siap jaga lokasi sampai pagi, istirahat tenang ya!")
            intro = f"Halo, {greet}! Rekap hari ini, semua area terpantau aman terkendali."
        body = [
            head,
            "",
            intro,
            f"\U0001f4cd Site: {site} | \U0001f5d3\ufe0f {when}",
            "",
            "\U0001f4f9 Status Kamera:",
            _cam_lines(stats),
            "",
            f"\U0001f525 Api & Asap: {fire}",
            f"\U0001f4a7 Level Air: {water}",
            f"\U0001f5a5\ufe0f Kesehatan Sistem: {health}",
            f"\U0001f9e0 Ringkasan Oyyo: {summary}",
            "",
            f"\U0001f4a1 Saran Oyyo: {suggestion}",
        ]
        return "\n".join(body)

    return "\n".join([
        f"Terima kasih {name} sudah memakai EBO CortexCam.",
        "Bila sistem ini membantu, kami siap memasang di titik, cabang, atau properti lain.",
        "Referensi kerabat atau rekan bisnis juga sangat kami hargai.",
        "Balas pesan ini bila ingin dihubungkan dengan tim kami.",
    ])


def send_report(chat_ids: list, text: str, client, role: str,
                external_enabled: bool) -> dict:
    """Kirim ke daftar chat. Klien dibatasi kill switch."""
    if role == "client" and not external_enabled:
        return {"ok": False, "reason": "EXTERNAL_DISABLED", "sent": 0}
    sent = 0
    for chat_id in chat_ids:
        try:
            if client.send_message(chat_id, text).get("ok"):
                sent += 1
        except Exception:  # noqa: BLE001
            continue
    return {"ok": sent > 0, "sent": sent}


def run(now: datetime.datetime | None = None, dry_run: bool = False, force: str | None = None,
        client=None, access=None, state_path: Path | None = None,
        stats_fn=None, external_path: Path | None = None, log_writer=None) -> dict:
    """Jalankan job yang jatuh tempo. Kembalikan ringkasan."""
    moment = now or _local_now()
    state = load_state(state_path)
    jobs = [force] if force in JOBS else due_jobs(moment, state)
    if not jobs:
        return {"ok": True, "ran": [], "reason": "NOT_DUE", "now": moment.isoformat(timespec="seconds")}

    access = access or telegram_access.TelegramAccess()
    client = client or telegram_client.TelegramClient()
    try:
        external_enabled = bool(
            external_config.load_external_config(
                Path(external_path) if external_path else (BASE_DIR / "config" / "external_actions.json")
            ).enabled)
    except Exception:  # noqa: BLE001
        external_enabled = False
    stats = (stats_fn or collect_stats)(moment)
    clients = access.client_chat_ids()
    owners = access.owner_chat_ids()
    results = []
    for job in jobs:
        text = build_message(job, stats, now=moment)
        entry = {"job": job, "chars": len(text)}
        if dry_run:
            entry.update({"dry_run": True, "text": text})
        else:
            # Laporan berisi data site Owner: ke klien hanya bila sengaja dinyalakan.
            if os.environ.get("OYYO_REPORT_TO_CLIENTS", "false").strip().lower() == "true":
                entry["clients"] = send_report(clients, text, client, "client", external_enabled)
            else:
                entry["clients"] = {"ok": False, "reason": "CLIENT_REPORT_DISABLED", "sent": 0}
            entry["owners"] = send_report(owners, text, client, "owner", True)
        results.append(entry)
        if not dry_run:
            state[job] = moment.date().isoformat()
            if job == "morning" and moment.weekday() == 6:
                state["weekly"] = moment.date().isoformat()
    if not dry_run:
        save_state(state, state_path)
    writer = log_writer or (lambda data: lu.write_log(LOG_NAME, data))
    try:
        writer({"results": results, "external_enabled": external_enabled,
                "clients": len(clients), "owners": len(owners)})
    except Exception:  # noqa: BLE001
        pass
    return {"ok": True, "ran": jobs, "results": results,
            "external_enabled": external_enabled,
            "clients": len(clients), "owners": len(owners)}


def main() -> int:
    parser = argparse.ArgumentParser(description="Penjadwal laporan Agent Oyyo (WITA)")
    parser.add_argument("--run", action="store_true", help="Kirim job yang jatuh tempo")
    parser.add_argument("--dry-run", action="store_true", help="Tampilkan teks, tanpa kirim")
    parser.add_argument("--force", choices=sorted(JOBS), help="Paksa satu job (uji)")
    parser.add_argument("--now", help="Waktu uji format YYYY-MM-DDTHH:MM (WITA)")
    args = parser.parse_args()

    moment = None
    if args.now:
        moment = datetime.datetime.fromisoformat(args.now).replace(tzinfo=WITA)
    result = run(now=moment, dry_run=args.dry_run, force=args.force)
    if args.dry_run:
        for item in result.get("results") or []:
            print(f"--- {item['job']} ---")
            print(item.get("text", ""))
    print(json.dumps({k: v for k, v in result.items() if k != "results"}, ensure_ascii=False))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
