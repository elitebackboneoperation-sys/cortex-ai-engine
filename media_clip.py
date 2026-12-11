"""Alat potong klip dan ambil frame dari stream STB.

Uji tanpa kirim: alat ini tidak pernah mengirim media ke klien.
Contoh:
  python3 media_clip.py --source rtsp://127.0.0.1:8554/channel1 --seconds 12
  python3 media_clip.py --source ... --frames 3 --dry-run
"""

import argparse
import json
import shutil
from pathlib import Path

from core import media_clip, report_policy


def main() -> int:
    parser = argparse.ArgumentParser(description="Potong klip 10-15 detik & ambil frame")
    parser.add_argument("--source", required=True,
                        help="URL RTSP stream, misal rtsp://192.168.1.130:8554/channel1")
    parser.add_argument("--seconds", type=int, default=media_clip.DEFAULT_SECONDS,
                        help="Durasi klip. Wajib 10-15 detik.")
    parser.add_argument("--frames", type=int, default=0,
                        help="Jumlah frame. Maksimal 3. 0 berarti tidak ambil frame.")
    parser.add_argument("--gap", type=int, default=media_clip.DEFAULT_GAP,
                        help="Jarak antar frame dalam detik.")
    parser.add_argument("--out-dir", default=str(media_clip.CLIP_DIR),
                        help="Folder klip. Default reports/clips.")
    parser.add_argument("--frame-dir", default=str(media_clip.FRAME_DIR),
                        help="Folder frame. Default reports/frames.")
    parser.add_argument("--dry-run", action="store_true",
                        help="Hanya cetak rencana perintah. Tidak menjalankan ffmpeg.")
    args = parser.parse_args()

    policy = report_policy.load_policy()
    ffmpeg = shutil.which("ffmpeg")

    if args.dry_run:
        out = Path(args.out_dir) / f"clip-{args.seconds}s.mp4"
        plans = [media_clip.clip_command(ffmpeg or "ffmpeg", args.source, out, args.seconds)]
        if args.frames:
            plans.append(media_clip.frame_command(
                ffmpeg or "ffmpeg", args.source, args.frame_dir, args.frames, args.gap))
        print("DRY_RUN: ffmpeg tidak dijalankan, tidak ada kiriman ke klien.")
        for cmd in plans:
            print(" ".join(cmd))
        return 0

    result = media_clip.cut_clip(args.source, args.seconds,
                                 out_path=Path(args.out_dir) / f"clip-{args.seconds}s.mp4",
                                 policy=policy)
    print(json.dumps(result, ensure_ascii=False))
    if result.get("ok") and args.frames:
        frames = media_clip.grab_frames(args.source, args.frames,
                                        out_dir=Path(args.frame_dir),
                                        gap=args.gap, policy=policy)
        print(json.dumps(frames, ensure_ascii=False))
        return 0 if frames.get("ok") else 1
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
