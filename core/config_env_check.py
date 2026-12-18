"""Pemeriksaan konfigurasi & lingkungan notifikasi (config_env_check). Baca murni.

- Memvalidasi struktur recipients (core/recipient_allowlist.validate_recipients).
- Untuk setiap number_ref berformat env:<NAMA>, hanya memeriksa KEBERADAAN variabel di environment.
- Keluaran hanya berisi nama variabel, indeks penerima, dan status present (True/False/None).
  Nilai variabel TIDAK pernah dikembalikan, dicetak, atau disimpan. Alias dan nomor juga tidak keluar.

Parameter environ: mapping untuk uji. Bila None, membaca os.environ (tanpa menulis apa pun).
Tidak mengubah config\\external_actions.json, tidak mengaktifkan notify_owner, tanpa jaringan.
"""

import os

from core.recipient_allowlist import NUMBER_REF_RE, validate_recipients


def check_config_env(config: object, environ: object = None) -> dict:
    if not isinstance(config, dict):
        return {"verdict": "CONFIG_NOT_OBJECT", "structure_ok": False, "structure_reasons": [],
                "recipients": [], "all_present": False}

    env = os.environ if environ is None else environ
    structure = validate_recipients(config)
    items = []
    recipients = config.get("recipients")
    if isinstance(recipients, list):
        for idx, entry in enumerate(recipients):
            ref = entry.get("number_ref") if isinstance(entry, dict) else None
            name = ref[len("env:"):] if isinstance(ref, str) and NUMBER_REF_RE.match(ref) else None
            # Hanya nilai boolean yang disimpan; nilai variabel dibuang setelah dicek.
            present = (name in env and bool(str(env.get(name, "")).strip())) if name else None
            items.append({"index": idx, "var_name": name, "present": present})

    count = len(items)
    all_present = count > 0 and all(i["present"] is True for i in items)
    if not structure.ok:
        verdict = "STRUCTURE_INVALID"
    elif count == 0:
        verdict = "NO_RECIPIENTS"
    elif all_present:
        verdict = "ENV_OK"
    else:
        verdict = "ENV_MISSING"

    return {
        "verdict": verdict,
        "structure_ok": structure.ok,
        "structure_reasons": list(structure.reasons),
        "recipients": items,
        "all_present": all_present,
    }


def format_config_env_text(r: dict) -> str:
    lines = [f"Konfigurasi & env : {r['verdict']}",
             f"Struktur valid    : {r['structure_ok']} ({', '.join(r['structure_reasons']) or '-'})",
             f"Penerima          : {len(r['recipients'])} | semua variabel terisi: {r['all_present']}"]
    for i in r["recipients"]:
        lines.append(f"  - penerima #{i['index']} | variabel: {i['var_name'] or '-'} | terisi: {i['present']}")
    return "\n".join(lines)
