"""Ringkasan pemisahan pihak: prasyarat keputusan user vs item teknis dev. Baca murni.

Dibangun dari preflight (kunci "actor" per item) dan integration_readiness (prasyarat menunggu).
- user : keputusan & konfigurasi milik user (kill switch, penerima, env nomor owner, trigger boot)
- dev  : pekerjaan teknis (handler, transport, validasi allowlist/rate, konfigurasi)

Hanya memetakan status. Tidak mengubah keputusan, tidak mengaktifkan apa pun.
activation_allowed selalu False. Keluaran hanya ID, pihak, dan status.
"""

ACTORS = ("user", "dev")
BOOT_ID = "TRIGGER_BOOT"
ENV_ID = "ENV_OWNER_NUMBER"


def summarize(pre: object, integration: object, boot_trigger_decided: bool = False) -> dict:
    codes = []
    items = pre.get("items") if isinstance(pre, dict) else None
    if not isinstance(items, list) or not items:
        items = []
        codes.append("PREFLIGHT_INVALID")  # fail-closed: preflight kosong/tidak valid tidak dianggap terpisah

    user, dev = [], []
    for it in items:
        if not isinstance(it, dict) or it.get("actor") not in ACTORS:
            codes.append("ACTOR_UNKNOWN")
            continue
        row = {"id": str(it.get("id")), "status": str(it.get("status"))}
        (user if it["actor"] == "user" else dev).append(row)

    # Fail-closed: integrasi tidak terbaca -> status env dianggap terbuka.
    pending = integration.get("prerequisites_pending") if isinstance(integration, dict) else None
    if not isinstance(pending, list):
        pending = []
        codes.append("INTEGRATION_INVALID")
    env_open = "INTEGRATION_INVALID" in codes or any(
        isinstance(p, str) and p.startswith("CONFIG_ENV:") for p in pending)
    user.append({"id": ENV_ID, "status": "PENDING" if env_open else "PASS"})
    user.append({"id": BOOT_ID, "status": "PASS" if boot_trigger_decided is True else "PENDING"})

    ids_user = {r["id"] for r in user}
    ids_dev = {r["id"] for r in dev}
    if ids_user & ids_dev:
        codes.append("ACTOR_OVERLAP")

    user_open = sum(1 for r in user if r["status"] != "PASS")
    dev_open = sum(1 for r in dev if r["status"] != "PASS")
    return {
        "user": user,
        "dev": dev,
        "user_open": user_open,
        "dev_open": dev_open,
        "codes": sorted(set(codes)),
        "separated": not codes,
        "decision_owner": "user",
        "activation_allowed": False,
    }


def format_actor_text(s: dict) -> str:
    lines = [f"Pemisahan pihak   : user terbuka {s['user_open']} | dev terbuka {s['dev_open']}"
             f" | {'TERPISAH' if s['separated'] else 'PERIKSA: ' + ', '.join(s['codes'])}",
             "Keputusan user (tidak diambil kode):"]
    for r in s["user"]:
        lines.append(f"  [{r['status']}] {r['id']}")
    lines.append("Item teknis dev:")
    for r in s["dev"]:
        lines.append(f"  [{r['status']}] {r['id']}")
    lines.append("Aktivasi diizinkan: tidak")
    return "\n".join(lines)
