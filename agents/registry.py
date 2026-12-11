"""Registry agen Hermes: siapa boleh pakai skill apa, di tier berapa.

Aturan:
- Fail-closed. Nama agen tak dikenal, skill di luar daftar, atau tier di luar
  izin berarti ditolak, bukan ditebak.
- `can_execute=False` tidak menambah izin apa pun. Agen dengan
  `can_execute=True` tetap wajib lolos `core.guard.decide()` untuk aksi
  berdampak. Registry ini tidak menjalankan aksi dan tidak memanggil jaringan.
- Semua path dibangun dari BASE_DIR, bukan path absolut.
"""

import json
import re
from dataclasses import dataclass
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
AGENTS_PATH = BASE_DIR / "config" / "agents.json"
SKILLS_DIR = BASE_DIR / "skills"

NAME_RE = re.compile(r"^[a-z][a-z0-9-]{1,23}$")
SKILL_RE = re.compile(r"^[a-z0-9-]{3,40}$")
KNOWN_TIERS = frozenset({1, 2, 3, 4})
KNOWN_ROLES = frozenset({"router", "failover-runner", "executor", "coding-emergency"})


@dataclass(frozen=True)
class Agent:
    name: str
    role: str
    description: str
    skills: tuple[str, ...]
    tiers: tuple[int, ...]
    can_execute: bool
    vision_allowed: bool = False
    avatar_file: str | None = None


class RegistryError(ValueError):
    """Konfigurasi agen tidak sah. Selalu gagal-tertutup."""


def _as_str(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise RegistryError(f"FIELD_INVALID:{field}")
    return value.strip()


def _build(raw: object, skills_dir: Path) -> Agent:
    if not isinstance(raw, dict):
        raise RegistryError("AGENT_NOT_OBJECT")
    name = _as_str(raw.get("name"), "name")
    if not NAME_RE.match(name):
        raise RegistryError(f"NAME_INVALID:{name}")
    role = _as_str(raw.get("role"), "role")
    if role not in KNOWN_ROLES:
        raise RegistryError(f"ROLE_UNKNOWN:{name}:{role}")

    skills_raw = raw.get("skills")
    if not isinstance(skills_raw, list) or not skills_raw:
        raise RegistryError(f"SKILLS_EMPTY:{name}")
    skills: list[str] = []
    for item in skills_raw:
        skill = _as_str(item, "skills")
        if not SKILL_RE.match(skill):
            raise RegistryError(f"SKILL_NAME_INVALID:{name}:{skill}")
        if not (skills_dir / f"{skill}.md").exists():
            raise RegistryError(f"SKILL_FILE_MISSING:{name}:{skill}")
        skills.append(skill)

    tiers_raw = raw.get("tiers")
    if not isinstance(tiers_raw, list) or not tiers_raw:
        raise RegistryError(f"TIERS_EMPTY:{name}")
    tiers: list[int] = []
    for item in tiers_raw:
        if isinstance(item, bool) or not isinstance(item, int) or item not in KNOWN_TIERS:
            raise RegistryError(f"TIER_INVALID:{name}:{item}")
        tiers.append(item)

    can_execute = raw.get("can_execute", False)
    if not isinstance(can_execute, bool):
        raise RegistryError(f"CAN_EXECUTE_INVALID:{name}")

    vision_allowed = raw.get("vision_allowed", False)
    if not isinstance(vision_allowed, bool):
        raise RegistryError(f"VISION_FLAG_INVALID:{name}")

    avatar_file = raw.get("avatar_file", None)
    if avatar_file is not None:
        avatar_file = _as_str(avatar_file, "avatar_file")

    return Agent(
        name=name,
        role=role,
        description=_as_str(raw.get("description", "-"), "description"),
        skills=tuple(skills),
        tiers=tuple(sorted(set(tiers))),
        can_execute=can_execute,
        vision_allowed=vision_allowed,
        avatar_file=avatar_file,
    )


def load_agents(path: Path | None = None, skills_dir: Path | None = None) -> dict[str, Agent]:
    """Baca dan validasi seluruh registry. Gagal berarti exception, bukan diam."""
    target = Path(path) if path else AGENTS_PATH
    skills_root = Path(skills_dir) if skills_dir else SKILLS_DIR
    try:
        data = json.loads(target.read_text(encoding="utf-8-sig"))
    except FileNotFoundError as exc:
        raise RegistryError("CONFIG_MISSING") from exc
    except json.JSONDecodeError as exc:
        raise RegistryError("CONFIG_INVALID_JSON") from exc
    if not isinstance(data, dict) or not isinstance(data.get("agents"), list):
        raise RegistryError("CONFIG_INVALID_STRUCTURE")
    if not data["agents"]:
        raise RegistryError("CONFIG_EMPTY")

    agents: dict[str, Agent] = {}
    for raw in data["agents"]:
        agent = _build(raw, skills_root)
        if agent.name in agents:
            raise RegistryError(f"DUPLICATE_AGENT:{agent.name}")
        agents[agent.name] = agent
    return agents


def get_agent(name: str, path: Path | None = None, skills_dir: Path | None = None) -> Agent | None:
    """Ambil satu agen. Tidak dikenal berarti None, bukan agen default."""
    if not isinstance(name, str):
        return None
    return load_agents(path, skills_dir).get(name.strip().lower())


def check_assignment(agent: Agent | None, skill: str, tier: int,
                     skills_dir: Path | None = None) -> dict:
    """Periksa apakah agen boleh memakai skill ini di tier ini."""
    root = Path(skills_dir) if skills_dir else SKILLS_DIR
    if agent is None:
        return {"ok": False, "reason": "AGENT_UNKNOWN"}
    if not isinstance(skill, str) or skill not in agent.skills:
        return {"ok": False, "reason": "SKILL_NOT_ALLOWED"}
    if not (root / f"{skill}.md").exists():
        return {"ok": False, "reason": "SKILL_FILE_MISSING"}
    if isinstance(tier, bool) or not isinstance(tier, int) or tier not in agent.tiers:
        return {"ok": False, "reason": "TIER_NOT_ALLOWED"}
    return {
        "ok": True,
        "reason": "ALLOWED",
        "requires_approval": agent.can_execute,
        "vision_allowed": agent.vision_allowed,
    }


def skill_path(agent: Agent | None, skill: str, skills_dir: Path | None = None) -> Path:
    """Path skill yang boleh dibaca agen ini. Selain itu: RegistryError."""
    root = Path(skills_dir) if skills_dir else SKILLS_DIR
    if agent is None:
        raise RegistryError("AGENT_UNKNOWN")
    if not isinstance(skill, str) or skill not in agent.skills:
        raise RegistryError("SKILL_NOT_ALLOWED")
    path = root / f"{skill}.md"
    if not path.exists():
        raise RegistryError("SKILL_FILE_MISSING")
    return path


def list_agents(path: Path | None = None, skills_dir: Path | None = None) -> list[str]:
    return sorted(load_agents(path, skills_dir))
