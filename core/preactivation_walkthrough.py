"""Simulasi alur kesiapan pra-aktivasi (dry-run walkthrough). Baca/simulasi murni.

Menggabungkan config_env_check, notify_readiness (lewat build_layers), system_status, preflight,
release_gate, dan gate_audit untuk satu kondisi. Setiap langkah hanya menampilkan KODE hasil
(tanpa alias, pesan, nomor, atau nilai variabel).

Skenario sintetis disediakan untuk memperlihatkan perilaku gerbang di berbagai kondisi. Semua
skenario memakai handler dan kill switch dalam memori; tidak ada yang didaftarkan ke HANDLERS.
Karena TRANSPORT belum aktif, tidak ada skenario yang boleh mencapai PASS_TO_REVIEW.
"""

from core.config_env_check import check_config_env
from core.consistency import build_layers
from core.gate_audit import gate_audit
from core.release_gate import release_gate


def walkthrough(config: object, cfg: object, ledger: object, now: object, handlers: dict,
                environ: object = None, sample: object = None, label: str = "saat-ini") -> dict:
    env = check_config_env(config, environ)
    handlers = handlers if isinstance(handlers, dict) else {}  # fail-closed: tanpa handler
    layers = build_layers(config, cfg, ledger, now, handlers, sample)
    gate = release_gate(layers)
    audit = gate_audit(layers)
    steps = [
        {"step": "config_env", "result": env["verdict"]},
        {"step": "readiness", "result": layers["readiness"].get("verdict")},
        {"step": "system_status", "result": layers["status"].get("overall")},
        {"step": "preflight", "result": layers["pre"].get("decision")},
        {"step": "release_gate", "result": gate["gate"]},
        {"step": "gate_audit", "result": "LULUS" if audit["audit_ok"] else "GAGAL"},
    ]
    return {
        "scenario": label,
        "steps": steps,
        "gate": gate["gate"],
        "activation_allowed": False,
        "prerequisites_failed": list(layers["pre"].get("failed_ids", [])),
    }


def scenarios(config: dict, cfg_off: object, cfg_on: object, ledger_factory, now: object,
              env_name: str, env_value: str, sample: object) -> list:
    """Skenario sintetis. env_value hanya dipakai di memori untuk uji keberadaan; tidak dikembalikan."""
    internal = {"record_internal_notice": lambda en: None}
    with_ext = dict(internal, notify_owner=lambda en: None)
    env_set = {env_name: env_value}
    return [
        walkthrough(config, cfg_off, ledger_factory(), now, internal, {}, sample, "saat-ini"),
        walkthrough(config, cfg_off, ledger_factory(), now, internal, env_set, sample, "env-terisi"),
        walkthrough(config, cfg_off, ledger_factory(), now, with_ext, env_set, sample, "handler-terdaftar-kill-off"),
        walkthrough(config, cfg_on, ledger_factory(), now, with_ext, env_set, sample, "kill-on-handler-tanpa-mcp"),
        walkthrough(config, cfg_on, ledger_factory(), now, internal, env_set, sample, "kill-on-tanpa-handler"),
    ]
