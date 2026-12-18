"""Pre-flight & checklist kesiapan notify_owner. Baca murni, tanpa jaringan/MCP, tanpa aktivasi.

Masukan: hasil system_status() (sudah disaring). Keluaran: daftar prasyarat dengan status
PASS/FAIL, pihak yang harus bertindak (kunci "actor": user atau dev), dan keputusan GO atau NO_GO.

- Item memakai ID dan label tetap. Tidak ada data dinamis (alias, pesan, nomor) di keluaran.
- Keputusan GO hanya jika SEMUA item PASS. Fungsi ini tidak mengaktifkan apa pun. GO berarti
  "semua prasyarat terpenuhi", bukan izin untuk mengirim.
- Tidak membaca berkas, tidak mengubah masukan.
"""

# (id, label, owner) -- owner: pihak yang harus memenuhi prasyarat
CHECKS = (
    ("KILL_SWITCH_ON", "Kill switch external_actions_enabled aktif (true)", "user"),
    ("HANDLER_REGISTERED", "Handler notify_owner terdaftar (setelah disetujui)", "dev"),
    ("RECIPIENTS_CONFIGURED", "Penerima terisi di allowlist (alias, bukan nomor)", "user"),
    ("ALLOWLIST_VALID", "Allowlist lolos validasi (format & channel)", "dev"),
    ("RATE_CONFIG_VALID", "Konfigurasi rate_limit valid", "dev"),
    ("TRANSPORT_ACTIVE", "Transport MCP aktif dan disetujui", "dev"),
    ("NO_EXTERNAL_WARNINGS", "Tidak ada peringatan konfigurasi eksternal", "dev"),
    ("CONFIG_VALID", "Konfigurasi berbentuk objek yang valid", "dev"),
)


def preflight(status: object) -> dict:
    st = status if isinstance(status, dict) else {}
    kill = st.get("kill_switch") if isinstance(st.get("kill_switch"), dict) else {}
    handlers = st.get("handlers") if isinstance(st.get("handlers"), dict) else {}
    transport = st.get("transport") if isinstance(st.get("transport"), dict) else {}
    diag = st.get("diagnostic") if isinstance(st.get("diagnostic"), dict) else {}
    blockers = diag.get("blockers", []) if isinstance(diag.get("blockers"), list) else []
    warnings = st.get("warnings", []) if isinstance(st.get("warnings"), list) else []
    count = st.get("recipients_configured", 0)

    valid = isinstance(status, dict)  # fail-closed: status tidak valid -> tidak ada bukti, semua FAIL
    passed = {
        "KILL_SWITCH_ON": kill.get("enabled") is True,
        "HANDLER_REGISTERED": handlers.get("notify_owner_registered") is True,
        "RECIPIENTS_CONFIGURED": isinstance(count, int) and not isinstance(count, bool) and count > 0,
        "ALLOWLIST_VALID": "ALLOWLIST_INVALID" not in blockers and not diag.get("allowlist_reasons"),
        "RATE_CONFIG_VALID": "RATE_CONFIG_INVALID" not in blockers,
        "TRANSPORT_ACTIVE": transport.get("mcp_active") is True,
        "NO_EXTERNAL_WARNINGS": not warnings,
        "CONFIG_VALID": "CONFIG_NOT_OBJECT" not in blockers,
    }
    if not valid:
        passed = {cid: False for cid in passed}

    items = [
        {"id": cid, "label": label, "actor": owner, "status": "PASS" if passed[cid] else "FAIL"}
        for cid, label, owner in CHECKS
    ]
    failed = [i["id"] for i in items if i["status"] == "FAIL"]
    return {
        "decision": "GO" if not failed else "NO_GO",
        "passed": len(items) - len(failed),
        "total": len(items),
        "failed_ids": failed,
        "items": items,
    }


def format_preflight_text(report: dict) -> str:
    lines = [f"KEPUTUSAN: {report['decision']}  ({report['passed']}/{report['total']} prasyarat terpenuhi)"]
    for i in report["items"]:
        lines.append(f"  [{i['status']}] {i['id']:<22} (pihak: {i['actor']}) {i['label']}")
    return "\n".join(lines)
