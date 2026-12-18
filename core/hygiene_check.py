"""Kebersihan artefak & larangan kebocoran log. Baca murni, tanpa jaringan, tanpa berkas.

- check_artifacts : memindai keluaran modul (teks) dengan redaction_guard.scan_bundle.
- check_log_text  : memeriksa teks log JSONL: setiap baris non-kosong harus JSON valid,
                    dan teks dipindai dengan pola yang sama.

Pola: nomor telepon, token, password, penanda kunci privat, path Windows, path /root atau /home,
serta forbidden (alias kata utuh, isi pesan, nilai variabel) yang diberikan pemanggil.
Keluaran hanya berisi KODE dan jumlah. Teks yang cocok tidak pernah dikembalikan.
"""

import json

import core.redaction_guard as rg


def check_artifacts(outputs: object, forbidden: tuple = ()) -> dict:
    if not isinstance(outputs, dict):
        return {"ok": False, "codes": ["INPUT_INVALID"], "modules": {}, "not_text": []}
    texts = {k: v for k, v in outputs.items() if isinstance(v, str)}
    not_text = sorted(str(k) for k, v in outputs.items() if not isinstance(v, str))
    scan = rg.scan_bundle(texts, forbidden)
    codes = []
    if not_text:
        codes.append("NOT_TEXT")
    if any(scan["modules"].values()):
        codes.append("LEAK")
    return {"ok": not codes, "codes": codes, "modules": scan["modules"], "not_text": not_text}


def check_log_text(name: str, text: object, forbidden: tuple = ()) -> dict:
    if not isinstance(text, str):
        return {"name": str(name), "ok": False, "codes": ["INPUT_INVALID"], "lines": 0, "invalid": 0, "leaks": []}
    lines = [ln for ln in text.splitlines() if ln.strip()]
    invalid = 0
    for ln in lines:
        try:
            json.loads(ln)
        except ValueError:
            invalid += 1
    leaks = rg.scan_text(text, forbidden)
    codes = []
    if invalid:
        codes.append("INVALID_LINE")
    if leaks:
        codes.append("LEAK")
    return {"name": str(name), "ok": not codes, "codes": codes, "lines": len(lines),
            "invalid": invalid, "leaks": leaks}
