import argparse
import datetime
import json
from pathlib import Path

from core.guard import APPROVED, DRY_RUN, decide
from core.logging_utils import write_log

BASE_DIR = Path(__file__).resolve().parent
SKILLS_DIR = BASE_DIR / "skills"


def load_skill(skill_name: str) -> str:
    filename = skill_name if skill_name.endswith(".md") else f"{skill_name}.md"
    skill_path = SKILLS_DIR / filename
    if not skill_path.exists():
        raise FileNotFoundError(f"Skill tidak ditemukan: {skill_path}")
    return skill_path.read_text(encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Agent Osso & CortexCam Single Entry Point"
    )
    parser.add_argument(
        "--skill",
        required=True,
        help="Nama file skill di folder skills/, misal: skill-system-health",
    )
    parser.add_argument(
        "--action",
        required=True,
        help="Deskripsi aksi yang diminta",
    )
    parser.add_argument(
        "--approve",
        action="store_true",
        help="Persetujuan eksplisit untuk menjalankan aksi berdampak",
    )
    parser.add_argument(
        "--execute",
        action="store_true",
        help="Mode eksekusi non-simulasi (tetap membutuhkan --approve)",
    )
    args = parser.parse_args()

    skill_content = load_skill(args.skill)
    decision = decide(args.execute, args.approve, requires_approval=True)

    if decision.status == DRY_RUN:
        status = "DRY_RUN_OK"
        message = (
            f"[DRY-RUN] Simulasi skill '{args.skill}' untuk aksi: '{args.action}' "
            f"(panjang panduan: {len(skill_content)} karakter)."
        )
    elif decision.status == APPROVED:
        status = "QUEUED_FOR_SKILL_EXECUTION"
        message = (
            f"[APPROVED] Skill '{args.skill}' untuk aksi: '{args.action}' disetujui dan diantrekan "
            "(belum dijalankan: runner belum mengeksekusi skill)."
        )
    else:
        status = decision.status
        message = (
            "Aksi diblokir: --execute membutuhkan persetujuan eksplisit (--approve)."
        )

    entry = {
        "timestamp": datetime.datetime.now().isoformat(),
        "agent": "Agent Osso",
        "skill": args.skill,
        "action": args.action,
        "dry_run": decision.status == DRY_RUN,
        "approved": args.approve,
        "status": status,
        "message": message,
    }
    write_log("runner", entry)
    print(message)


if __name__ == "__main__":
    main()
