r"""Inventaris modul (module manifest) core\. Baca murni.

Mendata setiap modul .py di core\ dengan:
- peran (role) dari tabel ROLE_MAP
- expect_in_worker: status integrasi yang DIKLAIM. Dicocokkan dengan impor sebenarnya di
  action_worker.py (dibaca sebagai teks; file tidak diubah).
- in_worker: hasil pemindaian impor sebenarnya.
- in_tests: apakah modul diimpor di tests\run_pipeline_tests.py.

Pemeriksaan drift:
- UNMAPPED       : modul ada di core\ tetapi belum punya peran di ROLE_MAP.
- STALE_ROLE     : peran ada di ROLE_MAP tetapi berkasnya tidak ada.
- STATUS_MISMATCH: status yang diklaim tidak cocok dengan impor sebenarnya.

Pengecualian khusus: handlers_external bersifat kondisional. Status integrasinya
diambil dari registrasi "notify_owner" di worker, sehingga dua kondisi sah:
- rancangan : tidak diimpor dan tidak didaftarkan -> cocok.
- aktif     : diimpor dan didaftarkan          -> cocok.
Impor tanpa registrasi (atau sebaliknya) tetap terdeteksi sebagai STATUS_MISMATCH.

Tidak menulis berkas. Tidak mengubah perilaku produksi.
"""

import re
from pathlib import Path

# nama_modul: (peran, status_integrasi_diklaim_di_worker)
ROLE_MAP = {
    "__init__": ("penanda paket core (tanpa logika)", False),
    "guard": ("persetujuan & keputusan dasar (decide)", True),
    "logging_utils": ("logging terpusat (write_log)", True),
    "ingest_auth": ("autentikasi token ingest (receiver/edge)", False),
    "handlers_internal": ("handler record_internal_notice (internal)", True),
    "handlers_external": ("handler notify_owner (kondisional: mengikuti registrasi)", False),
    "external_config": ("kill switch fail-closed (dibaca tiap run)", True),
    "recipient_allowlist": ("validasi allowlist penerima (rencana)", False),
    "notify_payload": ("skema payload & rencana notify (rencana)", False),
    "notify_limits": ("rate limit & idempotensi (rencana)", False),
    "notify_message": ("format pesan, amplop, transport antre (rencana)", False),
    "notify_simulator": ("simulator dry-run (simulasi)", False),
    "notify_readiness": ("ringkasan kesiapan (baca)", False),
    "notify_diagnostics": ("laporan diagnostik aman (baca)", False),
    "system_status": ("ringkasan status sistem (baca)", False),
    "preflight": ("checklist pra-aktivasi (baca)", False),
    "handoff": ("rekap pra-aktivasi (baca)", False),
    "audit_digest": ("ringkasan audit & riwayat (baca)", False),
    "consistency": ("invariant lintas-lapisan (baca)", False),
    "health": ("rekap kesehatan rantai (baca)", False),
    "executive_status": ("ringkasan eksekutif gabungan (baca)", False),
    "release_gate": ("gerbang status akhir (baca)", False),
    "gate_audit": ("audit gerbang rilis (baca)", False),
    "config_env_check": ("pemeriksaan konfigurasi & env (baca)", False),
    "preactivation_walkthrough": ("simulasi alur pra-aktivasi (simulasi)", False),
    "redaction_guard": ("pemindai kebocoran data (baca)", False),
    "module_manifest": ("inventaris modul ini (baca)", False),
    "ops_health": ("pemeriksaan kesehatan operasional (baca)", False),
    "integration_readiness": ("kesiapan integrasi akhir (baca)", False),
    "determinism_check": ("pemeriksa determinisme & reproduktibilitas (uji)", False),
    "contract_guard": ("validasi skema & kontrak antar-lapisan (baca)", False),
    "actor_summary": ("pemisahan pihak user vs dev (baca)", False),
    "manifest_integrity": ("integritas manifest & ketergantungan (baca)", False),
    "hygiene_check": ("kebersihan artefak & log (baca)", False),
    "pre_activation_bundle": ("agregasi status pra-aktivasi akhir (baca)", False),
    "mcp_transport": ("kontrak transport MCP dry-run (baca, tanpa jaringan)", False),
    "mcp_client": ("klien MCP nonaktif fail-closed (belum aktif)", False),
    "context_store": ("konteks terpusat untuk failover antar-model (log)", False),
    "daily_report": ("penyusun laporan pagi & rekap malam (baca)", False),
    "media_clip": ("pemotong klip & frame ffmpeg, dijaga report_policy (belum dipakai worker)", False),
    "fire_detection": ("testbed deteksi api berbasis Pillow (rencana, belum dipakai worker)", False),
    "report_policy": ("kebijakan laporan klien: klip, frame, jadwal, obrolan (baca)", False),
    "log_format": ("format log standar Hermes (baca, tanpa jaringan)", False),
    "cctv_control": ("kontrol jadwal privasi CCTV via suara & Telegram", False),
    "agent_adapter": ("isolasi memori & antrean persetujuan dua kanal agen", False),
    "channel_whatsapp_mcp": ("kanal WhatsApp MCP pribadi Osso (nonaktif sampai kredensial)", False),
    "channel_bell_api": ("kanal API resmi teks klien Bell (nonaktif sampai kredensial)", False),
    "bridge_output": ("jembatan output Buffy -> Paula (tulis outbox)", False),
    "event_manager": ("koordinator pemicu (baca)", False),
    "hazard_filter": ("filter bahaya api & air + alert darurat Owner", False),
    "hybrid_recorder": ("recorder hybrid 24/7 + approval klip", False),
    "oyyo_bridge": ("jembatan Owner Telegram <-> Buffy", False),
    "oyyo_camera_health": ("heartbeat kesehatan kamera Oyyo", False),
    "oyyo_chat": ("chat interaktif Oyyo (routing Haiku -> Groq -> Grok)", False),
    "oyyo_delete_guard": ("blokir hapus rekaman + antrean Owner", False),
    "oyyo_media": ("foto/klip & rekaman lampau", False),
    "oyyo_owner_password": ("hash password bot Owner", False),
    "oyyo_pdf": ("ekspor laporan tabel ke PDF", False),
    "oyyo_privacy": ("pause/resume rekaman klien", False),
    "oyyo_quota": ("kuota obrolan bebas lama (diganti qa_quota_guard)", False),
    "oyyo_reports": ("laporan rutin & sapaan mingguan", False),
    "oyyo_scope": ("penjaga ruang lingkup & anti-SARA", False),
    "oyyo_stt": ("speech-to-text Groq Whisper", False),
    "oyyo_telemetry": ("snapshot telemetri live (baca)", False),
    "oyyo_tts": ("text-to-speech edge-tts (hanya /voice)", False),
    "oyyo_user_prefs": ("preferensi bahasa & mode per chat", False),
    "oyyo_voice": ("suara dua arah khusus Owner", False),
    "oyyo_web": ("pencarian web/YouTube & validasi tautan", False),
    "ptz_control": ("kontrol PTZ 360 & pause/sleep", False),
    "qa_quota_guard": ("quota guard Owner vs Klien, reset 00:00 WITA", False),
    "session_memory": ("memori 10-20 turn per sesi", False),
    "telegram_access": ("izin chat_id, site & rate-limit klien", False),
    "telegram_client": ("klien Bot API Telegram (urllib)", False),
    "voice_reply": ("handler voice_command Osso (worker)", True),
    "water_detection": ("deteksi kenaikan air (baca)", False),
    "whatsapp_alerts": ("helper alert WhatsApp dry-run-safe", False),
    "whatsapp_router": ("router WhatsApp 3 nomor", False),
}


def _imported(text: str, name: str) -> bool:
    return f"from core.{name} import" in text or f"import core.{name}" in text


_FROM_CORE_RE = re.compile(r"from core import \(([^)]*)\)|from core import ([^\n]+)")


def _imported_any(text: str, name: str) -> bool:
    """Seperti _imported, plus bentuk `from core import a, b` / `from core import (a, b)`."""
    if _imported(text, name):
        return True
    for grp_a, grp_b in _FROM_CORE_RE.findall(text or ""):
        names = re.split(r"[\s,]+", (grp_a or grp_b).split("#", 1)[0])
        if name in names:
            return True
    return False


def _entry_text(root: Path) -> str:
    """Teks titik masuk aplikasi di luar worker: skrip root, scripts/, web_dashboard/, tests/."""
    parts = []
    for pattern in ("*.py", "scripts/*.py", "web_dashboard/*.py", "tests/*.py",
                    "agent_osso_bridge/*.py", "agents/*.py"):
        for path in sorted(root.glob(pattern)):
            try:
                parts.append(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError):
                continue
    return "\n".join(parts)


def _registered(text: str, action: str, handler: str) -> bool:
    """True jika worker mendaftarkan action ke handler di HANDLERS."""
    return re.search(rf'"{action}"\s*:\s*{handler}\b', text) is not None


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.exists() else ""


def build_manifest(core_dir: Path, worker_path: Path, tests_path: Path,
                   receiver_paths: tuple = ()) -> dict:
    worker_text = _read(worker_path)
    tests_text = _read(tests_path)
    receiver_text = "\n".join(_read(Path(p)) for p in receiver_paths)
    files = sorted(p for p in core_dir.glob("*.py") if p.is_file())
    names = [p.stem for p in files]
    entry_text = _entry_text(Path(core_dir).resolve().parent)

    modules = []
    for p in files:
        name = p.stem
        role, claimed = ROLE_MAP.get(name, ("TIDAK DIPETAKAN", None))
        if name == "handlers_external":
            # Kondisional: status mengikuti registrasi handler di worker.
            claimed = _registered(worker_text, "notify_owner", "notify_owner")
        modules.append({
            "name": name,
            "lines": len(p.read_text(encoding="utf-8").splitlines()),
            "role": role,
            "expect_in_worker": claimed,
            "in_worker": _imported(worker_text, name),
            "in_receiver": _imported(receiver_text, name),
            "in_tests": _imported(tests_text, name),
            "in_entry": _imported_any(entry_text, name),
        })

    issues = []
    unmapped = [m["name"] for m in modules if m["expect_in_worker"] is None]
    stale = [n for n in ROLE_MAP if n not in names]
    mismatch = [m["name"] for m in modules
                if m["expect_in_worker"] is not None and m["expect_in_worker"] != m["in_worker"]]
    if unmapped:
        issues.append("UNMAPPED")
    if stale:
        issues.append("STALE_ROLE")
    if mismatch:
        issues.append("STATUS_MISMATCH")
    return {"modules": modules, "unmapped": unmapped, "stale_roles": stale,
            "status_mismatch": mismatch, "issues": issues, "ok": not issues}


def format_manifest_text(m: dict) -> str:
    lines = [f"Modul core\\       : {len(m['modules'])} | masalah: {', '.join(m['issues']) or 'tidak ada'}",
             f"{'MODUL':<26} {'WORKER':<7} {'RECEIVER':<8} {'TESTS':<6} {'BARIS':>6}  PERAN"]
    for x in m["modules"]:
        lines.append(f"{x['name']:<26} {str(x['in_worker']):<7} {str(x['in_receiver']):<8} "
                     f"{str(x['in_tests']):<6} {x['lines']:>6}  {x['role']}")
    return "\n".join(lines)
