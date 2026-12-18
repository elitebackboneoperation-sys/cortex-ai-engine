"""Rekapitulasi kesehatan rantai (consistency & health summary). Baca murni.

Berbasis hasil build_layers() dan verify_chain(). Melaporkan berapa invariant yang lulus dan gagal.

Jumlah invariant yang diharapkan:
- 11 invariant tetap (kill switch, penerima, allowlist, rate, handler, transport, verdict,
  keputusan, blocker, notify_owner_active, peringatan).
- 2 invariant sampel, hanya jika layers['readiness']['sample'] ada.
Jika ada invariant yang diharapkan tetapi tidak muncul di hasil, status menjadi INCONSISTENT
(MISSING_CHECKS), bukan diam-diam dianggap lulus.

Keluaran hanya berisi ID invariant, angka, dan verdict. Tanpa alias, pesan, nomor, atau secret.
Tidak memutasi masukan, tanpa jaringan, tanpa berkas.
"""

from core.consistency import layers_complete, verify_chain

FIXED_CHECKS = (
    "KILL_SWITCH_CONSISTENT", "RECIPIENTS_CONSISTENT", "ALLOWLIST_CONSISTENT", "RATE_CONFIG_CONSISTENT",
    "HANDLER_CONSISTENT", "TRANSPORT_CONSISTENT", "VERDICT_CONSISTENT", "DECISION_CONSISTENT",
    "BLOCKERS_MATCH_PREFLIGHT", "NOTIFY_ACTIVE_FALSE_EVERYWHERE", "WARNINGS_CONSISTENT",
)
SAMPLE_CHECKS = ("SAMPLE_NEVER_SENT", "SAMPLE_QUEUED_ONLY_WITH_KILL_SWITCH")


def expected_checks(layers: dict) -> tuple:
    sample = (layers.get("readiness") or {}).get("sample")
    return FIXED_CHECKS + (SAMPLE_CHECKS if sample is not None else ())


def _unverifiable(reason: str) -> dict:
    """Rantai tidak dapat diverifikasi: tidak sehat, semua invariant dianggap hilang (bukan lulus)."""
    return {
        "health": "INCONSISTENT",
        "reason": reason,
        "checks_expected": len(FIXED_CHECKS),
        "checks_run": 0,
        "passed": 0,
        "failed": 0,
        "failed_ids": [],
        "missing_ids": list(FIXED_CHECKS),
        "readiness_decision": "UNKNOWN",
    }


def health_summary(layers: dict) -> dict:
    if not layers_complete(layers):
        return _unverifiable("LAYERS_MISSING")
    res = verify_chain(layers)
    if "LAYERS_INVALID" in res["failed"]:
        return _unverifiable("LAYERS_INVALID")
    expected = expected_checks(layers)
    actual_ids = [c["id"] for c in res["checks"]]
    missing = [cid for cid in expected if cid not in actual_ids]
    failed = res["failed"]
    passed = sum(1 for c in res["checks"] if c["ok"])

    health = "HEALTHY" if not missing and not failed else "INCONSISTENT"

    pre = layers.get("pre") or {}
    return {
        "health": health,
        "reason": "",
        "checks_expected": len(expected),
        "checks_run": len(actual_ids),
        "passed": passed,
        "failed": len(failed),
        "failed_ids": list(failed),
        "missing_ids": missing,
        "readiness_decision": pre.get("decision") if pre.get("decision") in ("GO", "NO_GO") else "UNKNOWN",
    }


def format_health_text(h: dict) -> str:
    lines = [
        "=== KESEHATAN RANTAI notify_owner ===",
        f"Status kesehatan : {h['health']}",
        f"Invariant        : {h['passed']} lulus / {h['failed']} gagal dari {h['checks_expected']} yang diharapkan",
        f"Keputusan        : {h['readiness_decision']}",
        f"Gagal            : {', '.join(h['failed_ids']) or '-'}",
        f"Hilang           : {', '.join(h['missing_ids']) or '-'}",
    ]
    return "\n".join(lines)
