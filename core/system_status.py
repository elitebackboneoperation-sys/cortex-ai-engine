"""Ringkasan status sistem (health/readiness snapshot) untuk notifikasi. Baca murni.

Menggabungkan:
- laporan diagnostik aman (core/notify_diagnostics.py)
- metadata non-rahasia: status kill switch, jumlah penerima, dan registrasi handler
  internal vs eksternal

Aturan:
- Registri handler DITERIMA sebagai argumen (tidak diimpor dari action_worker). Yang keluar hanya
  NAMA handler yang dikenal dan jumlahnya. Nilai fungsi tidak pernah ikut keluar.
- Nama handler yang tidak dikenal hanya dihitung, namanya tidak ditampilkan.
- Verdict keseluruhan diturunkan dari diagnostik. Selama transport MCP belum aktif, selalu NOT_READY.
- Tidak melakukan jaringan, tidak membaca berkas, tidak mengubah masukan.
"""

from typing import Mapping

from core.notify_diagnostics import diagnostic_report

KNOWN_ACTIONS = {
    "record_internal_notice": "internal",
    "notify_owner": "external",
}
TRANSPORT_STATE = "QUEUED_ONLY"  # QueuedTransport: tidak mengirim apa pun


def system_status(diag: object, handlers: Mapping[str, object]) -> dict:
    report = diagnostic_report(diag if isinstance(diag, dict) else {})
    handlers = handlers if isinstance(handlers, dict) else {}  # fail-closed: tanpa handler

    internal, external, unknown = [], [], 0
    for name in handlers:
        kind = KNOWN_ACTIONS.get(name) if isinstance(name, str) else None
        if kind == "internal":
            internal.append(name)
        elif kind == "external":
            external.append(name)
        else:
            unknown += 1

    warnings = []
    if "notify_owner" in external and not report["kill_switch_enabled"]:
        warnings.append("EXTERNAL_HANDLER_WITH_KILL_SWITCH_OFF")
    if "notify_owner" in external and "TRANSPORT_NOT_ACTIVE" in report["blockers"]:
        warnings.append("EXTERNAL_HANDLER_WITHOUT_TRANSPORT")

    return {
        "overall": report["verdict"],
        "transport": {"state": TRANSPORT_STATE, "mcp_active": False},
        "kill_switch": {"enabled": report["kill_switch_enabled"], "reason": report["kill_switch_reason"]},
        "recipients_configured": report["recipients_configured"],
        "handlers": {
            "internal": sorted(internal),
            "external": sorted(external),
            "unknown_count": unknown,
            "notify_owner_registered": "notify_owner" in external,
        },
        "warnings": warnings,
        "diagnostic": report,
    }


def format_status_text(status: dict) -> str:
    h = status["handlers"]
    lines = [
        f"OVERALL           : {status['overall']}",
        f"Transport         : {status['transport']['state']} (mcp_active={status['transport']['mcp_active']})",
        f"Kill switch       : {'aktif' if status['kill_switch']['enabled'] else 'mati'} ({status['kill_switch']['reason']})",
        f"Jumlah penerima   : {status['recipients_configured']}",
        f"Handler internal  : {', '.join(h['internal']) or '-'}",
        f"Handler eksternal : {', '.join(h['external']) or '-'} (notify_owner terdaftar={h['notify_owner_registered']})",
        f"Handler tak dikenal: {h['unknown_count']}",
        f"Peringatan        : {', '.join(status['warnings']) or '-'}",
    ]
    return "\n".join(lines)
