"""Rekapitulasi pra-aktivasi (handoff snapshot) notify_owner. Baca murni.

Merangkum hasil preflight(status), system_status, dan diagnostic_report secara aman:
- Tanpa alias penerima, isi pesan, nomor telepon, atau secret.
- Semua nilai dibatasi daftar izin: ID checklist, kode peringatan, verdict, dan langkah berikutnya
  berupa teks tetap per ID.
- notify_owner_active SELALU False. Kode ini tidak memiliki jalur pengiriman aktif, dan modul ini
  tidak mengaktifkan apa pun. Keputusan GO pada preflight hanya berarti prasyarat terpenuhi.
- Tidak membaca berkas, tidak melakukan jaringan atau MCP, tidak mengubah masukan.
"""

from core.preflight import CHECKS, preflight

KNOWN_WARNINGS = frozenset({"EXTERNAL_HANDLER_WITH_KILL_SWITCH_OFF", "EXTERNAL_HANDLER_WITHOUT_TRANSPORT"})

NEXT_STEPS = {
    "KILL_SWITCH_ON": "User: nyalakan kill switch hanya setelah handler diuji dan disetujui.",
    "HANDLER_REGISTERED": "Dev: buat handler notify_owner (dry-run dulu), daftarkan setelah persetujuan user.",
    "RECIPIENTS_CONFIGURED": "User: isi allowlist dengan alias, dan siapkan CORTEX_OWNER_NUMBER di User env sendiri.",
    "ALLOWLIST_VALID": "Dev: perbaiki format allowlist sesuai pesan validasi.",
    "RATE_CONFIG_VALID": "Dev: periksa rate_limit (angka positif).",
    "TRANSPORT_ACTIVE": "Dev: integrasi MCP belum aktif. Butuh persetujuan user sebelum diaktifkan.",
    "NO_EXTERNAL_WARNINGS": "Dev: selesaikan peringatan handler eksternal (lihat warnings).",
    "CONFIG_VALID": "Dev: perbaiki bentuk konfigurasi (harus objek JSON).",
}
ACTOR_BY_ID = {cid: owner for cid, _, owner in CHECKS}


def handoff_snapshot(status: object) -> dict:
    st = status if isinstance(status, dict) else {}
    pre = preflight(st)
    diag = st.get("diagnostic") if isinstance(st.get("diagnostic"), dict) else {}
    handlers = st.get("handlers") if isinstance(st.get("handlers"), dict) else {}
    count = st.get("recipients_configured", 0)
    count = count if isinstance(count, int) and not isinstance(count, bool) and count >= 0 else 0

    blocking = [
        {"id": i["id"], "actor": ACTOR_BY_ID.get(i["id"], "dev"), "next_step": NEXT_STEPS.get(i["id"], "")}
        for i in pre["items"] if i["status"] == "FAIL"
    ]
    warnings = [w for w in st.get("warnings", []) if isinstance(w, str) and w in KNOWN_WARNINGS] \
        if isinstance(st.get("warnings"), list) else []

    return {
        "decision": pre["decision"],
        "preflight": {"passed": pre["passed"], "total": pre["total"]},
        "blocking": blocking,
        "overall": st.get("overall") if st.get("overall") in ("READY", "NOT_READY") else "NOT_READY",
        "diagnostic_verdict": diag.get("verdict") if diag.get("verdict") in ("READY", "NOT_READY") else "NOT_READY",
        "kill_switch_enabled": (st.get("kill_switch") or {}).get("enabled") is True
        if isinstance(st.get("kill_switch"), dict) else False,
        "recipients_configured": count,
        "handlers": {
            "internal_count": len(handlers.get("internal", [])) if isinstance(handlers.get("internal"), list) else 0,
            "external_count": len(handlers.get("external", [])) if isinstance(handlers.get("external"), list) else 0,
            "notify_owner_registered": handlers.get("notify_owner_registered") is True,
        },
        "transport": "QUEUED_ONLY",
        "warnings": list(dict.fromkeys(warnings)),
        "notify_owner_active": False,  # tetap False: tidak ada jalur pengiriman aktif di kode ini
    }


def format_handoff_text(snap: dict) -> str:
    lines = [
        "=== REKAP PRA-AKTIVASI notify_owner ===",
        f"Keputusan preflight : {snap['decision']} ({snap['preflight']['passed']}/{snap['preflight']['total']} prasyarat)",
        f"Verdict diagnostik  : {snap['diagnostic_verdict']}",
        f"Kill switch aktif   : {'ya' if snap['kill_switch_enabled'] else 'tidak'}",
        f"Jumlah penerima     : {snap['recipients_configured']}",
        f"Handler internal    : {snap['handlers']['internal_count']} | eksternal: {snap['handlers']['external_count']}"
        f" | notify_owner terdaftar: {snap['handlers']['notify_owner_registered']}",
        f"Transport           : {snap['transport']}",
        f"notify_owner aktif  : {snap['notify_owner_active']}",
        f"Peringatan          : {', '.join(snap['warnings']) or '-'}",
        "Prasyarat yang belum terpenuhi:",
    ]
    if not snap["blocking"]:
        lines.append("  (tidak ada)")
    for b in snap["blocking"]:
        lines.append(f"  - {b['id']} [{b['actor']}] {b['next_step']}")
    return "\n".join(lines)
