import os
import subprocess
import sys

DVR_IP = os.getenv("DVR_IP", "192.168.1.132")
PORT = os.getenv("DVR_RTSP_PORT", "554")
USER = os.getenv("RTSP_USER", "")
PASS = os.getenv("RTSP_PASS", "")

PATHS = [
    "/Streaming/Channels/101",
    "/h264/ch1/main/av_stream",
    "/ISAPI/Streaming/channels/101",
    "/cam/realmonitor?channel=1&subtype=0",
]

FFPROBE = os.getenv("FFPROBE", "ffprobe")


def probe(url: str) -> bool:
    try:
        r = subprocess.run(
            [FFPROBE, "-rtsp_transport", "tcp", "-v", "error",
             "-show_streams", "-i", url],
            capture_output=True, text=True, timeout=12,
        )
        return r.returncode == 0 and "codec" in (r.stdout + r.stderr).lower()
    except Exception:
        return False


def main() -> int:
    if not USER or not PASS:
        print("RTSP_USER atau RTSP_PASS belum diset. Set env dulu.")
        return 2

    ok_any = False
    for path in PATHS:
        url = f"rtsp://{USER}:{PASS}@{DVR_IP}:{PORT}{path}"
        status = "OK" if probe(url) else "GAGAL"
        if status == "OK":
            ok_any = True
        print(f"{status}: {DVR_IP}{path}")

    if not ok_any:
        print("Semua path gagal. Aktifkan RTSP/ONVIF di menu DVR, lalu coba lagi.")
        return 1
    print("Ada path yang berhasil. Catat path ke config/endpoints.json.")
    return 0


if __name__ == "__main__":
    sys.exit(main())