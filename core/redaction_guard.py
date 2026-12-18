"""Pemeriksaan keamanan & larangan kebocoran data (redaction guard). Baca murni.

Memindai keluaran modul diagnostik, status, handoff, audit, gerbang, dan gate_audit terhadap:
- PHONE        : pola nomor telepon (0xxxxxxxxx, +62xxxxxxxxx, 0xxx-xxxx-xxxx)
- TOKEN        : kata "token"
- PASSWORD     : kata "password" / "kata sandi"
- PRIVATE_KEY  : penanda isi kunci privat
- WIN_PATH     : path Windows (X:\\...)
- UNIX_PATH    : path sensitif (/root/, /home/)
- ALIAS        : alias penerima yang diberikan (kata utuh)
- MESSAGE      : teks pesan yang diberikan (substring)

Hasil hanya berupa KODE jenis pelanggaran. Potongan teks yang cocok tidak pernah dikembalikan.
Batas kata dipakai agar digest heksadesimal tidak salah dianggap nomor telepon.
Tidak menulis berkas, tanpa jaringan.
"""

import json
import re

from core.audit_digest import append_snapshot, digest, format_digest_text
from core.config_env_check import check_config_env
from core.executive_status import executive_status, format_executive_text
from core.gate_audit import format_gate_audit_text, gate_audit
from core.handoff import format_handoff_text, handoff_snapshot
from core.health import format_health_text, health_summary
from core.notify_diagnostics import diagnostic_report, format_report_text
from core.preflight import format_preflight_text
from core.release_gate import format_gate_text, release_gate
from core.system_status import format_status_text

PATTERNS = {
    "PHONE": re.compile(r"(?<![\w])(?:\+62|0)\d{8,13}(?![\w])|(?<![\w])0\d{3}-\d{4}-\d{4}(?![\w])"),
    "TOKEN": re.compile(r"\btoken\b", re.IGNORECASE),
    "PASSWORD": re.compile(r"password|kata sandi", re.IGNORECASE),
    "PRIVATE_KEY": re.compile(r"-----BEGIN "),
    "WIN_PATH": re.compile(r"\b[A-Za-z]:\\"),
    "UNIX_PATH": re.compile(r"/(?:root|home)/"),
}


def scan_text(text: str, forbidden: tuple = ()) -> list:
    """forbidden: pasangan (kode, nilai, kata_utuh). Mengembalikan daftar kode yang cocok (terurut, unik)."""
    hits = {code for code, p in PATTERNS.items() if p.search(text)}
    for code, value, whole_word in forbidden:
        if not value:
            continue
        if whole_word:
            if re.search(rf"(?<!\w){re.escape(value)}(?!\w)", text):
                hits.add(code)
        elif value in text:
            hits.add(code)
    return sorted(hits)


def scan_bundle(outputs: dict, forbidden: tuple = ()) -> dict:
    """outputs: {nama_modul: teks}. Mengembalikan {nama_modul: [kode...]} dan ringkasan ok."""
    result = {name: scan_text(text, forbidden) for name, text in outputs.items()}
    return {"modules": result, "ok": not any(result.values())}


def collect_outputs(layers: dict, config: object, environ: object = None) -> dict:
    """Mengumpulkan teks keluaran semua modul dari satu rantai. Tidak memutasi masukan."""
    readiness = layers["readiness"]
    diag = diagnostic_report(readiness)
    snap = layers["snap"]
    dig = layers["digest"]
    gate = release_gate(layers)
    return {
        "diagnostic": json.dumps(diag, ensure_ascii=False) + format_report_text(diag),
        "status": format_status_text(layers["status"]),
        "handoff": format_handoff_text(snap),
        "audit_digest": format_digest_text(digest(append_snapshot([], snap))),
        "gate": format_gate_text(gate),
        "gate_audit": format_gate_audit_text(gate_audit(layers)),
        "health": format_health_text(health_summary(layers)),
        "executive": format_executive_text(executive_status(layers)),
        "preflight": format_preflight_text(layers["pre"]),
        "config_env": json.dumps(check_config_env(config, environ), ensure_ascii=False),
    }
