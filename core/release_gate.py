"""Gerbang status akhir (release gate / snapshot) notify_owner. Baca murni.

Menyatukan executive_status, health_summary, audit_digest, dan preflight.

Gate:
- FAIL           : integritas gagal (lapisan tidak lengkap, rantai tidak sehat, audit gagal,
                   notify_owner_active True, atau sumber saling bertentangan).
- HOLD           : rantai sehat, tetapi prasyarat belum terpenuhi (keputusan NO_GO). Kondisi saat ini.
- PASS_TO_REVIEW : rantai sehat, prasyarat terpenuhi. Hanya siap ditinjau user.

Gate TIDAK PERNAH mengaktifkan apa pun. activation_allowed selalu False. Keputusan pengaktifan
tetap milik user, dengan persetujuan eksplisit, di luar kode ini.

Keluaran hanya berisi kode, ID, dan angka. Tanpa alias, pesan, nomor, atau secret.
Tidak memutasi masukan, tanpa jaringan, tanpa berkas.
"""

from core.consistency import layers_complete
from core.executive_status import executive_status
from core.health import health_summary
from core.preflight import preflight

GATE_BY_STATUS = {"ATTENTION": "FAIL", "BLOCKED": "HOLD", "READY_FOR_REVIEW": "PASS_TO_REVIEW"}


def release_gate(layers: object) -> dict:
    if not layers_complete(layers):
        return {
            "gate": "FAIL", "reason": "LAYERS_MISSING", "activation_allowed": False,
            "executive_status": None, "health": None, "audit_invariant_ok": False,
            "preflight_decision": None, "mismatches": [],
        }

    ex = executive_status(layers)
    h = health_summary(layers)
    recalculated = preflight(layers["status"])
    stored_decision = layers["pre"].get("decision")

    mismatches = []
    if recalculated.get("decision") != stored_decision:
        mismatches.append("PREFLIGHT_MISMATCH")
    if ex["decision"] != stored_decision:
        mismatches.append("DECISION_MISMATCH")

    if mismatches:
        gate, reason = "FAIL", "SOURCE_MISMATCH"
    else:
        gate, reason = GATE_BY_STATUS[ex["status"]], ""

    return {
        "gate": gate,
        "reason": reason,
        "activation_allowed": False,  # tidak pernah True di kode ini
        "executive_status": ex["status"],
        "health": h["health"],
        "audit_invariant_ok": ex["audit_invariant_ok"],
        "preflight_decision": stored_decision if stored_decision in ("GO", "NO_GO") else "UNKNOWN",
        "mismatches": mismatches,
    }


def format_gate_text(g: dict) -> str:
    lines = [
        "=== GERBANG STATUS AKHIR notify_owner (read-only) ===",
        f"GATE              : {g['gate']}",
        f"Alasan            : {g['reason'] or '-'}",
        f"Status eksekutif  : {g['executive_status'] or '-'}",
        f"Kesehatan rantai  : {g['health'] or '-'}",
        f"Audit invariant   : {'OK' if g['audit_invariant_ok'] else 'PELANGGARAN/TIDAK DIKETAHUI'}",
        f"Keputusan preflight: {g['preflight_decision'] or '-'}",
        f"Ketidakcocokan    : {', '.join(g['mismatches']) or '-'}",
        f"Aktivasi diizinkan: {g['activation_allowed']} (keputusan milik user)",
    ]
    return "\n".join(lines)
