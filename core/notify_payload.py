"""Skema & validasi payload notify_owner + rencana keputusan. TANPA pengiriman.

Kerangka saja. Modul ini TIDAK dipanggil oleh action_worker, TIDAK didaftarkan ke HANDLERS,
tidak membuka jaringan, tidak membaca env, dan tidak membaca berkas. Konfigurasi dan kill switch
diterima sebagai argumen, sehingga mudah diuji di memori.

Skema payload (docs/EXTERNAL_ACTIONS_SPEC.md bagian 4):
  event_id   : UUID v4 (36 karakter)
  camera_id  : ^[a-z0-9-]{3,32}$
  recipient  : alias penerima (diperiksa check_recipient_for_action)
  message    : teks dibangun dari data internal; maks 280 karakter; tidak dipotong diam-diam

Urutan rencana (plan_notify_owner):
  1. payload valid (skema, panjang, pola rahasia)   -> PAYLOAD_INVALID
  2. penerima & kamera di allowlist                  -> RECIPIENT_DENIED
  3. kill switch (ExternalConfig.enabled)            -> BLOCKED_KILL_SWITCH
  4. lolos semua                                     -> PLAN_READY_NO_HANDLER
     (tidak ada handler notify_owner, jadi tidak ada yang dikirim)
"""

import re
from dataclasses import dataclass

from core.external_config import ExternalConfig
from core.recipient_allowlist import check_recipient_for_action

MAX_MESSAGE_CHARS = 280
REQUIRED_FIELDS = ("event_id", "camera_id", "recipient", "message")

UUID4_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
CAMERA_RE = re.compile(r"^[a-z0-9-]{3,32}$")

# Pola yang tidak boleh muncul di pesan: token, password, isi kunci, path berkas.
SECRET_PATTERNS = [
    re.compile(p, re.IGNORECASE)
    for p in (
        r"token\s*[=:]",
        r"password",
        r"-----BEGIN ",
        r"\b[A-Za-z]:\\",
        r"/root/|/home/",
    )
]

R_MISSING = "MISSING_FIELD"
R_NOT_DICT = "PAYLOAD_NOT_OBJECT"
R_EVENT_ID = "BAD_EVENT_ID"
R_CAMERA = "BAD_CAMERA_ID"
R_MSG_TYPE = "MESSAGE_NOT_STRING"
R_MSG_EMPTY = "MESSAGE_EMPTY"
R_MSG_LONG = "MESSAGE_TOO_LONG"
R_MSG_SECRET = "MESSAGE_SECRET_PATTERN"


@dataclass(frozen=True)
class PayloadCheck:
    ok: bool
    reasons: tuple = ()


@dataclass(frozen=True)
class NotifyPlan:
    status: str
    reasons: tuple = ()


def validate_notify_payload(payload: object) -> PayloadCheck:
    if not isinstance(payload, dict):
        return PayloadCheck(False, (R_NOT_DICT,))
    missing = [f for f in REQUIRED_FIELDS if f not in payload]
    if missing:
        return PayloadCheck(False, (R_MISSING,))

    reasons: list[str] = []
    event_id = payload["event_id"]
    if not isinstance(event_id, str) or not UUID4_RE.match(event_id):
        reasons.append(R_EVENT_ID)

    camera = payload["camera_id"]
    if not isinstance(camera, str) or not CAMERA_RE.match(camera):
        reasons.append(R_CAMERA)

    message = payload["message"]
    if not isinstance(message, str):
        reasons.append(R_MSG_TYPE)
    else:
        if not message.strip():
            reasons.append(R_MSG_EMPTY)
        if len(message) > MAX_MESSAGE_CHARS:
            reasons.append(R_MSG_LONG)  # ditolak, tidak dipotong diam-diam
        if any(p.search(message) for p in SECRET_PATTERNS):
            reasons.append(R_MSG_SECRET)

    return PayloadCheck(not reasons, tuple(dict.fromkeys(reasons)))


def plan_notify_owner(payload: object, config: dict, cfg: ExternalConfig) -> NotifyPlan:
    """Keputusan TANPA pengiriman. Tidak memanggil handler dan tidak menyentuh jaringan."""
    pc = validate_notify_payload(payload)
    if not pc.ok:
        return NotifyPlan("PAYLOAD_INVALID", pc.reasons)
    rc = check_recipient_for_action(config, payload["recipient"], payload["camera_id"])
    if not rc.ok:
        return NotifyPlan("RECIPIENT_DENIED", tuple(rc.reasons))
    if not cfg.enabled:
        return NotifyPlan("BLOCKED_KILL_SWITCH", (cfg.reason,))
    return NotifyPlan("PLAN_READY_NO_HANDLER", ())
