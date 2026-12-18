"""Ringkasan eksekutif gabungan (read-only) notify_owner.

Menyatukan tiga sumber dari hasil build_layers():
- health_summary: kesehatan rantai (invariant lulus/gagal/hilang)
- audit_digest (layers["digest"]): invariant audit dan isu riwayat
- handoff_snapshot (layers["snap"]): keputusan preflight, prasyarat yang belum terpenuhi, dan
  notify_owner_active

Status gabungan (prioritas dari atas):
- ATTENTION: rantai INCONSISTENT, invariant audit gagal, atau notify_owner_active True (pelanggaran).
- BLOCKED: rantai sehat tetapi keputusan NO_GO (prasyarat belum terpenuhi). Kondisi saat ini.
- READY_FOR_REVIEW: rantai sehat, keputusan GO, dan notify_owner_active False.
  Artinya siap ditinjau user. Tidak mengaktifkan apa pun.

Keluaran hanya berisi ID, angka, kode status, dan teks langkah tetap. Tanpa alias, pesan, nomor,
atau secret. Tidak memutasi masukan, tanpa jaringan, tanpa berkas.
"""

from core.consistency import layers_complete
from core.health import health_summary

HEADLINES = {
    "ATTENTION": "Perlu perhatian: ada pelanggaran integritas. Periksa sebelum apa pun.",
    "BLOCKED": "Diblokir: prasyarat belum terpenuhi. Notifikasi tidak aktif.",
    "READY_FOR_REVIEW": "Siap ditinjau user. Belum ada yang diaktifkan.",
}


def classify(health: str, decision: str, audit_ok: bool, notify_active: bool) -> str:
    if health != "HEALTHY" or not audit_ok or notify_active:
        return "ATTENTION"
    if decision == "GO":
        return "READY_FOR_REVIEW"
    return "BLOCKED"


def executive_status(layers: dict) -> dict:
    if not layers_complete(layers):
        # Gagal aman: masukan tidak lengkap tidak pernah dianggap sehat.
        return {
            "status": "ATTENTION", "headline": HEADLINES["ATTENTION"], "reason": "LAYERS_MISSING",
            "health": "UNKNOWN",
            "checks": {"passed": 0, "failed": 0, "expected": 0, "failed_ids": [], "missing_ids": []},
            "decision": "NO_GO", "audit_invariant_ok": False, "audit_issues": [],
            "notify_owner_active": False, "next_steps": [],
        }
    h = health_summary(layers)
    snap = layers.get("snap") if isinstance(layers.get("snap"), dict) else {}
    dig = layers.get("digest") if isinstance(layers.get("digest"), dict) else {}

    decision = snap.get("decision") if snap.get("decision") in ("GO", "NO_GO") else "NO_GO"
    audit_ok = dig.get("invariant_ok") is True
    notify_active = snap.get("notify_owner_active") is True
    status = classify(h["health"], decision, audit_ok, notify_active)

    next_steps = [
        {"id": b["id"], "actor": b["actor"], "next_step": b["next_step"]}
        for b in snap.get("blocking", []) if isinstance(b, dict) and "id" in b
    ]
    issues = [i for i in dig.get("issues", []) if i in ("EMPTY_HISTORY", "INVALID_DECISION", "NOTIFY_ACTIVE_FLAG_TRUE")]

    return {
        "status": status,
        "headline": HEADLINES[status],
        "reason": "",
        "health": h["health"],
        "checks": {"passed": h["passed"], "failed": h["failed"], "expected": h["checks_expected"],
                   "failed_ids": h["failed_ids"], "missing_ids": h["missing_ids"]},
        "decision": decision,
        "audit_invariant_ok": audit_ok,
        "audit_issues": issues,
        "notify_owner_active": notify_active,
        "next_steps": next_steps,
    }


def format_executive_text(e: dict) -> str:
    lines = [
        "=== RINGKASAN EKSEKUTIF notify_owner (read-only) ===",
        f"STATUS    : {e['status']}",
        f"          {e['headline']}",
        f"Kesehatan : {e['health']} ({e['checks']['passed']}/{e['checks']['expected']} invariant lulus)",
        f"Keputusan : {e['decision']}",
        f"Audit     : invariant {'OK' if e['audit_invariant_ok'] else 'PELANGGARAN'}"
        f" | isu: {', '.join(e['audit_issues']) or '-'}",
        f"notify_owner aktif: {e['notify_owner_active']}",
    ]
    if e.get("reason"):
        lines.append(f"Alasan    : {e['reason']}")
    if e["checks"]["failed_ids"]:
        lines.append(f"Invariant gagal  : {', '.join(e['checks']['failed_ids'])}")
    if e["next_steps"]:
        lines.append("Langkah berikutnya:")
        for s in e["next_steps"]:
            lines.append(f"  - {s['id']} [{s['actor']}] {s['next_step']}")
    return "\n".join(lines)
