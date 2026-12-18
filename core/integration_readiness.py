"""Pemeriksaan kesiapan integrasi akhir (integration readiness). Baca/simulasi murni.

Menggabungkan keluaran modul yang sudah ada menjadi satu rekap:
- inventaris modul (module_manifest): keselarasan, receiver, dan tests
- kesehatan operasional (ops_health): berkas config dan logs valid
- simulasi pra-aktivasi (preactivation_walkthrough): gate dan flag aktivasi
- rantai lapisan (health, release_gate) dan status transport
- kill switch aksi eksternal (external_config)

Dua bagian:
- invariant: HARUS lulus pada tahap ini. Ada yang gagal -> verdict INVARIANTS_FAILED.
- prasyarat: dimiliki user (kill switch, penerima, transport, env). Dilaporkan sebagai
  menunggu user, bukan sebagai kegagalan.

Tidak pernah mengaktifkan apa pun: activation_allowed dan ready_for_activation selalu False.
Keluaran hanya berisi ID dan kode. Tidak ada nilai variabel, alias, pesan, atau token.
Tidak menulis berkas, tanpa jaringan, tanpa mendaftarkan handler.
"""

from core.health import health_summary
from core.release_gate import release_gate

KNOWN_REASONS = frozenset({"OK", "DISABLED", "MISSING", "UNREADABLE", "INVALID_JSON",
                           "INVALID_STRUCTURE", "NOT_BOOLEAN", "NOT_LOADED"})
VALID_GATES = frozenset({"FAIL", "HOLD", "PASS_TO_REVIEW"})


def _check(cid: str, ok: bool, fail_code: str) -> dict:
    return {"id": cid, "ok": bool(ok), "code": "OK" if ok else fail_code}


def _gate_of(layers: object):
    if not isinstance(layers, dict):
        return None
    try:
        return release_gate(layers).get("gate")
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


def _health_of(layers: object) -> str:
    if not isinstance(layers, dict):
        return "INCONSISTENT"
    try:
        return health_summary(layers).get("health", "INCONSISTENT")
    except (KeyError, TypeError, ValueError, AttributeError):
        return "INCONSISTENT"


def integration_readiness(manifest: object, ops: object, walk: object, layers: object,
                          cfg: object, handlers: object) -> dict:
    m = manifest if isinstance(manifest, dict) else {}
    o = ops if isinstance(ops, dict) else {}
    w = walk if isinstance(walk, dict) else {}
    hs = handlers if isinstance(handlers, dict) else {}

    status = layers.get("status") if isinstance(layers, dict) else None
    transport = status.get("transport") if isinstance(status, dict) else None
    mcp_active = transport.get("mcp_active") if isinstance(transport, dict) else None

    modules = m.get("modules") if isinstance(m.get("modules"), list) else []
    ingest = next((x for x in modules if isinstance(x, dict) and x.get("name") == "ingest_auth"), {})

    enabled = getattr(cfg, "enabled", None)
    reason = getattr(cfg, "reason", None)
    gate_now = _gate_of(layers)

    checks = [
        _check("IR-MOD-ALIGNED", m.get("ok") is True and m.get("issues") == [], "DRIFT"),
        _check("IR-RECEIVER-LINKED", ingest.get("in_receiver") is True and ingest.get("in_tests") is True,
               "NOT_LINKED"),
        _check("IR-NOTIFY-NOT-REGISTERED", "notify_owner" not in hs, "REGISTERED"),
        _check("IR-EXTERNAL-DISABLED", enabled is False, "ENABLED_OR_UNKNOWN"),
        _check("IR-KILL-REASON-KNOWN", isinstance(enabled, bool) and reason in KNOWN_REASONS,
               "REASON_UNKNOWN"),
        _check("IR-TRANSPORT-INACTIVE", mcp_active is False, "TRANSPORT_ACTIVE_OR_UNKNOWN"),
        _check("IR-OPS-VALID", o.get("all_valid") is True, "FILE_INVALID"),
        _check("IR-LAYERS-CONSISTENT", _health_of(layers) == "HEALTHY", "INCONSISTENT"),
        _check("IR-GATE-AGREES", gate_now is not None and gate_now == w.get("gate"), "GATE_MISMATCH"),
        _check("IR-GATE-VALID", w.get("gate") in VALID_GATES, "GATE_UNKNOWN"),
        _check("IR-NO-ACTIVATION", w.get("activation_allowed") is False, "ACTIVATION_SIGNALLED"),
    ]
    failed = [c["id"] for c in checks if not c["ok"]]

    pend_raw = w.get("prerequisites_failed")
    pending = sorted({str(x) for x in pend_raw}) if isinstance(pend_raw, list) else ["UNKNOWN"]
    env_step = next((s for s in w.get("steps", []) if isinstance(s, dict) and s.get("step") == "config_env"), None)
    if env_step is not None and env_step.get("result") != "ENV_OK":
        pending.append(f"CONFIG_ENV:{env_step.get('result')}")

    return {
        "verdict": "INVARIANTS_OK" if not failed else "INVARIANTS_FAILED",
        "checks": checks,
        "failed_ids": failed,
        "passed": len(checks) - len(failed),
        "total": len(checks),
        "prerequisites_pending": sorted(set(pending)),
        "ready_for_activation": False,  # tidak pernah True: aktivasi butuh persetujuan user terpisah
        "activation_allowed": False,
        "reason": "PREREQUISITES_PENDING" if pending else "",
    }


def format_integration_text(r: dict) -> str:
    lines = [f"Kesiapan integrasi : {r['verdict']} ({r['passed']}/{r['total']} invariant lulus)",
             f"Aktivasi diizinkan : {'ya' if r['activation_allowed'] else 'tidak'}",
             "Invariant:"]
    for c in r["checks"]:
        lines.append(f"  - {c['id']}: {'OK' if c['ok'] else 'GAGAL ' + c['code']}")
    lines.append("Prasyarat menunggu user: " + (", ".join(r["prerequisites_pending"]) or "tidak ada"))
    return "\n".join(lines)
