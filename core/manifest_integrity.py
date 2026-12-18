"""Pemeriksa integritas manifest & ketergantungan modul. Baca murni.

Menggabungkan hasil build_manifest dengan teks sumber core:
- drift inventaris: UNMAPPED, STALE_ROLE, STATUS_MISMATCH (dari manifest)
- BROKEN_DEPENDENCY : modul mengimpor core.X yang tidak ada di inventaris
- ORPHAN_MODULE     : modul tidak diimpor modul core lain dan tidak dipakai worker/receiver/tests/titik masuk
- SOURCE_MISSING    : ada modul inventaris tanpa teks sumber
Penanda __init__ dikecualikan dari pemeriksaan yatim. Impor diri sendiri diabaikan.

Keluaran berupa nama modul dan kode. Tidak mengubah masukan, tanpa berkas, tanpa jaringan.
"""

import re

IMPORT_RE = re.compile(r"from\s+core\.(\w+)\s+import|import\s+core\.(\w+)")
DRIFT_CODES = ("UNMAPPED", "STALE_ROLE", "STATUS_MISMATCH")


def check_manifest_integrity(manifest: object, sources: object) -> dict:
    if not isinstance(manifest, dict) or not isinstance(sources, dict):
        return {"ok": False, "codes": ["INPUT_INVALID"], "modules": 0, "imports": 0,
                "broken": [], "orphans": [], "missing_sources": []}
    mods = [m for m in manifest.get("modules", []) if isinstance(m, dict) and isinstance(m.get("name"), str)]
    names = {m["name"] for m in mods}

    codes = []
    issues = manifest.get("issues") if isinstance(manifest.get("issues"), list) else ["INPUT_INVALID"]
    codes += [c for c in issues if c in DRIFT_CODES or c == "INPUT_INVALID"]
    if not names:
        codes.append("NO_MODULES")  # fail-closed: inventaris kosong bukan bukti integritas

    deps = {n: set() for n in names}
    broken = []
    for n in sorted(names):
        text = sources.get(n)
        if not isinstance(text, str):
            continue
        for a, b in IMPORT_RE.findall(text):
            dep = a or b
            if dep == n:
                continue
            if dep not in names:
                broken.append([n, dep])
            else:
                deps[n].add(dep)
    if broken:
        codes.append("BROKEN_DEPENDENCY")

    imported = set().union(*deps.values()) if deps else set()
    orphans = sorted(
        m["name"] for m in mods
        if m["name"] != "__init__" and m["name"] not in imported
        and not any(m.get(k) is True for k in ("in_worker", "in_receiver", "in_tests", "in_entry"))
    )
    if orphans:
        codes.append("ORPHAN_MODULE")

    missing = sorted(n for n in names if not isinstance(sources.get(n), str))
    if missing:
        codes.append("SOURCE_MISSING")

    return {
        "ok": not codes,
        "codes": sorted(set(codes)),
        "modules": len(names),
        "imports": sum(len(v) for v in deps.values()),
        "broken": broken,
        "orphans": orphans,
        "missing_sources": missing,
    }
