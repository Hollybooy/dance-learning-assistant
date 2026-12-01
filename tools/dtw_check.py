# -*- coding: utf-8 -*-
"""Python 版 DTW 对齐复算，用来判断前端实现是否真的对齐上了。

python tools/dtw_check.py [a_session] [b_session|video_id]
"""
import json
import math
import pathlib
import sys

import numpy as np

ROOT = pathlib.Path(r"C:\Users\19694\CodeBuddy\20260923113600\dance-learning-assistant")
TRIPLES = [(11, 13, 15), (12, 14, 16), (23, 25, 27), (24, 26, 28),
           (11, 23, 24), (12, 24, 23), (11, 12, 23), (12, 11, 24)]
STEP = 0.25
TOL = 60.0
WINDOW = 25.0


def angles(pose):
    if not pose:
        return None
    out = []
    for i, j, k in TRIPLES:
        a, b, c = pose[i], pose[j], pose[k]
        if not a or not b or not c:
            return None
        v1 = np.array([a[0] - b[0], a[1] - b[1]])
        v2 = np.array([c[0] - b[0], c[1] - b[1]])
        n1, n2 = np.linalg.norm(v1), np.linalg.norm(v2)
        if n1 < 1e-6 or n2 < 1e-6:
            return None
        out.append(math.degrees(math.acos(float(np.clip(np.dot(v1, v2) / (n1 * n2), -1, 1)))))
    return np.array(out)


def pose_at(frames, t):
    lo, hi = 0, len(frames) - 1
    if t <= frames[0]["t"]:
        return frames[0]
    if t >= frames[hi]["t"]:
        return frames[hi]
    while lo < hi - 1:
        mid = (lo + hi) // 2
        if frames[mid]["t"] <= t:
            lo = mid
        else:
            hi = mid
    return frames[lo] if t - frames[lo]["t"] <= frames[hi]["t"] - t else frames[hi]


def series(frames):
    times, rows = [], []
    t = frames[0]["t"]
    end = frames[-1]["t"]
    while t <= end:
        a = angles(pose_at(frames, t)["pose"])
        if a is not None:
            times.append(t)
            rows.append(a)
        t += STEP
    return np.array(times), np.array(rows)


def dtw(rec, ref):
    n, m = len(rec), len(ref)
    band = int(WINDOW / STEP)
    INF = np.inf
    cost = np.full((n, m), INF, dtype=np.float64)
    back = np.zeros((n, m), dtype=np.int8)
    for i in range(n):
        lo, hi = max(0, i - band), min(m - 1, i + band)
        for j in range(lo, hi + 1):
            d = np.abs(rec[i] - ref[j]).mean() / TOL
            if i == 0 and j == 0:
                cost[i, j] = d
                continue
            opts = [(cost[i - 1, j - 1] if i and j else INF, 0),
                    (cost[i - 1, j] if i else INF, 1),
                    (cost[i, j - 1] if j else INF, 2)]
            best, frm = min(opts, key=lambda x: x[0])
            cost[i, j] = d + best
            back[i, j] = frm
    end_j = int(np.argmin(cost[n - 1, max(0, n - 1 - band):m])) + max(0, n - 1 - band)
    mapping = np.full(n, -1, dtype=int)
    i, j = n - 1, end_j
    while i >= 0 and j >= 0:
        mapping[i] = j
        if i == 0 and j == 0:
            break
        frm = back[i, j]
        if frm == 0:
            i, j = i - 1, j - 1
        elif frm == 1:
            i -= 1
        else:
            j -= 1
    last = mapping[0] if mapping[0] >= 0 else 0
    for k in range(n):
        if mapping[k] >= 0:
            last = mapping[k]
        else:
            mapping[k] = last
    return cost, mapping


def load(kind, ident):
    if kind == "s":
        return json.loads((ROOT / "backend/data/sessions" / ident / "poses.json").read_text(encoding="utf-8"))["frames"]
    return json.loads((ROOT / "backend/data/videos" / ident / "pose.json").read_text(encoding="utf-8"))["frames"]


def evaluate(name, a_frames, b_frames):
    ta, ra = series(a_frames)
    tb, rb = series(b_frames)
    if not len(ra) or not len(rb):
        print(name, "数据不足")
        return
    _, mapping = dtw(ra, rb)
    scores = []
    for i in range(0, len(ra), 4):
        d = np.abs(ra[i] - rb[mapping[i]]).mean()
        scores.append(max(0.0, min(1.0, 1 - d / TOL)))
    fixed = []
    n = min(len(ra), len(rb))
    for i in range(0, n, 4):
        d = np.abs(ra[i] - rb[i]).mean()
        fixed.append(max(0.0, min(1.0, 1 - d / TOL)))
    print(f"{name:28s} DTW {np.mean(scores)*100:5.1f}%   按时间直比 {np.mean(fixed)*100:5.1f}%")


t1 = load("s", "d301a3faed2d")
t2 = load("s", "93eed490b4b3")
teach = load("v", "39182f8bdb23")
evaluate("实拍1 vs 教学", t1, teach)
evaluate("实拍1 vs 实拍2", t1, t2)
