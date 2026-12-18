"""Pemeriksa determinisme & reproduktibilitas. Uji murni, tanpa jaringan, tanpa berkas.

Untuk satu fungsi evaluasi, dijalankan dua kali pada masukan yang sama (salinan dalam),
lalu dipastikan:
- DETERMINISTIC     : kedua keluaran identik
- INPUT_UNCHANGED   : masukan tidak berubah oleh pemanggilan
Kegagalan dilaporkan sebagai KODE. Pesan pengecualian asli tidak dikembalikan (fail-closed).
"""

import copy


def check_call(name: str, fn, args: tuple = (), kwargs: dict | None = None) -> dict:
    kwargs = kwargs if isinstance(kwargs, dict) else {}
    try:
        before = copy.deepcopy((args, kwargs))
        first = fn(*args, **kwargs)
        second = fn(*args, **kwargs)
    except Exception:  # noqa: BLE001 - fail-closed; pesan asli sengaja tidak dikembalikan
        return {"name": name, "ok": False, "code": "RAISED"}
    unchanged = (args, kwargs) == before
    same = first == second
    if same and unchanged:
        return {"name": name, "ok": True, "code": "OK"}
    return {"name": name, "ok": False, "code": "INPUT_MUTATED" if not unchanged else "NON_DETERMINISTIC"}


def check_all(cases: list) -> dict:
    """cases: daftar (nama, fungsi, args, kwargs)."""
    results = []
    for case in cases if isinstance(cases, list) else []:
        try:
            name, fn, args, kwargs = case
        except (TypeError, ValueError):
            results.append({"name": "INVALID_CASE", "ok": False, "code": "INVALID_CASE"})
            continue
        results.append(check_call(str(name), fn, args, kwargs))
    failed = [r["name"] for r in results if not r["ok"]]
    return {"ok": bool(results) and not failed, "total": len(results), "failed": failed, "results": results}
