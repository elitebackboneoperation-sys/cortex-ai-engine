"""Validasi skema & kontrak antar-lapisan (contract guard). Baca murni, fail-closed.

Memeriksa keluaran modul terhadap SPECS: setiap field wajib ada, bertipe benar, dan (bila
ditentukan) nilainya termasuk himpunan yang diizinkan. Bool tidak dianggap int, dan int
tidak dianggap bool. Masukan bukan objek -> NOT_OBJECT.

Hasil hanya berupa nama field dan KODE pelanggaran. Nilai field tidak pernah dikembalikan.
Tidak mengubah masukan, tanpa jaringan, tanpa berkas.
"""

GATE_VALUES = {"FAIL", "HOLD", "PASS_TO_REVIEW"}

# nama_kontrak: {field: ((tipe,...), himpunan_nilai_diizinkan_atau_None)}
SPECS = {
    "integration": {
        "verdict": ((str,), {"INVARIANTS_OK", "INVARIANTS_FAILED"}),
        "checks": ((list,), None),
        "failed_ids": ((list,), None),
        "passed": ((int,), None),
        "total": ((int,), None),
        "prerequisites_pending": ((list,), None),
        "ready_for_activation": ((bool,), {False}),
        "activation_allowed": ((bool,), {False}),
    },
    "gate": {
        "gate": ((str,), GATE_VALUES),
        "reason": ((str,), None),
        "activation_allowed": ((bool,), {False}),
        "mismatches": ((list,), None),
    },
    "walkthrough": {
        "gate": ((str,), GATE_VALUES),
        "activation_allowed": ((bool,), {False}),
        "steps": ((list,), None),
        "prerequisites_failed": ((list,), None),
    },
    "preflight": {
        "decision": ((str,), {"GO", "NO_GO"}),
        "passed": ((int,), None),
        "total": ((int,), None),
        "failed_ids": ((list,), None),
        "items": ((list,), None),
    },
    "diagnostic": {
        "verdict": ((str,), {"READY", "NOT_READY"}),
        "blockers": ((list,), None),
        "kill_switch_enabled": ((bool,), None),
    },
    "status": {
        "overall": ((str,), None),
        "transport": ((dict,), None),
        "handlers": ((dict,), None),
    },
}


def _type_ok(value: object, types: tuple) -> bool:
    if isinstance(value, bool) and bool not in types:
        return False
    return isinstance(value, types)


def _value_ok(value: object, allowed: set) -> bool:
    return any(type(value) is type(a) and value == a for a in allowed)


def validate_contract(obj: object, name: str) -> dict:
    spec = SPECS.get(name)
    if spec is None:
        return {"name": str(name), "ok": False, "violations": [["*", "SPEC_UNKNOWN"]]}
    if not isinstance(obj, dict):
        return {"name": name, "ok": False, "violations": [["*", "NOT_OBJECT"]]}
    violations = []
    for field, (types, allowed) in spec.items():
        if field not in obj:
            violations.append([field, "MISSING"])
            continue
        value = obj[field]
        if not _type_ok(value, types):
            violations.append([field, "WRONG_TYPE"])
        elif allowed is not None and not _value_ok(value, allowed):
            violations.append([field, "VALUE_NOT_ALLOWED"])
    return {"name": name, "ok": not violations, "violations": violations}


def validate_all(pairs: list) -> dict:
    """pairs: daftar (objek, nama_kontrak)."""
    results = [validate_contract(obj, name) for obj, name in (pairs if isinstance(pairs, list) else [])]
    failed = [r["name"] for r in results if not r["ok"]]
    return {"ok": bool(results) and not failed, "failed": failed, "results": results}
