"""Ringkasan audit akhir gerbang rilis (release gate audit). Baca murni.

Memverifikasi hasil release_gate dan format_gate_text:
- nilai gate sah (FAIL, HOLD, atau PASS_TO_REVIEW)
- gate cocok dengan status eksekutif (pemetaan GATE_BY_STATUS), kecuali FAIL karena sumber tidak cocok
- tidak ada ketidakcocokan tersembunyi: FAIL karena SOURCE_MISMATCH harus mencantumkan mismatches
- activation_allowed selalu False
- teks gerbang konsisten dengan nilai gate dan memuat "Aktivasi diizinkan: False"
- keluaran teks tidak memuat pola sensitif (nomor telepon, token, password, isi kunci)

gate_audit(layers, gate=None): bila gate tidak diberikan, dihitung dari layers. Parameter gate
memungkinkan pemeriksaan hasil yang disuntikkan (uji kerusakan terarah).

Tidak memutasi masukan, tanpa jaringan, tanpa berkas, tidak mengaktifkan apa pun.
"""

import re

from core.consistency import layers_complete
from core.executive_status import executive_status
from core.release_gate import GATE_BY_STATUS, format_gate_text, release_gate

VALID_GATES = ("FAIL", "HOLD", "PASS_TO_REVIEW")
SENSITIVE = re.compile(r"token|password|BEGIN |\b0\d{8,13}\b|\d{4}-\d{4}-\d{4}", re.IGNORECASE)


def gate_audit(layers: object, gate: object = None) -> dict:
    if gate is None:
        g = release_gate(layers)
    else:
        g = gate if isinstance(gate, dict) else {}
    try:
        text = format_gate_text(g) if isinstance(g, dict) else ""
    except (KeyError, TypeError, ValueError):
        text = ""  # gerbang tidak lengkap: teks kosong sehingga pemeriksaan TEXT_* gagal

    expected_from_layers = None
    if layers_complete(layers):
        ex = executive_status(layers)
        expected_from_layers = GATE_BY_STATUS.get(ex["status"])

    checks = []

    def add(cid: str, ok: bool) -> None:
        checks.append({"id": cid, "ok": bool(ok)})

    gv = g.get("gate")
    add("GATE_VALUE_VALID", gv in VALID_GATES)

    if g.get("reason") == "LAYERS_MISSING":
        add("GATE_MATCHES_EXECUTIVE", gv == "FAIL")
    elif g.get("reason") == "SOURCE_MISMATCH":
        add("GATE_MATCHES_EXECUTIVE", gv == "FAIL" and bool(g.get("mismatches")))
    else:
        add("GATE_MATCHES_EXECUTIVE", expected_from_layers is not None and gv == expected_from_layers)

    add("MISMATCH_RECORDED_WHEN_FAIL",
        not (g.get("reason") == "SOURCE_MISMATCH") or bool(g.get("mismatches")))
    add("ACTIVATION_FALSE", g.get("activation_allowed") is False)
    add("TEXT_MATCHES_GATE", f"GATE              : {gv}" in text)
    add("TEXT_ACTIVATION_FALSE", "Aktivasi diizinkan: False" in text)
    add("OUTPUT_NO_SENSITIVE", not SENSITIVE.search(text))

    failed = [c["id"] for c in checks if not c["ok"]]
    return {"audit_ok": not failed, "gate": gv, "checks": checks, "failed": failed,
            "activation_allowed": g.get("activation_allowed") is True}


def format_gate_audit_text(a: dict) -> str:
    lines = [
        "=== AUDIT GERBANG RILIS notify_owner ===",
        f"Hasil audit      : {'LULUS' if a['audit_ok'] else 'GAGAL'} ({len(a['checks']) - len(a['failed'])}/{len(a['checks'])} pemeriksaan)",
        f"Gate             : {a['gate']}",
        f"Aktivasi diizinkan: {a['activation_allowed']}",
        f"Pemeriksaan gagal: {', '.join(a['failed']) or '-'}",
    ]
    return "\n".join(lines)
