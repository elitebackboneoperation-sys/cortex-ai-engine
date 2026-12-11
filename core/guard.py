"""Guard persetujuan eksplisit untuk aksi berdampak dan akses eksternal.

Aturan: aksi nyata hanya boleh jalan jika --execute DAN (bila diwajibkan) --approve
diberikan user. Tanpa keduanya, aksi berstatus dry-run atau diblokir.
"""

from dataclasses import dataclass

DRY_RUN = "DRY_RUN"
BLOCKED_NEEDS_APPROVAL = "BLOCKED_NEEDS_APPROVAL"
APPROVED = "APPROVED"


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
