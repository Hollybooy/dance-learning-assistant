"""姿态检出率诊断：用真实画面统计「检测器/姿态模型」在什么条件下丢人。

用法（在项目根目录）：
    backend\\.venv\\Scripts\\python.exe tools\\pose_diag.py
    backend\\.venv\\Scripts\\python.exe tools\\pose_diag.py --frames 60 --session <会话id>

报告四组场景的检出率，找出「摄像头里经常识别不到骨骼」的真正诱因：
  原图       —— 正常距离全身入镜
  特写(0.6)  —— 中心裁 60%，模拟站得太近、下半身出画
  暗光(45%)  —— 亮度降到 45%，模拟室内背光/晚上
  模糊       —— 高斯模糊，模拟运动拖影/对焦差
"""

from __future__ import annotations

import argparse
import glob
import os
import sys
import time
import pathlib

import cv2
import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
sys.path.insert(0, str(BACKEND))

from app.services.onnx_pose.mp_persondet import MPPersonDet  # noqa: E402
from app.services.onnx_pose.mp_pose import MPPose  # noqa: E402
from app.services.onnx_pose.ort_net import OrtNet  # noqa: E402

MODELS = BACKEND / "models"
DET = MODELS / "person_detection_mediapipe_2023mar.onnx"
POSE = MODELS / "pose_estimation_mediapipe_2023mar.onnx"
DET_SCORE = 0.35
POSE_CONF = 0.3


def load_frames(limit: int, session: str | None) -> list[np.ndarray]:
    base = BACKEND / "data" / "sessions"
    if session:
        dirs = [base / session]
    else:
        dirs = sorted(
            [p for p in base.iterdir() if p.is_dir()],
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
    frames: list[np.ndarray] = []
    for d in dirs:
        files = sorted(glob.glob(str(d / "frames" / "*.jpg")))
        for f in files:
            img = cv2.imread(f, cv2.IMREAD_COLOR)
            if img is not None:
                frames.append(img)
            if len(frames) >= limit:
                return frames
    return frames


def variants(img: np.ndarray):
    h, w = img.shape[:2]
    yield "原图", img
    ch, cw = int(h * 0.6), int(w * 0.6)
    y0, x0 = (h - ch) // 2, (w - cw) // 2
    yield "特写(0.6)", img[y0:y0 + ch, x0:x0 + cw].copy()
    yield "暗光(45%)", (img.astype(np.float32) * 0.45).clip(0, 255).astype(np.uint8)
    yield "模糊", cv2.GaussianBlur(img, (9, 9), 0)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--frames", type=int, default=40)
    ap.add_argument("--session", default=None)
    ap.add_argument("--provider", default="dml", choices=["dml", "cpu"])
    ap.add_argument("--enlarge", type=float, default=1.0, help="姿态 ROI 预放大倍数")
    args = ap.parse_args()

    frames = load_frames(args.frames, args.session)
    if not frames:
        print("没有可用的画面：先录一段练习，或用 --session 指定会话目录")
        return 1
    print(f"样本：{len(frames)} 帧，{frames[0].shape[1]}x{frames[0].shape[0]}，provider={args.provider}")

    det_net = OrtNet(str(DET), provider=args.provider)
    pose_net = OrtNet(str(POSE), provider=args.provider)
    det = MPPersonDet(str(DET), scoreThreshold=DET_SCORE, net=det_net)
    pose = MPPose(str(POSE), confThreshold=POSE_CONF, net=pose_net)
    pose.PERSON_BOX_PRE_ENLARGE_FACTOR = args.enlarge

    stats = {}
    for name, _ in variants(frames[0]):
        stats[name] = {
            "n": 0,
            "no_person": 0,
            "low_conf": 0,
            "ok": 0,
            "det_score": [],
            "conf": [],
            "hit": [],       # 33 点里落在画面内的比例
            "bbox_area": [], # 人体框占画面面积
            "ms": 0.0,
        }

    started = time.perf_counter()
    for img in frames:
        for name, v in variants(img):
            s = stats[name]
            s["n"] += 1
            t0 = time.perf_counter()
            persons = det.infer(v)
            if persons is None or len(persons) == 0:
                s["no_person"] += 1
                s["ms"] += (time.perf_counter() - t0) * 1000
                continue
            p = persons[int(np.argmax(persons[:, 12]))]
            s["det_score"].append(float(p[12]))
            x1, y1, x2, y2 = p[:4]
            s["bbox_area"].append(max(0.0, (x2 - x1) * (y2 - y1)) / (v.shape[0] * v.shape[1]))
            res = pose.infer(v, p)
            s["ms"] += (time.perf_counter() - t0) * 1000
            if res is None:
                s["low_conf"] += 1
                continue
            _bbox, landmarks, _world, _mask, _hm, conf = res
            s["conf"].append(float(conf))
            s["ok"] += 1
            h, w = v.shape[:2]
            inside = 0
            for i in range(33):
                x, y = landmarks[i][0], landmarks[i][1]
                if 0 <= x < w and 0 <= y < h:
                    inside += 1
            s["hit"].append(inside / 33)

    total_ms = (time.perf_counter() - started) * 1000
    print(f"\n总耗时 {total_ms / 1000:.1f}s，平均 {total_ms / max(1, len(frames)) / 4:.1f}ms/场景帧\n")
    print(f"{'场景':<10}{'检出率':>8}{'无人':>7}{'低置信':>8}{'框面积':>9}{'检测分':>9}{'姿态分':>9}{'体内点':>8}")
    for name, s in stats.items():
        n = max(1, s["n"])
        ds = np.array(s["det_score"]) if s["det_score"] else np.array([0])
        cf = np.array(s["conf"]) if s["conf"] else np.array([0])
        hit = np.mean(s["hit"]) if s["hit"] else 0
        area = np.mean(s["bbox_area"]) if s["bbox_area"] else 0
        print(
            f"{name:<10}{s['ok'] / n * 100:>7.1f}%{s['no_person'] / n * 100:>6.1f}%"
            f"{s['low_conf'] / n * 100:>7.1f}%{area * 100:>8.1f}%"
            f"{np.median(ds):>9.2f}{np.median(cf):>9.2f}{hit * 100:>7.0f}%"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
