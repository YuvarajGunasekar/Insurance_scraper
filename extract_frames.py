"""Extract frames from a video at a configurable time interval."""

from __future__ import annotations

import argparse
import pathlib

import cv2

from config.settings import PROJECT_ROOT


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Extract frames from a video at a fixed interval."
    )
    parser.add_argument("video_path", type=pathlib.Path, help="Path to the input video.")
    parser.add_argument(
        "--out-dir",
        type=pathlib.Path,
        default=PROJECT_ROOT / "screenshots" / "video_frames",
        help="Directory to write extracted frames.",
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=3.0,
        help="Seconds between extracted frames (must be > 0).",
    )
    args = parser.parse_args()

    if not args.video_path.is_file():
        parser.error(f"Video file does not exist: {args.video_path}")
    if args.interval <= 0:
        parser.error("--interval must be greater than 0.")

    out_dir = args.out_dir if args.out_dir.is_absolute() else (PROJECT_ROOT / args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    cap = cv2.VideoCapture(str(args.video_path))
    try:
        fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        duration = total_frames / fps
        print(f"Video duration: {duration:.1f}s, total frames: {total_frames}, fps: {fps}")

        interval_frames = max(1, int(round(fps * args.interval)))
        count = 0
        frame_idx = 0

        while cap.isOpened():
            ret, frame = cap.read()
            if not ret:
                break
            if frame_idx % interval_frames == 0:
                sec = int(frame_idx / fps)
                out_path = out_dir / f"frame_{sec:03d}s.jpg"
                cv2.imwrite(str(out_path), frame)
                count += 1
            frame_idx += 1

        print(f"Extracted {count} frames to {out_dir}")
    finally:
        cap.release()


if __name__ == "__main__":
    main()
