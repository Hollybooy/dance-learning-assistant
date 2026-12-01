# -*- coding: utf-8 -*-
"""对齐检查：把一段「实拍回放」的骨架和每个教学视频的骨架做时间偏移扫描，看它到底对应哪一课、偏移多少。

用法：python tools/align_check.py d301a3faed2d
"""
import json
import math
import sys
from pathlib import Path

import numpy as np

ROOT = Path(r"C:\Users\19694\CodeBuddy\20260923113600\dance-learning-assistant")
JOINTS = [0, 11, 12, 13, 14, 15, 16, 23, 24, 25, 26, 27, 28]


def normalized(pose):
    if not pose:
        return None
    shoulder = np.array(pose[11][:2], dtype=float) + np.array(pose[12][:2], dtype=float)
    shoulder /= 2
    hip = np.array(pose[23][:2], dtype=float) + np.array(pose[24][:2], dtype=float)
    hip /= 2
    scale = float(np.linalg.norm(shoulder - hip)) or 1.0
    out = []
    for idx in JOINTS:
        point = pose[idx]
        out.append([(point[0] - hip[0]) / scale, (point[1] - hip[1]) / scale])
    return np.array(out, dtype=float)


def series(frames, step=0.2):
    """按固定时间步长取样，返回 (times, matrix)。"""
    if not frames:
        return np.array([]), np.zeros((0, len(JOINTS), 2))
    t0, t1 = frames[0]["t"], frames[-1]["t"]
    times = np.arange(t0, t1, step)
    idx = np.searchsorted([f["t"] for f in frames], times)
    idx = np.clip(idx, 0, len(frames) - 1)
    rows, keep = [], []
    for k, i in enumerate(idx):
        n = normalized(frames[i]["pose"])
        if n is None:
            continue
        rows.append(n)
        keep.append(times[k])
    return np.array(keep), np.array(rows)


def distance(a, b):
    if a.shape[0] == 0 or b.shape[0] == 0:
        return 9.9, 0
    n = min(a.shape[0], b.shape[0])
    if n < 10:
        return 9.9, 0
    d = np.linalg.norm(a[:n] - b[:n], axis=2).mean()
    return float(d), n


def main():
    sid = sys.argv[1] if len(sys.argv) > 1 else "d301a3faed2d"
    session = json.loads((ROOT / "backend/data/sessions" / sid / "poses.json").read_text(encoding="utf-8"))
    _, rec = series(session["frames"])
    print(f"会话 {sid}: {len(rec)} 个归一化姿态样本")

    results = []
    for video_dir in sorted((ROOT / "backend/data/videos").iterdir()):
        pose_path = video_dir / "pose.json"
        if not pose_path.exists():
            continue
        teach = json.loads(pose_path.read_text(encoding="utf-8"))
        _, ref = series(teach["frames"])
        best = (9.9, 0.0, 0)
        for offset in np.arange(-2.0, 20.1, 0.5):
            if offset >= 0:
                a, b = rec, np.vstack([np.zeros((int(round(offset / 0.2)), len(JOINTS), 2)), ref])
            else:
                a, b = rec[int(round(-offset / 0.2)):], ref
            d, n = distance(a, b)
            if d < best[0]:
                best = (d, float(offset), n)
        results.append((best[0], video_dir.name, best[1], best[2]))

    print("按「归一化关节平均距离」排序（越小越像，0.35 以内才算同一支舞）：")
    for d, vid, off, n in sorted(results):
        print(f"  {d:.3f}  {vid}  offset={off:+.1f}s  比较 {n} 帧")


if __name__ == "__main__":
    main()
