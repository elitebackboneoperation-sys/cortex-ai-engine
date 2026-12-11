"""Orkestrator Hermes: pilih agen, cek izin, muat skill, pilih tier, catat.

Urutan satu giliran:
1. Baca agen dari registry. Agen tak dikenal: berhenti.
2. Filter tier sesuai izin agen, lalu pilih tier lewat tier_router.
3. Cek skill pada tier terpilih lewat registry.check_assignment.
4. Muat teks skill hanya bila izin lolos.
5. Catat giliran ke konteks terpusat dan tulis log standar.

Modul ini tidak menjalankan aksi perangkat dan tidak memanggil jaringan sendiri.
"""

import argparse
import json
import os
import shutil
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import tier_router  # noqa: E402
from agents import registry
from core import context_store, log_format

TIERS_PATH = BASE_DIR / "config" / "routing_tiers.json"


def load_tiers(path: Path | None = None) -> list[dict]:
    data = json.loads(Path(path or TIERS_PATH).read_text(encoding="utf-8-sig"))
    tiers = data.get("tiers")
    if not isinstance(tiers, list) or not tiers:
        raise ValueError("TIERS_EMPTY")
    return tiers


def _deny(reason: str, agent: str | None = None, attempts: list | None = None) -> dict:
    return {"ok": False, "reason": reason, "agent": agent,
            "attempts": attempts or [], "requires_approval": True}


def plan_turn(agent_name, skill, task, approve_api=False, env=None, tiers=None,
              which=shutil.which, ollama_check=tier_router.check_ollama,
              writer=None, context_path=None):
    """Susun satu giliran tanpa menjalankan aksi. Gagal-tertutup."""
    agent = registry.get_agent(agent_name)
    if agent is None:
        return _deny("AGENT_UNKNOWN", agent_name)

    allowed = [t for t in (load_tiers() if tiers is None else tiers)
               if t.get("tier") in agent.tiers]
    if not allowed:
        return _deny("TIER_NOT_ALLOWED", agent.name)

    route = tier_router.select_tier(
        allowed, approve_api, ollama_check=ollama_check, which=which,
        env=env if isinstance(env, dict) else os.environ,
    )
    chosen = route["selected"]
    tier_no = chosen.get("tier")

    assignment = registry.check_assignment(agent, skill, tier_no)
    if not assignment["ok"]:
        return _deny(assignment["reason"], agent.name, route["attempts"])

    skill_text = registry.skill_path(agent, skill).read_text(encoding="utf-8")
    summary = log_format.clean(task, 160)
    status = "PLANNED_FALLBACK" if route["fallback"] else "PLANNED"

    turn = {
        "agent": agent.name,
        "role": "assistant",
        "tier": tier_no,
        "skill": skill,
        "status": status,
        "summary": summary,
    }
    if context_path is not None:
        try:
            context_store.record_turn(turn, path=context_path)
        except ValueError as exc:
            return _deny(str(exc), agent.name, route["attempts"])

    extra = {
        "tier": tier_no,
        "model": chosen.get("model") or chosen.get("command") or "-",
        "fallback": route["fallback"],
    }
    write = writer or log_format.write_status
    line = write(status, agent.name, skill, summary, extra=extra)

    return {
        "ok": True,
        "reason": "TURN_PLANNED",
        "status": status,
        "agent": agent.name,
        "role": agent.role,
        "skill": skill,
        "tier": tier_no,
        "tier_name": chosen.get("name"),
        "tier_reason": route["reason"],
        "fallback": route["fallback"],
        "requires_approval": assignment["requires_approval"],
        "vision_allowed": assignment["vision_allowed"],
        "attempts": route["attempts"],
        "skill_chars": len(skill_text),
        "line": line,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Orkestrator Hermes (rencana giliran)")
    parser.add_argument("--agent", required=True, help="Nama agen: osso, oyyo, bell, gina")
    parser.add_argument("--skill", required=True, help="Nama skill tanpa .md")
    parser.add_argument("--task", required=True, help="Ringkasan tugas untuk log")
    parser.add_argument("--approve-api", action="store_true",
                        help="Izinkan tier API (butuh kunci di env)")
    args = parser.parse_args()

    plan = plan_turn(args.agent, args.skill, args.task, approve_api=args.approve_api)
    if not plan["ok"]:
        print(json.dumps(plan, ensure_ascii=False))
        return 1
    print(f"STATUS : {plan['status']}")
    print(f"AGEN   : {plan['agent']} ({plan['role']})")
    print(f"SKILL  : {plan['skill']} ({plan['skill_chars']} karakter)")
    print(f"TIER   : {plan['tier']} {plan['tier_name']} | {plan['tier_reason']}")
    print(f"IZIN   : aksi berdampak={plan['requires_approval']} | vision={plan['vision_allowed']}")
    print(f"LOG    : {plan['line']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
