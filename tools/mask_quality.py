"""掩码编码质量评测：96 vs 160、腐蚀 vs 不腐蚀。

衡量两个指标（都是相对「原生分辨率掩码」而言）：
  * 面积比  = 编码后再放大回原尺寸的掩码面积 / 原生掩码面积   → 越接近 1 越准
  * 软边占比 = 放大后 0<alpha<255 的像素占掩码包围盒的比例       → 越小越不糊

用法：backend\\.venv\\Scripts\\python.exe tools\\mask_quality.py --video <source.mp4> --frames 15
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.services.onnx_pose import engine as engine_mod  # noqa: E402
from app.services.onnx_pose.mp_persondet import MPPersonDet  # noqa: E402
from app.services.onnx_pose.mp_pose import MPPose  # noqa: E402
from app.services.onnx_pose.ort_net import OrtNet  # noqa: E402
from app.services.model_store import ensure_onnx_pose_models  # noqa: E402


def encode(binary: np.ndarray, size: int, erode: bool) -> np.ndarray:
    b = binary.astype(np.uint8) * 255
    if erode:
        b = cv2.erode(b, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)), iterations=1)
    small = cv2.resize(b, (size, size), interpolation=cv2.INTER_AREA)
    return small.astype(np.float32) / 255.0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", required=True)
    ap.add_argument("--frames", type=int, default=12)
    ap.add_argument("--long-side", type=int, default=384)
    args = ap.parse_args()

    pose_path, det_path = ensure_onnx_pose_models()
    det = MPPersonDet(str(det_path), scoreThreshold=0.35, net=OrtNet(str(det_path)))
    pose = MPPose(str(pose_path), confThreshold=0.3, net=OrtNet(str(pose_path)))

    cap = cv2.VideoCapture(args.video)
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    picks = np.linspace(0, max(1, total - 1), args.frames).astype(int)

    variants = [(96, False), (96, True), (128, True), (160, False), (160, True), (200, True)]
    acc = {v: [] for v in variants}
    used = 0
    for idx in picks:
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(idx))
        ok, frame = cap.read()
        if not ok:
            continue
        h, w = frame.shape[:2]
        scale = args.long_side / max(h, w)
        small = cv2.resize(frame, (round(w * scale), round(h * scale)), interpolation=cv2.INTER_AREA)
        persons = det.infer(small)
        if persons is None or len(persons) == 0:
            continue
        out = pose.infer(small, persons[0])
        if out is None:
            continue
        mask = np.asarray(out[3])
        native = (mask > 127)
        if native.sum() < 200:
            continue
        used += 1
        ys, xs = np.nonzero(native)
        x0, x1, y0, y1 = xs.min(), xs.max() + 1, ys.min(), ys.max() + 1
        box = max(1, (x1 - x0)) * max(1, (y1 - y0))
        for size, erode in variants:
            small_alpha = encode(native, size, erode)
            back = cv2.resize(small_alpha, (mask.shape[1], mask.shape[0]), interpolation=cv2.INTER_LINEAR)
            area = float((back > 0.5).sum())
            halo = float(((back > 0.05) & (back < 0.95)).sum())
            acc[(size, erode)].append((area / max(1, native.sum()), halo / box))

    print(f"参与统计的帧：{used}\n")
    print(f"{'掩码尺寸/腐蚀':<18}{'面积比':>10}{'软边占框比':>12}{'PNG估计':>12}")
    print("-" * 54)
    for size, erode in variants:
        vals = np.array(acc[(size, erode)], dtype=float)
        if not len(vals):
            continue
        # PNG 体积估计：用一张真实编码测
        sample = encode(np.ones((64, 64), bool), size, erode)
        rgba = np.zeros((size, size, 4), np.uint8)
        rgba[..., 0:3] = 255
        rgba[..., 3] = (sample * 255).astype(np.uint8)
        ok, buf = cv2.imencode(".png", rgba)
        kb = len(buf) / 1024 if ok else 0
        label = f"{size}/" + ("腐蚀" if erode else "原样")
        print(f"{label:<18}{vals[:, 0].mean():>10.3f}{vals[:, 1].mean():>12.4f}{kb:>11.1f}K")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
