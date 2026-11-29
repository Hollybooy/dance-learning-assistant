"""姿态关键点精度 + 掩码胖瘦的离线评测。

思路（没有人工标注时的替代方案）：
  1. 从一段 832x544 的教学视频里取 N 帧，用「全分辨率 + 同一套检测/姿态模型」当作参照解；
  2. 把同一帧缩到线上真实采集尺寸（长边 384/480/640），再跑一遍，把关键点映射回全分辨率坐标，
     与参照解比较平均像素误差 —— 这个误差就是「采集分辨率」带来的精度损失；
  3. 变体比较：预处理放大系数、上采样插值方式，各自重复上面的流程；
  4. 掩码胖瘦：掩码面积 / 人体框面积、掩码面积 / 关键点凸包面积，越接近人体实际轮廓越小。

用法：
  backend\\.venv\\Scripts\\python.exe tools\\pose_precision.py --video <source.mp4> --frames 30
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.services.onnx_pose.mp_persondet import MPPersonDet  # noqa: E402
from app.services.onnx_pose.mp_pose import MPPose  # noqa: E402
from app.services.onnx_pose.ort_net import OrtNet  # noqa: E402
from app.services.model_store import ensure_onnx_pose_models  # noqa: E402


def fit_long_side(frame: np.ndarray, long_side: int) -> np.ndarray:
    h, w = frame.shape[:2]
    scale = long_side / max(h, w)
    if scale >= 1:
        return frame
    return cv2.resize(frame, (max(1, round(w * scale)), max(1, round(h * scale))), interpolation=cv2.INTER_AREA)


def build(provider: str):
    pose_path, det_path = ensure_onnx_pose_models()
    det_net = OrtNet(str(det_path), provider=provider)
    pose_net = OrtNet(str(pose_path), provider=provider)
    det = MPPersonDet(str(det_path), scoreThreshold=0.35, net=det_net)
    pose = MPPose(str(pose_path), confThreshold=0.3, net=pose_net)
    return det, pose


def run(pose: MPPose, det: MPPersonDet, frame: np.ndarray, scale_back: float, enlarge: float, interp: int, refine: float = 0.0):
    """返回 (33x2 关键点[原图坐标], 掩码[原图尺寸], 人体框)。"""
    persons = det.infer(frame)
    if persons is None or len(persons) == 0:
        return None
    pose.PERSON_BOX_PRE_ENLARGE_FACTOR = enlarge
    pose.upsample_interpolation = interp
    pose.heatmap_refine = refine
    out = pose.infer(frame, persons[0])
    if out is None:
        return None
    bbox, landmarks, _world, mask, _hm, _conf = out
    pts = landmarks[:, :2].astype(np.float32)
    if scale_back != 1.0:
        pts = pts / scale_back
        bbox = bbox / scale_back
    return {"pts": pts, "mask": mask, "bbox": bbox, "shape": frame.shape[:2]}


def mask_ratio(mask: np.ndarray, pts: np.ndarray, shape) -> tuple[float, float]:
    h, w = shape
    m = (np.asarray(mask) > 127).astype(np.uint8)
    mask_px = int(m.sum())
    x0, y0 = np.clip(pts.min(axis=0), 0, [w - 1, h - 1]).astype(int)
    x1, y1 = np.clip(pts.max(axis=0), 0, [w - 1, h - 1]).astype(int)
    bbox_px = max(1, (x1 - x0)) * max(1, (y1 - y0))
    hull = cv2.convexHull((pts * 1).astype(np.int32))
    hull_px = max(1, int(cv2.contourArea(hull)) if len(hull) >= 3 else bbox_px)
    return mask_px / bbox_px, mask_px / hull_px


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", required=True)
    ap.add_argument("--frames", type=int, default=30)
    ap.add_argument("--provider", default="dml")
    ap.add_argument("--size", type=int, default=384)
    ap.add_argument("--enlarge", type=float, nargs="+", default=[1.0, 1.1, 1.25])
    args = ap.parse_args()

    cap = cv2.VideoCapture(args.video)
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    if total <= 0:
        print("读不到视频帧数")
        return 1
    picks = np.linspace(0, total - 1, args.frames).astype(int)

    det, pose = build(args.provider)
    print(f"视频 {Path(args.video).name} 帧数={total} 采样={len(picks)} 采集长边={args.size}\n")

    variants = []
    for enlarge in args.enlarge:
        for name, interp in (("AREA", cv2.INTER_AREA), ("LINEAR", cv2.INTER_LINEAR), ("CUBIC", cv2.INTER_CUBIC)):
            variants.append((enlarge, name, interp))

    stats = {f"enlarge={e:.2f}/{n}": [] for e, n, _ in variants}
    masks = {f"enlarge={e:.2f}/{n}": [] for e, n, _ in variants}
    ok = skipped = 0

    for idx in picks:
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(idx))
        ok_frame, frame = cap.read()
        if not ok_frame:
            skipped += 1
            continue
        h, w = frame.shape[:2]
        # 参照解：全分辨率
        ref = run(pose, det, frame, 1.0, 1.0, cv2.INTER_LINEAR)
        if ref is None:
            skipped += 1
            continue
        small = fit_long_side(frame, args.size)
        scale = small.shape[1] / w
        for enlarge, name, interp in variants:
            key = f"enlarge={enlarge:.2f}/{name}"
            got = run(pose, det, small, scale, enlarge, interp)
            if got is None:
                stats[key].append(np.array([np.nan]))
                continue
            # 映射回全分辨率坐标后与参照解比较（只看两边可见度都不低的点）
            err = np.linalg.norm(got["pts"] - ref["pts"], axis=1)
            stats[key].append(err)
            full_mask = cv2.resize(got["mask"], (w, h), interpolation=cv2.INTER_NEAREST) if got["mask"].shape[:2] != (h, w) else got["mask"]
            masks[key].append(mask_ratio(full_mask, ref["pts"], (h, w)))
        ok += 1

    print(f"参与统计的帧：{ok}（跳过 {skipped}）\n")
    print(f"{'变体':<26}{'像素误差中位数':>14}{'p90':>10}{'掩码/框':>10}{'掩码/凸包':>11}")
    print("-" * 74)
    for enlarge, name, _ in variants:
        key = f"enlarge={enlarge:.2f}/{name}"
        errs = np.array([e for e in stats[key] if e.size > 1])
        if not errs.size:
            print(f"{key:<26}{'无数据':>14}")
            continue
        flat = errs.ravel()
        flat = flat[~np.isnan(flat)]
        mr = np.array(masks[key], dtype=float)
        print(f"{key:<26}{np.median(flat):>14.2f}{np.percentile(flat, 90):>10.2f}"
              f"{mr[:, 0].mean():>10.3f}{mr[:, 1].mean():>11.3f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
