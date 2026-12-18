"""Agregasi status pra-aktivasi akhir (final pre-activation bundle). Baca murni.

Menyatukan empat pemeriksaan read-only menjadi satu ringkasan:
- integration : hasil integration_readiness (invariant)
- manifest    : hasil manifest_integrity (drift, dependensi, yatim)
- hygiene     : hasil hygiene_check.check_artifacts (kebocoran keluaran)
- actor       : hasil actor_summary.summarize (pemisahan user vs dev)

Empat bagian harus OK agar verdict SECTIONS_OK. Bagian yang masukannya tidak valid dianggap gagal
(fail-closed). SECTIONS_OK hanya berarti pemeriksaan lolos, BUKAN izin aktivasi.
activation_allowed dan ready_for_activation selalu False.

Keluaran hanya berisi nama bagian, kode, dan jumlah. Tanpa nilai, alias, pesan, atau nomor.
Tidak memutasi masukan, tanpa jaringan, tanpa berkas.
"""

import core.actor_summary as asum

SECTION_IDS = ("integration", "manifest", "hygiene", "actor")


def _integration_ok(integ: object) -> bool:
    return isinstance(integ, dict) and integ.get("verdict") == "INVARIANTS_OK"


def _manifest_ok(mani: object) -> bool:
    return isinstance(mani, dict) and mani.get("ok") is True and mani.get("codes") == []


def _hygiene_ok(hyg: object) -> bool:
    return isinstance(hyg, dict) and hyg.get("ok") is True and hyg.get("codes") == []


def pre_activation_bundle(pre: object, integ: object, manifest_result: object,
                          hygiene_result: object, boot_trigger_decided: bool = False) -> dict:
    actor = asum.summarize(pre, integ, boot_trigger_decided)
    oks = {
        "integration": _integration_ok(integ),
        "manifest": _manifest_ok(manifest_result),
        "hygiene": _hygiene_ok(hygiene_result),
        "actor": actor["separated"] is True,
    }
    failed = [s for s in SECTION_IDS if not oks[s]]
    codes = set()
    for src in (manifest_result, hygiene_result):
        if isinstance(src, dict) and isinstance(src.get("codes"), list):
            codes.update(str(c) for c in src["codes"])
    codes.update(actor["codes"])
    if isinstance(integ, dict) and integ.get("verdict") not in (None, "INVARIANTS_OK"):
        codes.add("INTEGRATION_" + str(integ.get("verdict")))
    return {
        "verdict": "SECTIONS_OK" if not failed else "SECTIONS_FAILED",
        "sections": {s: ("OK" if oks[s] else "GAGAL") for s in SECTION_IDS},
        "failed_sections": failed,
        "codes": sorted(codes),
        "user_open": actor["user_open"],
        "dev_open": actor["dev_open"],
        "ready_for_activation": False,
        "activation_allowed": False,
        "decision_owner": "user",
    }


def format_bundle_text(b: dict) -> str:
    lines = [f"Status pra-aktivasi akhir : {b['verdict']} (gagal: {', '.join(b['failed_sections']) or 'tidak ada'})"]
    for sid in SECTION_IDS:
        lines.append(f"  - {sid:<12}: {b['sections'][sid]}")
    lines.append(f"Prasyarat user terbuka : {b['user_open']} | item dev terbuka : {b['dev_open']}")
    lines.append(f"Kode                   : {', '.join(b['codes']) or '-'}")
    lines.append("Aktivasi diizinkan     : tidak (keputusan milik user)")
    return "\n".join(lines)
