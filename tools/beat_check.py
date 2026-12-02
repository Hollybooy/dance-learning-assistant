# -*- coding: utf-8 -*-
"""节拍偏移检查：用「动作能量」包络做互相关，看实拍和教学差了几拍。

关节夹角对相位不敏感（一个 90° 的蹲，蹲早 0.3s 和蹲晚 0.3s 算出来一样），
所以 follow_score 的 DTW 会把时间差吃掉。这里换成动作能量（每帧全身关节位移之和）
的包络做互相关：谁先动、谁后动，峰值直接落在秒数上。

  python tools/beat_check.py f1c4785cf550
  python tools/beat_check.py f1c4785cf550 --start 0 --end 30   # 只看开头
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
JOINTS = [11, 12, 13, 14, 15, 16, 23, 24, 25, 26, 27, 28]
FPS = 30.0


def _pose_at(frames, t):
    if not frames:
        return None
    lo, hi = 0, len(frames) - 1
    while lo < hi - 1:
        mid = (lo + hi) // 2
        if frames[mid]["t"] <= t:
            lo = mid
        else:
            hi = mid
    return frames[lo] if t - frames[lo]["t"] <= frames[hi]["t"] - t else frames[hi]


def energy(frames, fps=FPS):
    """返回 (times, energy)；energy 是全身关节在躯干尺度下的位移之和。"""
    end = frames[-1]["t"]
    times = np.arange(0.0, end, 1.0 / fps)
    rows = []
    for t in times:
        pose = (_pose_at(frames, t) or {}).get("pose")
        row = [(math.nan, math.nan)] * len(JOINTS)
        if pose and all(pose[j] for j in (11, 12, 23, 24)):
            pts = [pose[j] if j < len(pose) and pose[j] else None for j in JOINTS]
            sx = (pose[11][0] + pose[12][0]) / 2
            sy = (pose[11][1] + pose[12][1]) / 2
            hx = (pose[23][0] + pose[24][0]) / 2
            hy = (pose[23][1] + pose[24][1]) / 2
            scale = math.hypot(sx - hx, sy - hy) or 1.0
            row = [
                ((p[0] - hx) / scale, (p[1] - hy) / scale) if p else (math.nan, math.nan)
                for p in pts
            ]
        rows.append(row)

    xs = np.array([[q[0] for q in row] for row in rows], dtype=float)
    ys = np.array([[q[1] for q in row] for row in rows], dtype=float)
    v = np.hypot(np.diff(xs, axis=0), np.diff(ys, axis=0))
    v = np.nan_to_num(v, nan=0.0).sum(axis=1)
    return times[1:], v


def resample(t, v, grid, shift=0.0):
    return np.interp(grid + shift, t, v)


def main() -> int:
    parser = argparse.ArgumentParser(description="实拍 vs 教学：动作能量互相关")
    parser.add_argument("session_id")
    parser.add_argument("--start", type=float, default=None, help="只看这段时间内的实拍")
    parser.add_argument("--end", type=float, default=None)
    parser.add_argument("--max-lag", type=float, default=1.0)
    args = parser.parse_args()

    folder = ROOT / "backend/data/sessions" / args.session_id
    meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
    video_id = meta.get("video_id")
    rec = json.loads((folder / "poses.json").read_text(encoding="utf-8"))["frames"]
    teach = json.loads(
        (ROOT / "backend/data/videos" / video_id / "pose.json").read_text(encoding="utf-8")
    )["frames"]

    if args.start is not None or args.end is not None:
        lo = args.start or 0.0
        hi = args.end if args.end is not None else rec[-1]["t"]
        rec = [f for f in rec if lo <= f["t"] <= hi]
        rec = [{**f, "t": f["t"] - lo} for f in rec]
        teach = [f for f in teach if lo - 2.0 <= f["t"] <= hi + 2.0]
        teach = [{**f, "t": f["t"] - lo} for f in teach]

    tr, vr = energy(rec)
    tt, vt = energy(teach)
    grid = np.arange(0.0, min(rec[-1]["t"], teach[-1]["t"]), 0.1)

    print(f"会话 {args.session_id}：实拍 {rec[-1]['t']:.1f}s，教学参考 {video_id}")
    best = (-9.0, -1.0)
    rows = []
    for lag in np.arange(-args.max_lag, args.max_lag + 1e-9, 0.02):
        a = resample(tr, vr, grid)
        b = resample(tt, vt, grid, float(lag))
        n = min(len(a), len(b))
        a, b = a[:n], b[:n]
        sa, sb = a.std(), b.std()
        if not sa or not sb:
            continue
        corr = float(np.mean((a - a.mean()) / sa * (b - b.mean()) / sb))
        rows.append((float(lag), corr))
        if corr > best[1]:
            best = (float(lag), corr)

    if not rows:
        print("样本不足")
        return 1

    print("  lag(s)  相关系数   （lag>0 = 实拍领先教学）")
    for lag, corr in rows[:: max(1, len(rows) // 12)]:
        print(f"  {lag:+.2f}   {corr:+.3f}")
    print(f"\n  峰值 lag = {best[0]:+.2f}s，相关系数 {best[1]:.3f}")
    zero = min(rows, key=lambda r: abs(r[0]))
    print(f"  lag=0 时相关系数 {zero[1]:.3f}")
    if best[0] > 0.02:
        print(f"  结论：实拍比教学快 {best[0]:.2f}s（领先约 {best[0] * 2:.2f} 拍 @120BPM）")
    elif best[0] < -0.02:
        print(f"  结论：实拍比教学慢 {-best[0]:.2f}s（落后约 {-best[0] * 2:.2f} 拍 @120BPM）")
    else:
        print("  结论：实拍和教学基本同步（差值在 20ms 以内）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
