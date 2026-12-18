"""Ekspor laporan Agent Oyyo ke PDF tabel (fpdf2) dan deteksi permintaan ekspor."""

import datetime
import re
import tempfile
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
# File PDF bersifat sementara; dihapus setelah terkirim via sendDocument.
EXPORT_DIR = Path(tempfile.gettempdir()) / "oyyo_pdf"

_PDF_REQUEST_RE = re.compile(
    r"(?:\b(?:ekspor|export|unduh|download|kirim|buat)\b.*\bpdf\b)|"
    r"\b(?:laporan|report)\b.*\bpdf\b|\bpdf\b.*\b(?:laporan|report)\b|"
    r"\brekap\b.*\btabel\b|\btabel\b.*\brekap\b|\b(?:log|rekap)\b.*\btabel\b",
    re.IGNORECASE,
)


def is_pdf_request(text: str) -> bool:
    value = str(text or "").strip()
    low = value.lower()
    if low.split(" ", 1)[0] in ("/pdf", "/laporan_pdf", "/laporanpdf",
                                "/export_pdf", "/ekspor_pdf", "/rekap_tabel",
                                "/rekap"):
        return True
    return bool(_PDF_REQUEST_RE.search(value))


def pick_job(now: datetime.datetime | None = None) -> str:
    """Pilih slot laporan sesuai jam WITA: pagi, siang, atau malam."""
    try:
        from oyyo_scheduler import _wita_moment
        moment = _wita_moment(now)
    except Exception:  # noqa: BLE001
        moment = now or datetime.datetime.now()
    hour = moment.hour
    if hour < 11:
        return "morning"
    if hour < 17:
        return "noon"
    return "night"


def _ascii_safe(text) -> str:
    value = str(text or "")
    for old, new in (
        ("\u2705", "[OK]"), ("\u274c", "[X]"),
        ("\u26a0\ufe0f", "[!]"), ("\u26a0", "[!]"),
        ("\u2600\ufe0f", ""), ("\u2600", ""),
        ("\U0001f324\ufe0f", ""), ("\U0001f319", ""),
        ("\U0001f4cd", ""), ("\U0001f5d3\ufe0f", ""),
        ("\U0001f4f9", ""), ("\U0001f525", ""),
        ("\U0001f4a7", ""), ("\U0001f5a5\ufe0f", ""),
        ("\U0001f9e0", ""), ("\U0001f4a1", ""),
        ("\U0001f4ac", ""), ("\U0001f4f8", ""),
        ("\u2014", "-"), ("\u2013", "-"),
        ("\u2022", "-"), ("\u2026", "..."),
    ):
        value = value.replace(old, new)
    value = value.encode("latin-1", "replace").decode("latin-1")
    return value


def report_rows(job: str, stats: dict, now: datetime.datetime | None = None) -> list[tuple[str, str]]:
    """Susun baris tabel laporan dari stats dan helper oyyo_scheduler."""
    from oyyo_scheduler import _wita_label, _wita_moment, _cam_lines

    moment = _wita_moment(now)
    site = stats.get("site") or stats.get("site_id") or "SITE-MINI-PC"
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
    summary = stats.get("summary") or (
        f"Deteksi hari ini: {detections} kejadian. Semua kamera aktif normal."
        if job == "night" else
        f"Deteksi tercatat: {detections} kejadian. Semua kamera aktif normal."
    )
    suggestion = stats.get("suggestion") or (
        "Pastikan pintu utama tetap terkunci setelah jam kerja ya. "
        "Kalau mau cek rekaman detail atau minta klip video, tinggal balas "
        "pesan ini aja - Oyyo siap bantu 24 jam!"
    )
    raw_events = stats.get("events") or stats.get("recent_events") or stats.get("event_log")
    if isinstance(raw_events, (list, tuple)) and raw_events:
        event_log = "\n".join(f"- {str(item)[:180]}" for item in raw_events[:12])
    else:
        event_log = f"{detections} kejadian tercatat hari ini."
    return [
        ("Site", site),
        ("Waktu (WITA)", _wita_label(moment)),
        ("Status Kamera", _cam_lines(stats)),
        ("Log Kejadian", event_log),
        ("Api & Asap", fire),
        ("Level Air", water),
        ("Kesehatan Sistem", health),
        ("Ringkasan Oyyo", summary),
        ("Saran Oyyo", suggestion),
    ]


def export_report_pdf(job: str | None = None, stats: dict | None = None,
                      now: datetime.datetime | None = None,
                      output_dir: Path | None = None) -> Path:
    """Buat file PDF tabel laporan Agent Oyyo. Kembalikan path file."""
    try:
        from fpdf import FPDF
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError("FPDF_MISSING") from exc
    from oyyo_scheduler import JOBS, _wita_moment, collect_stats

    moment = _wita_moment(now)
    job = job if job in JOBS else pick_job(moment)
    stats = stats if isinstance(stats, dict) else collect_stats(now)
    folder = Path(output_dir) if output_dir else EXPORT_DIR
    folder.mkdir(parents=True, exist_ok=True)
    stamp = moment.strftime("%Y%m%d-%H%M%S")
    target = folder / f"laporan-oyyo-{job}-{stamp}.pdf"
    counter = 1
    while target.exists():
        target = folder / f"laporan-oyyo-{job}-{stamp}-{counter}.pdf"
        counter += 1

    label = _ascii_safe(JOBS.get(job, {}).get("label") or f"Laporan {job}")
    pdf = FPDF(orientation="P", unit="mm", format="A4")
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 15)
    pdf.cell(0, 10, "Laporan Agent Oyyo - EBO CortexCam", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 10)
    pdf.cell(0, 7, _ascii_safe(label), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(3)

    rows = report_rows(job, stats, moment)
    pdf.set_font("Helvetica", "", 10)
    with pdf.table(col_widths=(45, 125), text_align=("LEFT", "LEFT"),
                   line_height=5.5, first_row_as_headings=True) as table:
        head = table.row()
        head.cell("Komponen")
        head.cell("Keterangan")
        for key, value in rows:
            row = table.row()
            row.cell(_ascii_safe(key))
            row.cell(_ascii_safe(value))

    pdf.ln(4)
    pdf.set_font("Helvetica", "I", 8)
    pdf.cell(0, 5, _ascii_safe(
        "Dibuat otomatis oleh Agent Oyyo. Waktu: " + moment.strftime("%d-%m-%Y %H:%M WITA")),
        new_x="LMARGIN", new_y="NEXT")
    pdf.output(str(target))
    return target
