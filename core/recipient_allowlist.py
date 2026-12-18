"""Validasi allowlist penerima aksi eksternal (config/external_actions.json -> recipients).

Kerangka saja. Modul ini TIDAK dipanggil oleh action_worker dan TIDAK membaca
environment variable. Nomor telepon tidak pernah disimpan atau dicetak di sini.

Aturan (docs/EXTERNAL_ACTIONS_SPEC.md bagian 11.3):
- alias: ^[a-z0-9-]{2,32}$, unik.
- channel: harus ada di channels_allowed.
- number_ref: hanya format env:<NAMA_VARIABEL>. Nilai nomor tidak dibaca di sini.
- allowed_cameras: daftar camera_id ^[a-z0-9-]{3,32}$. Kosong berarti tidak ada kamera.

Kode kesalahan dikembalikan sebagai string tetap, tanpa isi data sensitif.
"""

import re
from dataclasses import dataclass, field

ALIAS_RE = re.compile(r"^[a-z0-9-]{2,32}$")
CAMERA_RE = re.compile(r"^[a-z0-9-]{3,32}$")
NUMBER_REF_RE = re.compile(r"^env:[A-Z_][A-Z0-9_]*$")

REASON_NOT_LIST = "RECIPIENTS_NOT_LIST"
REASON_NOT_OBJECT = "RECIPIENT_NOT_OBJECT"
REASON_BAD_ALIAS = "BAD_ALIAS"
REASON_DUP_ALIAS = "DUPLICATE_ALIAS"
REASON_CHANNEL = "CHANNEL_NOT_ALLOWED"
REASON_NUMBER_REF = "BAD_NUMBER_REF"
REASON_CAMERAS = "BAD_ALLOWED_CAMERAS"
REASON_NOT_ALLOWED = "RECIPIENT_NOT_ALLOWED"


@dataclass(frozen=True)
class RecipientCheck:
    ok: bool
    reasons: tuple = field(default_factory=tuple)


def validate_recipients(config: dict) -> RecipientCheck:
    """Periksa seluruh blok recipients terhadap channels_allowed. Tidak mengakses jaringan."""
    recipients = config.get("recipients", [])
    channels = set(config.get("channels_allowed", []))
    if not isinstance(recipients, list):
        return RecipientCheck(False, (REASON_NOT_LIST,))

    reasons: list[str] = []
    seen: set[str] = set()
    for entry in recipients:
        if not isinstance(entry, dict):
            reasons.append(REASON_NOT_OBJECT)
            continue
        alias = entry.get("alias")
        if not isinstance(alias, str) or not ALIAS_RE.match(alias):
            reasons.append(REASON_BAD_ALIAS)
        elif alias in seen:
            reasons.append(REASON_DUP_ALIAS)
        else:
            seen.add(alias)
        if entry.get("channel") not in channels:
            reasons.append(REASON_CHANNEL)
        ref = entry.get("number_ref")
        if not isinstance(ref, str) or not NUMBER_REF_RE.match(ref):
            reasons.append(REASON_NUMBER_REF)
        cams = entry.get("allowed_cameras", [])
        if not isinstance(cams, list) or not all(
            isinstance(c, str) and CAMERA_RE.match(c) for c in cams
        ):
            reasons.append(REASON_CAMERAS)

    unique = tuple(dict.fromkeys(reasons))
    return RecipientCheck(not unique, unique)


def is_recipient_allowed(config: dict, alias: str, camera_id: str) -> RecipientCheck:
    """True jika alias terdaftar dan camera_id termasuk allowed_cameras-nya."""
    for entry in config.get("recipients", []):
        if isinstance(entry, dict) and entry.get("alias") == alias:
            cams = entry.get("allowed_cameras", [])
            if isinstance(cams, list) and camera_id in cams:
                return RecipientCheck(True, ())
            break
    return RecipientCheck(False, (REASON_NOT_ALLOWED,))


def check_recipient_for_action(config: dict, alias: str, camera_id: str) -> RecipientCheck:
    """Lapisan rencana validasi penerima untuk aksi eksternal (spec bagian 4, butir 2-4).

    Urutan: (1) struktur blok recipients harus valid, (2) alias + camera_id harus ada di allowlist.
    Tidak membaca environment variable, tidak membuka berkas, tidak ada jaringan.
    Belum dipanggil oleh action_worker: integrasi dilakukan bersama handler notify_owner.
    """
    structure = validate_recipients(config)
    if not structure.ok:
        return RecipientCheck(False, structure.reasons)
    return is_recipient_allowed(config, alias, camera_id)
