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
        "--agent",
        default=None,
        help="Nama agen Hermes (osso, oyyo, bell, gina). Bila diisi, giliran disusun lewat agents/hermes.py",
    )
    parser.add_argument(
        "--approve-api",
        action="store_true",
        help="Izinkan tier API di orkestrator Hermes",
    )
    parser.add_argument(
        "--execute",
        action="store_true",
        help="Mode eksekusi non-simulasi (tetap membutuhkan --approve)",
    )
    args = parser.parse_args()

    skill_content = load_skill(args.skill)
    decision = decide(args.execute, args.approve, requires_approval=True)

    plan = None
    if args.agent:
        from agents import hermes

        plan = hermes.plan_turn(
            args.agent, args.skill, args.action, approve_api=args.approve_api
        )

    if plan is not None and not plan["ok"]:
        status = f"PLAN_REJECTED_{plan['reason']}"
        message = (
            f"Giliran ditolak oleh orkestrator Hermes: {plan['reason']} "
            f"(agen '{args.agent}', skill '{args.skill}')."
        )
    elif decision.status == DRY_RUN:
        status = "DRY_RUN_OK"
        rencana = ""
        if plan is not None:
            rencana = (
                f" Agen {plan['agent']}, tier {plan['tier']} ({plan['tier_name']}), "
                f"izin aksi={plan['requires_approval']}."
            )
        message = (
            f"[DRY-RUN] Simulasi skill '{args.skill}' untuk aksi: '{args.action}' "
            f"(panjang panduan: {len(skill_content)} karakter).{rencana}"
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
        "agent": plan["agent"] if plan else "Agent Osso",
        "skill": args.skill,
        "tier": plan["tier"] if plan else "-",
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
