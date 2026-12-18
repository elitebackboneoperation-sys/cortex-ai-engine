"""Ringkasan audit & riwayat kesiapan notify_owner. Baca murni.

Berbasis hasil handoff_snapshot(). Riwayat (list snapshot) diperlakukan sebagai data tidak
tepercaya dan disaring ulang per entri:
- Hanya field daftar izin yang dipertahankan: keputusan, ID prasyarat yang gagal, flag kill switch,
  jumlah penerima, status registrasi notify_owner, peringatan dikenal, dan notify_owner_active.
- Tanpa actor, langkah berikutnya, alias, isi pesan, nomor, atau secret.

Pemeriksaan invariant: notify_owner_active harus False di setiap entri. Jika tidak, digest
melaporkan NOTIFY_ACTIVE_FLAG_TRUE (invariant_ok=False).

Digest diberi sidik jari SHA-256 atas isi ringkasan (bukan jam), sehingga perubahan apa pun pada
ringkasan terdeteksi. Tidak menulis berkas, tidak membaca jam, tanpa jaringan.
"""

import hashlib
import json

from core.preflight import CHECKS

KNOWN_IDS = frozenset(cid for cid, _, _ in CHECKS)
KNOWN_WARNINGS = frozenset({"EXTERNAL_HANDLER_WITH_KILL_SWITCH_OFF", "EXTERNAL_HANDLER_WITHOUT_TRANSPORT"})
DECISIONS = ("GO", "NO_GO")


def reduce_snapshot(snap: object) -> dict:
    s = snap if isinstance(snap, dict) else {}
    decision = s.get("decision") if s.get("decision") in DECISIONS else None
    # Menerima snapshot mentah (kunci "blocking") maupun entri yang sudah direduksi ("blocking_ids").
    if isinstance(s.get("blocking_ids"), list):
        ids = sorted({i for i in s["blocking_ids"] if i in KNOWN_IDS})
    else:
        blocking = s.get("blocking") if isinstance(s.get("blocking"), list) else []
        ids = sorted({b["id"] for b in blocking if isinstance(b, dict) and b.get("id") in KNOWN_IDS})
    handlers = s.get("handlers") if isinstance(s.get("handlers"), dict) else {}
    warnings = s.get("warnings") if isinstance(s.get("warnings"), list) else []
    count = s.get("recipients_configured")
    # Menerima snapshot mentah (registrasi di dalam "handlers") maupun entri yang
    # sudah direduksi (registrasi di kunci atas). Tanpa ini, reduksi ganda
    # menghilangkan flag dan membuat HANDLER_CONSISTENT selalu gagal.
    registered = (handlers.get("notify_owner_registered") is True
                  if isinstance(s.get("handlers"), dict) else s.get("notify_owner_registered") is True)
    return {
        "decision": decision,
        "blocking_ids": ids,
        "kill_switch_enabled": s.get("kill_switch_enabled") is True,
        "recipients_configured": count if isinstance(count, int) and not isinstance(count, bool) and count >= 0 else 0,
        "notify_owner_registered": registered,
        "warnings": sorted({w for w in warnings if isinstance(w, str) and w in KNOWN_WARNINGS}),
        "notify_owner_active": s.get("notify_owner_active") is True,  # True dipertahankan agar terdeteksi
    }


def append_snapshot(history: object, snap: object) -> list:
    """Mengembalikan riwayat baru (tidak memutasi masukan)."""
    base = [reduce_snapshot(h) for h in history] if isinstance(history, list) else []
    return base + [reduce_snapshot(snap)]


def digest(history: object) -> dict:
    entries = [reduce_snapshot(h) for h in history] if isinstance(history, list) else []
    issues = []
    if not entries:
        issues.append("EMPTY_HISTORY")
    if any(e["decision"] is None for e in entries):
        issues.append("INVALID_DECISION")
    invariant_ok = not any(e["notify_owner_active"] for e in entries)
    if not invariant_ok:
        issues.append("NOTIFY_ACTIVE_FLAG_TRUE")

    counts = {d: sum(1 for e in entries if e["decision"] == d) for d in DECISIONS}
    changes = []
    for i in range(1, len(entries)):
        prev, cur = set(entries[i - 1]["blocking_ids"]), set(entries[i]["blocking_ids"])
        changes.append({
            "from": i - 1, "to": i,
            "resolved": sorted(prev - cur),
            "introduced": sorted(cur - prev),
        })

    body = {
        "entries": len(entries),
        "decision_counts": counts,
        "latest": entries[-1] if entries else None,
        "changes": changes,
        "invariant_ok": invariant_ok,
        "issues": issues,
    }
    body["digest_sha256"] = hashlib.sha256(
        json.dumps(body, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    return body


def format_digest_text(d: dict) -> str:
    latest = d["latest"]
    lines = [
        "=== RIWAYAT KESIAPAN notify_owner ===",
        f"Jumlah entri      : {d['entries']} (GO={d['decision_counts']['GO']}, NO_GO={d['decision_counts']['NO_GO']})",
        f"Invariant         : {'OK' if d['invariant_ok'] else 'PELANGGARAN'} (notify_owner_active harus False)",
        f"Isu               : {', '.join(d['issues']) or '-'}",
    ]
    if latest:
        lines.append(f"Terakhir          : {latest['decision']} | belum terpenuhi: {', '.join(latest['blocking_ids']) or '-'}")
    for c in d["changes"]:
        lines.append(f"Perubahan {c['from']}->{c['to']}: selesai={', '.join(c['resolved']) or '-'} "
                     f"| baru={', '.join(c['introduced']) or '-'}")
    lines.append(f"Sidik jari        : {d['digest_sha256'][:16]}")
    return "\n".join(lines)
