import json
import os
import shutil
import time
from datetime import datetime
from pathlib import Path

# Folder kerja jembatan. Skrip ini bisa dijalankan dari mana saja;
# BASE_DIR selalu mengikuti lokasi folder buffy-bridge tempat skrip berada.
BASE_DIR = str(Path(__file__).resolve().parent)
INBOX_FILE = os.path.join(BASE_DIR, "inbox", "paula_correction.json")
OUTBOX_FILE = os.path.join(BASE_DIR, "outbox", "latest_result.md")
ARCHIVE_DIR = os.path.join(BASE_DIR, "archive")
LOG_FILE = os.path.join(BASE_DIR, "logs", "bridge.log")

for folder in [
    os.path.join(BASE_DIR, "inbox"),
    os.path.join(BASE_DIR, "outbox"),
    ARCHIVE_DIR,
    os.path.join(BASE_DIR, "logs"),
]:
    os.makedirs(folder, exist_ok=True)

last_processed_id = None


def write_log(message: str):
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{timestamp}] {message}"
    print(line)
    with open(LOG_FILE, "a", encoding="utf-8") as log:
        log.write(line + "\n")


def dispatch_to_buffy(payload: dict):
    """Teruskan revisi ke Buffy.

    Integrasi aktual bisa ditambahkan nanti tanpa mengubah alur utama:
    - Opsi 1: HTTP POST ke endpoint API lokal Buffy.
    - Opsi 2: tulis ke antrean khusus yang dipantau engine Buffy.
    """
    write_log(f"Meneruskan revisi {payload.get('task_id')} ke Buffy...")
    write_log(f"Arahan Pengguna: {payload.get('user_direction')}")
    write_log(f"Audit Paula: {payload.get('paula_audit')}")

    # Contoh jika menggunakan endpoint lokal Buffy (aktifkan & sesuaikan port):
    # import urllib.request
    # req = urllib.request.Request(
    #     "http://127.0.0.1:8000/api/buffy/revise",
    #     data=json.dumps(payload).encode("utf-8"),
    #     headers={"Content-Type": "application/json"},
    #     method="POST",
    # )
    # urllib.request.urlopen(req, timeout=10)


write_log("Buffy-Paula Bridge Watcher aktif memantau inbox...")

while True:
    if os.path.exists(INBOX_FILE):
        try:
            with open(INBOX_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)

            task_id = data.get("task_id")
            status = data.get("status")
            needs_approval = data.get("requires_user_approval", True)
            is_approved = data.get("approved_by_user", False)

            if task_id and task_id != last_processed_id and status == "needs_revision":
                if needs_approval and not is_approved:
                    write_log(
                        f"Task {task_id} ditahan: menunggu persetujuan eksplisit pemilik."
                    )
                else:
                    dispatch_to_buffy(data)
                    last_processed_id = task_id

                    archived_file = os.path.join(ARCHIVE_DIR, f"{task_id}.json")
                    shutil.move(INBOX_FILE, archived_file)
                    write_log(f"Task {task_id} selesai diteruskan & diarsipkan.")
        except Exception as exc:
            write_log(f"Error memproses inbox: {exc}")

    time.sleep(3)
