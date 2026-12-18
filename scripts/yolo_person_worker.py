"""Worker YOLO11n (person) untuk CortexCam.

Membaca stream RTSP (go2rtc di STB), deteksi class 'person', filter jam malam &
zona ROI, lalu kirim snapshot (bounding box) ke Telegram dengan cooldown.
Jalankan dengan pythonw.exe (silent). Konfigurasi: config/yolo_detection.json.
"""
import json
import os
import sys
import time
import urllib.request
from datetime import datetime, time as dtime
from pathlib import Path

import cv2
import numpy as np
from ultralytics import YOLO

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Muat .env CortexCam (TELEGRAM_BOT_TOKEN dll.)
for _env in (ROOT / ".env", ROOT.parent / ".env"):
    try:
        if _env.exists():
            for line in _env.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, val = line.partition("=")
                key = key.strip()
                val = val.strip().strip('"').strip("'")
                if key and key not in os.environ:
                    os.environ[key] = val
    except Exception:
        pass

from core.telegram_client import TelegramClient

CONFIG_PATH = ROOT / "config" / "yolo_detection.json"
LOG_PATH = ROOT / "logs" / "yolo_worker.log"


def log(msg: str) -> None:
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with LOG_PATH.open("a", encoding="utf-8") as f:
            f.write(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n")
    except Exception:
        pass


def load_config() -> dict:
    try:
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception as e:
        log(f"config load error: {e}")
        return {"enabled": False}


def in_night_window(now: datetime, cfg: dict) -> bool:
    nm = cfg.get("night_mode", {})
    if not nm.get("enabled", False):
        return True
    try:
        start = dtime.fromisoformat(nm.get("start", "22:00"))
        end = dtime.fromisoformat(nm.get("end", "06:00"))
    except Exception:
        return True
    t = now.timetz().replace(tzinfo=None) if now.tzinfo else now.time()
    if start <= end:
        return start <= t <= end
    return t >= start or t <= end


def point_in_roi(cx: int, cy: int, polygon: list) -> bool:
    pts = np.array(polygon, dtype=np.int32)
    return cv2.pointPolygonTest(pts, (float(cx), float(cy)), False) >= 0


def bbox_intersects_roi(x1, y1, x2, y2, polygon) -> bool:
    pts = np.array(polygon, dtype=np.int32)
    # cek center + sudut bbox
    for (px, py) in ((x1, y1), (x2, y1), (x1, y2), (x2, y2),
                     ((x1 + x2) // 2, (y1 + y2) // 2)):
        if cv2.pointPolygonTest(pts, (float(px), float(py)), False) >= 0:
            return True
    return False


def send_webhook(url: str) -> None:
    if not url:
        return
    try:
        urllib.request.urlopen(url, timeout=5).read()
    except Exception as e:
        log(f"webhook error: {e}")


def main() -> None:
    cfg = load_config()
    if not cfg.get("enabled", False):
        log("YOLO worker disabled by config. Exit.")
        return

    camera_name = cfg.get("camera_name", "cam")
    rtsp_url = cfg.get("rtsp_url", "")
    model_name = cfg.get("model", "yolo11n.pt")
    imgsz = int(cfg.get("imgsz", 320))
    conf = float(cfg.get("conf", 0.4))
    target_fps = float(cfg.get("target_fps", 1.5))
    cooldown = int(cfg.get("cooldown_seconds", 60))
    roi_cfg = cfg.get("roi", {})
    roi_enabled = bool(roi_cfg.get("enabled", False))
    roi_poly = roi_cfg.get("polygon", [])
    webhook_cfg = cfg.get("webhook", {})
    webhook_enabled = bool(webhook_cfg.get("enabled", False))
    webhook_url = webhook_cfg.get("url", "")
    chat_id = cfg.get("telegram_chat_id") or os.environ.get("TELEGRAM_OWNER_CHAT_ID", "")
    snapshot_dir = ROOT / cfg.get("snapshot_dir", "snapshots/yolo")
    snapshot_dir.mkdir(parents=True, exist_ok=True)

    log(f"start camera={camera_name} url={rtsp_url} imgsz={imgsz} fps={target_fps}")

    try:
        model = YOLO(str(ROOT / model_name) if (ROOT / model_name).exists() else model_name)
    except Exception as e:
        log(f"model load error: {e}")
        return

    tg = TelegramClient()  # token dari env TELEGRAM_BOT_TOKEN
    last_alert = 0.0
    frame_interval = 1.0 / max(0.1, target_fps)

    cap = None
    reconnect_delay = 5
    while True:
        if cap is None or not cap.isOpened():
            log("opening stream...")
            cap = cv2.VideoCapture(rtsp_url, cv2.CAP_FFMPEG)
            cap.set(cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, 10000)
            cap.set(cv2.CAP_PROP_READ_TIMEOUT_MSEC, 10000)
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            if not cap.isOpened():
                log("stream open failed, retry")
                time.sleep(reconnect_delay)
                continue
            log("stream opened")

        t0 = time.time()
        ok, frame = cap.read()
        if not ok or frame is None:
            log("frame read failed, reconnect")
            try:
                cap.release()
            except Exception:
                pass
            cap = None
            time.sleep(reconnect_delay)
            continue

        try:
            results = model.predict(frame, classes=[0], imgsz=imgsz, conf=conf, verbose=False)
        except Exception as e:
            log(f"predict error: {e}")
            time.sleep(frame_interval)
            continue

        persons = []
        for r in results:
            if r.boxes is None:
                continue
            for b in r.boxes:
                x1, y1, x2, y2 = [int(v) for v in b.xyxy[0].tolist()]
                cx, cy = (x1 + x2) // 2, (y1 + y2) // 2
                if roi_enabled and roi_poly:
                    if not bbox_intersects_roi(x1, y1, x2, y2, roi_poly):
                        continue
                persons.append((x1, y1, x2, y2, cx, cy))

        if persons:
            now = datetime.now()
            if in_night_window(now, cfg):
                if (time.time() - last_alert) >= cooldown:
                    # gambar bbox
                    annotated = frame.copy()
                    for (x1, y1, x2, y2, cx, cy) in persons:
                        cv2.rectangle(annotated, (x1, y1), (x2, y2), (0, 0, 255), 2)
                        cv2.putText(annotated, "person", (x1, max(15, y1 - 5)),
                                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 255), 1)
                    snap_name = f"{camera_name}_{now.strftime('%Y%m%d_%H%M%S')}.jpg"
                    snap_path = snapshot_dir / snap_name
                    cv2.imwrite(str(snap_path), annotated, [cv2.IMWRITE_JPEG_QUALITY, 80])
                    caption = (f"[CortexCam YOLO] Person terdeteksi\n"
                               f"Kamera: {camera_name}\n"
                               f"Waktu: {now.strftime('%Y-%m-%d %H:%M:%S')}\n"
                               f"Jumlah: {len(persons)}")
                    if chat_id:
                        try:
                            res = tg.send_photo(chat_id, str(snap_path), caption=caption)
                            log(f"telegram send: {res.get('ok')}")
                        except Exception as e:
                            log(f"telegram error: {e}")
                    if webhook_enabled:
                        send_webhook(webhook_url)
                    last_alert = time.time()
                    log(f"alert sent persons={len(persons)}")
            else:
                log(f"person detected ({len(persons)}) but outside active hours")

        elapsed = time.time() - t0
        sleep_for = frame_interval - elapsed
        if sleep_for > 0:
            time.sleep(sleep_for)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except Exception as e:
        log(f"fatal: {e}")
