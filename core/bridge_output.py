"""Jembatan output Buffy -> Paula.

Modul ini hanya menulis teks ke C:\\buffy-bridge\\outbox\\latest_result.md
bila folder jembatan tersedia. Jika folder tidak ada, fungsi tidak melakukan
apa-apa agar runtime tetap aman.
"""

from pathlib import Path

BRIDGE_OUTBOX = Path(r"C:\buffy-bridge\outbox\latest_result.md")


def write_latest_result(text: str) -> bool:
    """Tulis hasil kerja terbaru Buffy ke jembatan. Kembalikan True bila berhasil."""
    try:
        BRIDGE_OUTBOX.parent.mkdir(parents=True, exist_ok=True)
        BRIDGE_OUTBOX.write_text(str(text) + "\n", encoding="utf-8")
        return True
    except OSError:
        return False
