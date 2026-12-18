"""Penyimpanan password bot Owner Agent Oyyo (hash aman).

- File default: config/owner_password.json
- Simpan: PBKDF2-HMAC-SHA256 + salt acak, bukan teks polos.
- Verifikasi kompatibel dengan file lama berisi teks polos (key `password`),
  lalu otomatis di-upgrade ke hash saat verifikasi berhasil.
- Password tidak pernah ditulis ke log atau pesan.
"""

import datetime
import hashlib
import hmac
import json
import os
import secrets
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
PASSWORD_PATH = BASE_DIR / "config" / "owner_password.json"
ALGO = "pbkdf2_sha256"
ITERATIONS = 260000
SALT_BYTES = 16
MIN_LENGTH = 6
MAX_LENGTH = 128
WITA = datetime.timezone(datetime.timedelta(hours=8))
_PLAIN_KEYS = ("password", "plain_password", "owner_password", "passcode")


def _path(path=None) -> Path:
    return Path(path) if path else PASSWORD_PATH


def _load(path=None) -> dict:
    target = _path(path)
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save(data: dict, path=None) -> None:
    target = _path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=True, indent=2), encoding="utf-8")
    os.replace(tmp, target)


def hash_password(password: str, salt: bytes | None = None,
                  iterations: int = ITERATIONS) -> dict:
    raw = str(password or "").encode("utf-8")
    salt = salt if salt is not None else secrets.token_bytes(SALT_BYTES)
    digest = hashlib.pbkdf2_hmac("sha256", raw, salt, int(iterations))
    return {"algo": ALGO, "iterations": int(iterations),
            "salt": salt.hex(), "hash": digest.hex()}


def has_password(path=None) -> bool:
    data = _load(path)
    if data.get("hash") and data.get("salt"):
        return True
    return any(isinstance(data.get(k), str) and data.get(k) for k in _PLAIN_KEYS)


def verify_password(password: str, path=None) -> bool:
    data = _load(path)
    candidate = str(password or "")
    if not candidate:
        return False
    if data.get("hash") and data.get("salt"):
        try:
            salt = bytes.fromhex(str(data["salt"]))
            iterations = int(data.get("iterations") or ITERATIONS)
        except (ValueError, TypeError):
            return False
        expected = str(data.get("hash") or "")
        calc = hashlib.pbkdf2_hmac("sha256", candidate.encode("utf-8"),
                                   salt, iterations).hex()
        return hmac.compare_digest(calc, expected)
    for key in _PLAIN_KEYS:
        stored = data.get(key)
        if isinstance(stored, str) and stored:
            if hmac.compare_digest(candidate, stored):
                try:
                    set_password(candidate, path=path)
                except OSError:
                    pass
                return True
            return False
    return False


def validate_new_password(password: str) -> tuple:
    """Kembalikan (ok, pesan_bahasa_indonesia)."""
    value = str(password or "")
    if not value:
        return False, "Password baru tidak boleh kosong."
    if any(ch.isspace() for ch in value):
        return False, "Password baru tidak boleh ada spasi."
    if len(value) < MIN_LENGTH:
        return False, f"Password baru minimal {MIN_LENGTH} karakter."
    if len(value) > MAX_LENGTH:
        return False, f"Password baru maksimal {MAX_LENGTH} karakter."
    return True, ""


def set_password(password: str, path=None, now=None) -> dict:
    ok, message = validate_new_password(password)
    if not ok:
        return {"ok": False, "reason": "INVALID_PASSWORD", "message": message}
    payload = hash_password(password)
    moment = now or datetime.datetime.now(WITA)
    payload["updated"] = moment.strftime("%Y-%m-%d %H:%M WITA")
    try:
        _save(payload, path)
    except OSError:
        return {"ok": False, "reason": "SAVE_FAILED",
                "message": "Password gagal disimpan. Coba lagi."}
    return {"ok": True, "algo": payload["algo"], "updated": payload["updated"]}
