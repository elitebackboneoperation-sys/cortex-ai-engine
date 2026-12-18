"""Pemeriksaan konsistensi & integritas lintas-lapisan notify_owner. Baca/simulasi murni.

Dua fungsi:
- build_layers(...): menjalankan rantai sekali (readiness -> diagnostic -> system_status ->
  preflight, handoff, audit_digest) dan menambahkan perhitungan independen dari config dan registri.
- verify_chain(layers): memeriksa setiap invariant antar-lapisan. Hanya membaca masukan.

Invariant yang diperiksa bersifat silang: setiap nilai dibandingkan dengan perhitungan independen
dari config atau registri, bukan dengan lapisan yang sama.

Tidak menulis berkas, tidak membuka jaringan, tidak mengubah masukan, tidak mendaftarkan handler.
Hasil memuat ID pemeriksaan dan status saja, tanpa alias, pesan, nomor, atau secret.
"""

from datetime import datetime

from core.audit_digest import append_snapshot, digest
from core.external_config import ExternalConfig
from core.handoff import handoff_snapshot
from core.notify_diagnostics import diagnostic_report
from core.notify_limits import NotifyLedger, parse_rate_config
from core.notify_readiness import readiness_summary
from core.preflight import preflight
from core.recipient_allowlist import validate_recipients
from core.system_status import system_status


def build_layers(config: object, cfg: ExternalConfig, ledger: NotifyLedger, now: datetime,
                 handlers: dict, sample: object = None) -> dict:
    readiness = readiness_summary(config, cfg, ledger, now, sample)
    diag = diagnostic_report(readiness)
    status = system_status(diag, handlers)
    pre = preflight(status)
    snap = handoff_snapshot(status)
    dig = digest(append_snapshot([], snap))
    cfg_dict = config if isinstance(config, dict) else {}
    independent = {
        "kill_enabled": cfg.enabled is True,
        "allowlist_ok": validate_recipients(cfg_dict).ok if isinstance(config, dict) else False,
        "rate_ok": parse_rate_config(config) is not None,
        "notify_registered": "notify_owner" in handlers,
        "mcp_active": False,  # tidak ada transport aktif di kode ini
        "recipients": len(cfg_dict.get("recipients")) if isinstance(cfg_dict.get("recipients"), list) else 0,
    }
    return {"readiness": readiness, "diag": diag, "status": status, "pre": pre, "snap": snap,
            "digest": dig, "independent": independent, "sample": sample}


def _item(pre: dict, cid: str) -> str:
    return next((i["status"] for i in pre.get("items", []) if i.get("id") == cid), "MISSING")


REQUIRED_LAYERS = ("readiness", "diag", "status", "pre", "snap", "digest", "independent")


def layers_complete(layers: object) -> bool:
    """True hanya jika masukan dict dan setiap lapisan wajib ada sebagai dict."""
    return isinstance(layers, dict) and all(isinstance(layers.get(k), dict) for k in REQUIRED_LAYERS)


def _invalid() -> dict:
    return {"ok": False, "checks": [], "failed": ["LAYERS_INVALID"], "total": 0}


def verify_chain(layers: dict) -> dict:
    """Fail-safe: lapisan tidak lengkap/bertipe salah, atau exception tak terduga -> LAYERS_INVALID, tanpa crash."""
    if not layers_complete(layers):
        return _invalid()
    try:
        return _verify(layers)
    except (KeyError, TypeError, AttributeError, ValueError):
        return _invalid()


def _verify(layers: dict) -> dict:
    L = layers
    diag, status, pre, snap, dig, ind, rd = (L["diag"], L["status"], L["pre"], L["snap"],
                                             L["digest"], L["independent"], L["readiness"])
    blockers = set(diag.get("blockers", []))
    checks = []

    def add(cid: str, ok: bool) -> None:
        checks.append({"id": cid, "ok": bool(ok)})

    add("KILL_SWITCH_CONSISTENT",
        ind["kill_enabled"] == diag.get("kill_switch_enabled") == status["kill_switch"]["enabled"]
        == snap.get("kill_switch_enabled") == (_item(pre, "KILL_SWITCH_ON") == "PASS"))
    add("RECIPIENTS_CONSISTENT",
        ind["recipients"] == rd.get("recipients_configured") == diag.get("recipients_configured")
        == status.get("recipients_configured") == snap.get("recipients_configured"))
    add("ALLOWLIST_CONSISTENT",
        ind["allowlist_ok"] == ("ALLOWLIST_INVALID" not in blockers) == (_item(pre, "ALLOWLIST_VALID") == "PASS"))
    add("RATE_CONFIG_CONSISTENT",
        ind["rate_ok"] == ("RATE_CONFIG_INVALID" not in blockers) == (_item(pre, "RATE_CONFIG_VALID") == "PASS"))
    add("HANDLER_CONSISTENT",
        ind["notify_registered"] == status["handlers"]["notify_owner_registered"]
        == snap["handlers"]["notify_owner_registered"] == (_item(pre, "HANDLER_REGISTERED") == "PASS")
        == digest_latest(dig).get("notify_owner_registered"))
    transport_blocked = "TRANSPORT_NOT_ACTIVE" in blockers
    add("TRANSPORT_CONSISTENT",
        ind["mcp_active"] == status["transport"]["mcp_active"]
        and (ind["mcp_active"] is False) == transport_blocked
        and (_item(pre, "TRANSPORT_ACTIVE") == "FAIL") == transport_blocked)
    add("VERDICT_CONSISTENT",
        diag.get("verdict") == status.get("overall") == snap.get("overall") == snap.get("diagnostic_verdict"))
    add("DECISION_CONSISTENT",
        pre.get("decision") == snap.get("decision") == digest_latest(dig).get("decision")
        and (pre.get("decision") == "GO") == (not pre.get("failed_ids")))
    add("BLOCKERS_MATCH_PREFLIGHT",
        set(snap_blocking_ids(snap)) == set(pre.get("failed_ids", [])))
    add("NOTIFY_ACTIVE_FALSE_EVERYWHERE",
        snap.get("notify_owner_active") is False and digest_latest(dig).get("notify_owner_active") is False
        and dig.get("invariant_ok") is True)
    add("WARNINGS_CONSISTENT",
        set(snap.get("warnings", [])) == set(status.get("warnings", [])))
    sample = rd.get("sample")
    if sample is not None:
        queued = sample.get("status") == "QUEUED_FOR_MCP_DISPATCH"
        add("SAMPLE_NEVER_SENT", sample.get("sent") is False and sample.get("dry_run") is True)
        add("SAMPLE_QUEUED_ONLY_WITH_KILL_SWITCH",
            (not queued) or ind["kill_enabled"] is True)
    failed = [c["id"] for c in checks if not c["ok"]]
    return {"ok": not failed, "checks": checks, "failed": failed, "total": len(checks)}


def digest_latest(dig: dict) -> dict:
    return dig.get("latest") or {}


def snap_blocking_ids(snap: dict) -> list:
    return [b["id"] for b in snap.get("blocking", []) if isinstance(b, dict) and "id" in b]
