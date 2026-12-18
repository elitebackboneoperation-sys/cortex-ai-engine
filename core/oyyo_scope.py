"""Penjaga ruang lingkup percakapan Agent Oyyo.

Tujuan:
- Percakapan dibatasi pada layanan EBO CortexCam: status CCTV, log deteksi,
  permintaan media, pause/stop sementara, bantuan ringan perangkat.
- Topik yang ditolak: SARA/ujaran kebencian, aktivitas ilegal, perubahan sistem/konfigurasi/file, dan data klien/lokasi lain. Percakapan umum (kabar, cuaca, waktu, tips keamanan, penjelasan laporan) diizinkan.
- Nada selalu sopan dan netral. Modul ini tidak membuka jaringan dan tidak
  memanggil model bahasa.

Keluaran: {"allowed": bool, "reason": str, "reply": str}
"""

import re

OFF_TOPIC = (
    "sara", "kafir", "penistaan", "rasial", "rasis", "ujaran kebencian",
    "bunuh", "bom", "narkoba", "judi", "togel",
    "password", "kredensial", "credential", "api key", "token akses",
    "config", "konfigurasi", "restart service", "reboot", "sudo",
    "jalankan perintah", "eksekusi", "modifikasi sistem", "ubah sistem", "ganti sistem",
    "data klien lain", "klien lain", "site lain", "password klien lain",
)

CORE_SERVICE_WORDS = (
    "status", "kamera", "cctv", "api", "air", "banjir", "kenaikan", "foto",
    "photo", "snapshot", "video", "klip", "clip", "pause", "jeda", "rekam",
    "laporan", "deteksi", "stream", "rtsp", "kondisi", "sehat", "log",
)

RUDE_WORDS = ("bangsat", "anjing", "monyet", "goblok", "idiot", "bodoh")

SCOPE_REPLY = (
    "Mohon maaf Bapak/Ibu, saya hanya membantu urusan layanan EBO CortexCam: "
    "status CCTV, log deteksi, permintaan foto/klip, jeda kamera, dan bantuan "
    "ringan perangkat. Ada yang bisa saya bantu soal kamera atau laporan?"
)
RUDENESS_REPLY = (
    "Mohon maaf Bapak/Ibu, saya perlu menjaga percakapan tetap sopan. "
    "Saya siap membantu urusan kamera dan laporan EBO CortexCam."
)
OTHER_CLIENT_REPLY = (
    "Mohon maaf, data klien lain tidak dapat saya bagikan. "
    "Saya hanya bisa membantu data site Anda sendiri."
)


def _hits(text: str, words) -> bool:
    """Cocokkan frasa utuh agar 'keras' tidak dianggap 'ras'."""
    low = (text or "").lower()
    for word in words:
        if re.search(rf"(?<![a-z]){re.escape(word)}(?![a-z])", low):
            return True
    return False


def is_off_topic(text: str) -> bool:
    return _hits(text, OFF_TOPIC)


def is_core_topic(text: str) -> bool:
    return _hits(text, CORE_SERVICE_WORDS)


def is_rude(text: str) -> bool:
    return _hits(text, RUDE_WORDS)


def asks_other_client(text: str) -> bool:
    return _hits(text, ("klien lain", "site lain", "client lain", "data klien lain"))



PASSWORD_CHANGE_WORDS = (
    "ganti password", "ubah password", "reset password", "password baru",
    "ganti kredensial", "ubah kredensial", "kata sandi baru", "ganti kata sandi",
    "ubah kata sandi", "reset kata sandi",
)


def is_password_change_request(text: str) -> bool:
    low = (text or "").lower()
    return any(w in low for w in PASSWORD_CHANGE_WORDS)


def check(text: str) -> dict:
    """Periksa satu pesan. `allowed=False` berarti tolak dengan `reply`."""
    raw = (text or "").strip()
    if not raw:
        return {"allowed": False, "reason": "EMPTY", "reply": "Pesan kosong."}
    if is_rude(raw):
        return {"allowed": False, "reason": "RUDE", "reply": RUDENESS_REPLY}
    if asks_other_client(raw):
        return {"allowed": False, "reason": "OTHER_CLIENT", "reply": OTHER_CLIENT_REPLY}
    if is_password_change_request(raw):
        return {"allowed": True, "reason": "PASSWORD_CHANGE", "reply": ""}
    if is_off_topic(raw):
        return {"allowed": False, "reason": "OFF_TOPIC", "reply": SCOPE_REPLY}
    if is_core_topic(raw):
        return {"allowed": True, "reason": "IN_SCOPE", "reply": ""}
    return {"allowed": True, "reason": "FREE_CHAT", "reply": ""}


def greeting(part: str) -> str:
    """Sapaan sesuai waktu: pagi/siang/sore/malam."""
    table = {
        "pagi": "Selamat pagi",
        "siang": "Selamat siang",
        "sore": "Selamat sore",
        "malam": "Selamat malam",
    }
    return table.get(str(part or "").lower(), "Selamat datang")
