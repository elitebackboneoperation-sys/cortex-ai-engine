"""Laporan diagnostik aman dari readiness_summary. Baca murni, tanpa jaringan/MCP.

Prinsip: DAFTAR IZIN (whitelist), bukan daftar larangan.
- Hanya kunci yang dikenal yang keluar. Kunci lain dibuang, termasuk yang tidak terduga.
- Blocker dan alasan allowlist hanya lolos jika termasuk kode yang dikenal.
- Status sampel hanya lolos jika berformat kode huruf besar. Selain itu diganti REDACTED.
- Verdict DIHITUNG ULANG di sini. READY hanya jika tidak ada blocker, kill switch aktif,
  dan TRANSPORT_NOT_ACTIVE tidak ada. Selama MCP belum aktif, hasilnya selalu NOT_READY.
- Tidak memuat alias penerima, isi pesan, nomor telepon, atau secret. Penerima hanya berupa jumlah.
"""

import re

KNOWN_BLOCKERS = frozenset({
    "KILL_SWITCH_OFF", "NO_HANDLER", "NO_RECIPIENTS", "ALLOWLIST_INVALID",
    "RATE_CONFIG_INVALID", "CONFIG_NOT_OBJECT", "TRANSPORT_NOT_ACTIVE",
})
KNOWN_ALLOWLIST_REASONS = frozenset({
    "RECIPIENTS_NOT_LIST", "RECIPIENT_NOT_OBJECT", "BAD_ALIAS", "DUPLICATE_ALIAS",
    "CHANNEL_NOT_ALLOWED", "BAD_NUMBER_REF", "BAD_ALLOWED_CAMERAS", "RECIPIENT_NOT_ALLOWED",
})
KNOWN_KILL_REASONS = frozenset({
    "OK", "MISSING", "UNREADABLE", "INVALID_JSON", "INVALID_STRUCTURE", "NOT_BOOLEAN", "DISABLED", "NOT_LOADED",
})
STATUS_RE = re.compile(r"^[A-Z][A-Z_]{1,60}$")


def diagnostic_report(summary: object) -> dict:
    src = summary if isinstance(summary, dict) else {}

    # Menerima format readiness_summary (kunci "kill_switch") maupun laporan ini sendiri
    # (kunci "kill_switch_enabled" + "kill_switch_reason"), sehingga pemanggilan ulang idempoten.
    if "kill_switch" in src:
        raw_reason = src.get("kill_switch")
        kill_ok = raw_reason == "OK"
    else:
        raw_reason = src.get("kill_switch_reason")
        kill_ok = src.get("kill_switch_enabled") is True and raw_reason == "OK"

    blockers = [b for b in src.get("blockers", []) if isinstance(b, str) and b in KNOWN_BLOCKERS]
    if not kill_ok and "KILL_SWITCH_OFF" not in blockers:
        blockers.append("KILL_SWITCH_OFF")
    if "TRANSPORT_NOT_ACTIVE" not in blockers:
        blockers.append("TRANSPORT_NOT_ACTIVE")
    blockers = list(dict.fromkeys(blockers))

    count = src.get("recipients_configured", 0)
    if not isinstance(count, int) or isinstance(count, bool) or count < 0:
        count = 0

    reasons = [r for r in src.get("allowlist_reasons", [])
               if isinstance(r, str) and r in KNOWN_ALLOWLIST_REASONS]

    report = {
        "verdict": "NOT_READY" if blockers else "READY",
        "blockers": blockers,
        "kill_switch_enabled": kill_ok,
        "kill_switch_reason": raw_reason if isinstance(raw_reason, str) and raw_reason in KNOWN_KILL_REASONS
        else "UNKNOWN",
        "recipients_configured": count,
        "allowlist_reasons": list(dict.fromkeys(reasons)),
    }

    sample = src.get("sample")
    if isinstance(sample, dict):
        status = sample.get("status")
        report["sample"] = {
            "status": status if isinstance(status, str) and STATUS_RE.match(status) else "REDACTED",
            "dry_run": sample.get("dry_run") is True,
            "sent": sample.get("sent") is True,
        }
    return report


def format_report_text(report: dict) -> str:
    """Teks ringkas untuk manusia. Hanya memakai field yang sudah disaring."""
    lines = [
        f"VERDICT           : {report['verdict']}",
        f"Blocker           : {', '.join(report['blockers']) or '-'}",
        f"Kill switch aktif : {'ya' if report['kill_switch_enabled'] else 'tidak'} ({report['kill_switch_reason']})",
        f"Jumlah penerima   : {report['recipients_configured']}",
        f"Alasan allowlist  : {', '.join(report['allowlist_reasons']) or '-'}",
    ]
    if "sample" in report:
        s = report["sample"]
        lines.append(f"Sampel (dry-run)  : status={s['status']} sent={s['sent']}")
    return "\n".join(lines)
