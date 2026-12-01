# -*- coding: utf-8 -*-
"""自动配课：拿实拍回放的骨架，去每个教学视频里找最像的时间窗，输出最佳匹配与相似度。

用法：python tools/auto_match.py d301a3faed2d [--step 0.5]
"""
import json
import math
import pathlib
import sys

import numpy as np

ROOT = pathlib.Path(r"C:\Users\19694\CodeBuddy\20260923113600\dance-learning-assistant")
TRIPLES = [
    (11, 13, 15), (12, 14, 16),
    (23, 25, 27), (24, 26, 28),
    (11, 23, 24), (12, 24, 23),
    (11, 12, 23), (12, 11, 24),
]


def angles(pose):
    out = []
    for i, j, k in TRIPLES:
        a, b, c = pose[i], pose[j], pose[k]
        if not a or not b or not c:
            out.append(np.nan)
            continue
        v1 = np.array([a[0] - b[0], a[1] - b[1]])
        v2 = np.array([c[0] - b[0], c[1] - b[1]])
        n1, n2 = np.linalg.norm(v1), np.linalg.norm(v2)
        if n1 < 1e-6 or n2 < 1e-6:
            out.append(np.nan)
            continue
        out.append(math.degrees(math.acos(float(np.clip(np.dot(v1, v2) / (n1 * n2), -1, 1)))))
    return np.array(out)


def series(frames, step):
    t0, t1 = frames[0]["t"], frames[-1]["t"]
    times = np.arange(t0, t1, step)
    idx = np.clip(np.searchsorted([f["t"] for f in frames], times), 0, len(frames) - 1)
    rows = [angles(frames[i]["pose"]) for i in idx if frames[i]["pose"]]
    return times, np.array(rows)


def main():
    sid = sys.argv[1] if len(sys.argv) > 1 else "d301a3faed2d"
    step = float(sys.argv[sys.argv.index("--step") + 1]) if "--step" in sys.argv else 0.5
    session = json.loads((ROOT / "backend/data/sessions" / sid / "poses.json").read_text(encoding="utf-8"))
    _, rec = series(session["frames"], step)
    print(f"会话样本 {len(rec)} 个（{step}s 一格）")

    best_overall = []
    for video_dir in sorted((ROOT / "backend/data/videos").iterdir()):
        pose_path = video_dir / "pose.json"
        if not pose_path.exists():
            continue
        teach = json.loads(pose_path.read_text(encoding="utf-8"))["frames"]
        _, ref = series(teach, step)
        best = (9e9, 0, 0.0)
        # 逐个偏移：实拍第 0 帧对应教学 ref 的 off 帧
        for off in range(-int(4.0 / step), int(20.0 / step) + 1):
            if off >= 0:
                a, b = rec, ref[off:]
            else:
                a, b = rec[-off:], ref
            n = min(len(a), len(b))
            if n < 40:
                continue
            diff = np.abs(a[:n] - b[:n])
            score = np.nanmean(1 - np.clip(np.nanmean(diff, axis=1) / 60.0, 0, 1))
            if score > best[2]:
                best = (np.nanmean(np.nanmean(diff, axis=1)), off * step, score)
        best_overall.append((best[2], video_dir.name, best[1], best[0]))

    print("最佳匹配（角度法，越高越像）：")
    for score, vid, off, dist in sorted(best_overall, reverse=True):
        title = json.loads((ROOT / "backend/data/videos" / vid / "meta.json").read_text(encoding="utf-8"))["title"]
        print(f"  {score*100:5.1f}%  {vid}  offset={off:+.1f}s  平均角差 {dist:5.1f}°  {title}")


if __name__ == "__main__":
    main()
