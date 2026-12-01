"""把一段本地舞蹈视频导入成「摄像头录制」的练习回放。

应用里的 History 存的是练习录制：逐帧 JPEG + 逐帧骨架 + 逐帧人物掩码，
回放页据此画骨架、投影阴影、并按教学视频同一时刻的骨架算相似度。

这个脚本把已经拍好的视频按同样的目录结构写进去：
  sessions/<id>/frames/NNNNN.jpg   摄像头画面（长边 480，质量接近前端抓帧）
  sessions/<id>/poses.json         逐帧骨架
  sessions/<id>/masks.bin          逐帧 160×160 PNG 掩码（uint32 长度前缀）
  sessions/<id>/meta.json          元数据（教学视频 id / 对齐起点 / 时长 / 帧率）

用法（在本仓库根目录）：
  backend/.venv/Scripts/python.exe tools/import_session.py \
      --video D:\\take1.mp4 --teach-video 39182f8bdb23 \
      --title "古风燃脂 第一课" --teach-start 0
"""

from __future__ import annotations

import argparse
import json
import math
import struct
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import cv2

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.config import POSE_SMOOTH, RECORD_FPS, SESSION_DIR  # noqa: E402
from app.services import pose_engine as pose_engine_mod  # noqa: E402
from app.services.onnx_pose.engine import OnnxPoseEngine  # noqa: E402
from app.services.pose_engine import PoseStabilizer  # noqa: E402

LONG_SIDE = 480
JPEG_QUALITY = 62
# 送进姿态网络的分辨率。回放画面存 480 长边就够了，但「存多大」和「算多准」是两件事：
# 全身都在画面里、离镜头又远的视频（舞蹈教室、客厅全景），按 480 送进去人只有一百多像素高，
# 检测框和关节都会飘——膝盖/脚踝经常落到空气或者天花板上。原始分辨率送进去明显更准。
DETECT_LONG_SIDE = 1280


class FrameClock:
    """把稳定器里的墙钟换成「按帧步进」的虚拟时钟。

    在线录制时帧是随真实时间进来的；离线导入一秒钟能跑几十帧，
    若继续用 perf_counter，0.5 秒的补帧窗口会横跨上百帧，骨架会粘住不动。
    """

    def __init__(self, fps: float) -> None:
        self._t = 0.0
        self._step = 1.0 / max(fps, 1.0)

    def advance(self) -> None:
        self._t += self._step

    def perf_counter(self) -> float:
        return self._t

    def monotonic(self) -> float:
        return self._t

    def time(self) -> float:
        return self._t


def resize_frame(frame, long_side: int = LONG_SIDE):
    h, w = frame.shape[:2]
    scale = min(1.0, long_side / max(w, h))
    if scale >= 1.0:
        return frame
    return cv2.resize(frame, (int(round(w * scale)), int(round(h * scale))), interpolation=cv2.INTER_AREA)


def leg_coverage(pose) -> int:
    """返回这一帧里「髋-膝-踝」两端都可信的腿有几条（0~2），用来衡量识别质量。"""
    if not pose:
        return 0
    count = 0
    for knee, ankle in ((25, 27), (26, 28)):
        if pose[knee][3] > 0.3 and pose[ankle][3] > 0.3:
            count += 1
    return count


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", required=True, help="源视频路径")
    ap.add_argument("--teach-video", default="39182f8bdb23", help="教学视频 id（决定相似度的参考骨架）")
    ap.add_argument("--title", default="古风燃脂 第一课")
    ap.add_argument("--teach-start", type=float, default=0.0)
    ap.add_argument("--teach-rate", type=float, default=1.0)
    ap.add_argument("--fps", type=float, default=0.0, help="落盘帧率，默认取 RECORD_FPS")
    ap.add_argument("--segment-index", type=int, default=0)
    ap.add_argument("--segment-start", type=float, default=None)
    ap.add_argument("--segment-end", type=float, default=None)
    ap.add_argument("--max-seconds", type=float, default=0.0)
    ap.add_argument(
        "--detect-long-side",
        type=float,
        default=DETECT_LONG_SIDE,
        help="送进姿态网络的长边像素（0 = 原始分辨率）。默认 1280，明显比按 480 送更准",
    )
    args = ap.parse_args()

    fps = args.fps or float(RECORD_FPS)
    src = cv2.VideoCapture(args.video)
    if not src.isOpened():
        raise SystemExit(f"打不开视频：{args.video}")
    source_fps = src.get(cv2.CAP_PROP_FPS) or 30.0
    total = int(src.get(cv2.CAP_PROP_FRAME_COUNT))
    duration = total / source_fps
    if args.max_seconds:
        duration = min(duration, args.max_seconds)

    print(f"源视频 {source_fps:.2f}fps 共 {total} 帧，导入 {duration:.2f}s @ {fps:.0f}fps")

    session_id = uuid.uuid4().hex[:12]
    out = SESSION_DIR / session_id
    (out / "frames").mkdir(parents=True, exist_ok=True)

    clock = FrameClock(fps)
    # 稳定器内部用 time.perf_counter()：整个模块换成本地虚拟时钟即可
    real_time = pose_engine_mod.time
    pose_engine_mod.time = clock
    stabilizer = PoseStabilizer(POSE_SMOOTH)
    engine = OnnxPoseEngine(with_segmentation=True, name="import")

    step = source_fps / fps
    poses = []
    legs_ok = 0
    started = time.time()
    index = 0
    masks_buf = open(out / "masks.bin", "wb")
    try:
        next_pos = 0.0
        while True:
            ok, frame = src.read()
            if not ok:
                break
            pos = src.get(cv2.CAP_PROP_POS_FRAMES) - 1
            if pos + 1e-6 < next_pos:
                continue
            next_pos += step
            clock.advance()

            small = resize_frame(frame)
            okj, buf = cv2.imencode(".jpg", small, [int(cv2.IMWRITE_JPEG_QUALITY), JPEG_QUALITY])
            if not okj:
                continue
            jpeg = buf.tobytes()
            index += 1
            (out / "frames" / f"{index:05d}.jpg").write_bytes(jpeg)

            # 存盘用 480 的副本，推理用原始分辨率（只降不升）
            source = frame if args.detect_long_side <= 0 else resize_frame(frame, int(args.detect_long_side))
            pose, mask = engine.estimate_sync_with_mask(source)
            pose = stabilizer.filter(pose)
            poses.append({"i": index, "t": round(index / fps, 3), "pose": pose})
            if leg_coverage(pose) == 2:
                legs_ok += 1
            masks_buf.write(struct.pack("<I", len(mask or b"")))
            masks_buf.write(mask or b"")

            if index % 120 == 0:
                print(f"  {index} 帧 / {duration * fps:.0f}", flush=True)
            if index / fps >= duration:
                break
    finally:
        masks_buf.close()
        engine.close()
        pose_engine_mod.time = real_time
        src.release()

    elapsed = time.time() - started
    meta = {
        "id": session_id,
        "title": args.title,
        "video_id": args.teach_video,
        "video_title": args.title,
        "segment_index": args.segment_index,
        "segment_start": args.segment_start if args.segment_start is not None else args.teach_start,
        "segment_end": args.segment_end if args.segment_end is not None else round(args.teach_start + duration, 3),
        "teach_start": args.teach_start,
        "teach_rate": args.teach_rate,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "duration": round(index / fps, 3),
        "frame_count": index,
        "fps": round(index / max(index / fps, 1e-6), 2),
        "target_fps": fps,
        "frames_url": f"/media/sessions/{session_id}/frames/",
        "thumbnail_url": f"/media/sessions/{session_id}/frames/00001.jpg",
        "masks_url": f"/media/sessions/{session_id}/masks.bin",
    }
    (out / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "poses.json").write_text(
        json.dumps({"frames": poses}, separators=(",", ":")), encoding="utf-8"
    )

    empty = sum(1 for p in poses if not p["pose"])
    size = sum(f.stat().st_size for f in out.rglob("*") if f.is_file())
    print(
        f"完成 {session_id}：{index} 帧，空骨架 {empty}，"
        f"双腿完整 {legs_ok}/{index}（{legs_ok / max(index, 1) * 100:.1f}%），"
        f"{size / 1e6:.1f}MB，耗时 {elapsed:.1f}s"
    )


if __name__ == "__main__":
    main()
