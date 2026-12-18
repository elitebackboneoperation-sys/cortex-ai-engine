"""Guard persetujuan eksplisit untuk aksi berdampak dan akses eksternal.

Aturan: aksi nyata hanya boleh jalan jika --execute DAN (bila diwajibkan) --approve
diberikan user. Tanpa keduanya, aksi berstatus dry-run atau diblokir.

Tata kelola akses klien (`decide_client`):
1. Ganti password/kredensial inti: hanya EBO/Admin atas persetujuan klien.
   Kredensial `master_admin` milik EBO tetap terpisah dan tidak ikut berubah.
2. Klien boleh pause/rekam sementara (`pause_camera`, `resume_camera`).
3. Hapus rekaman: klien DIBLOKIR, status BLOCKED_NEEDS_OWNER_APPROVAL sampai
   Owner memberi izin. Persetujuan hanya membuka izin admin, bukan eksekusi bot.
"""

from dataclasses import dataclass

DRY_RUN = "DRY_RUN"
BLOCKED_NEEDS_APPROVAL = "BLOCKED_NEEDS_APPROVAL"
BLOCKED_NEEDS_OWNER_APPROVAL = "BLOCKED_NEEDS_OWNER_APPROVAL"
APPROVED = "APPROVED"
APPROVED_PENDING_ADMIN = "APPROVED_PENDING_ADMIN"

CLIENT_ALLOWED_ACTIONS = frozenset({
    "view_status", "request_media", "pause_camera", "resume_camera", "chat",
})
OWNER_ONLY_ACTIONS = frozenset({
    "delete_recording", "change_credentials", "restart_service",
    "send_external_alert", "toggle_camera_schedule",
})


@dataclass(frozen=True)
class Decision:
    status: str
    allowed: bool  # True hanya jika aksi nyata boleh dijalankan


def decide(execute: bool, approve: bool, requires_approval: bool = True) -> Decision:
    if not execute:
        return Decision(DRY_RUN, False)
    if requires_approval and not approve:
        return Decision(BLOCKED_NEEDS_APPROVAL, False)
    return Decision(APPROVED, True)


def decide_client(role: str, action: str, approve: bool = False,
                  execute: bool = True) -> dict:
    """Keputusan akses untuk Owner atau Klien. Gagal-tertutup."""
    who = str(role or "").strip().lower()
    what = str(action or "").strip().lower()
    if who == "owner":
        verdict = decide(execute, approve,
                         requires_approval=what not in CLIENT_ALLOWED_ACTIONS)
        return {"status": verdict.status, "allowed": verdict.allowed, "reason": "OWNER"}
    if what in OWNER_ONLY_ACTIONS:
        if approve and execute:
            return {"status": APPROVED_PENDING_ADMIN, "allowed": True,
                    "reason": "OWNER_APPROVED"}
        return {"status": BLOCKED_NEEDS_OWNER_APPROVAL, "allowed": False,
                "reason": "OWNER_ONLY_ACTION"}
    if what in CLIENT_ALLOWED_ACTIONS and execute:
        return {"status": APPROVED, "allowed": True, "reason": "CLIENT_ALLOWED"}
    return {"status": BLOCKED_NEEDS_OWNER_APPROVAL, "allowed": False,
            "reason": "UNKNOWN_ACTION"}
