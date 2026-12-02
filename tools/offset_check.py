# -*- coding: utf-8 -*-
"""偏移检查：实拍回放和教学视频之间到底差了几拍。

`follow_score.py` 用 DTW 对齐，能把整体的时间差吃掉，所以「快了半拍」在分数上
看不出来。这个脚本反过来：**不做 DTW**，直接按固定时间偏移 δ 把两段骨架对起来算
重合度，扫一遍 δ 看峰值落在哪儿。

  python tools/offset_check.py f1c4785cf550
  python tools/offset_check.py f1c4785cf550 --range 0.8 --step 0.02

δ 的含义：实拍在 t 时刻的动作 = 教学在 t+δ 时刻的动作。
δ > 0 → 实拍比教学**快**（领先 δ 秒）；把实拍开头剪掉 δ 秒即可对齐。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from app.services.follow_score import (  # noqa: E402
    ALIGN_STEP,
    BUCKETS,
    TOLERANCE_DEG,
    _pose_at,
    joint_angles,
)


def score_at(rec_frames, teach_frames, delta: float, teach_lo=None, teach_hi=None):
    """固定偏移 δ 下的重合度（和 follow_score 的单格公式一致，只是不做 DTW）。"""
    duration = rec_frames[-1]["t"]
    if duration <= 0.05:
        return None, None, 0
    teach_end = teach_frames[-1]["t"]
    sims = []
    for bucket in range(BUCKETS):
        t = duration * (bucket + 0.5) / BUCKETS
        ref_t = t + delta
        if teach_lo is not None and ref_t < teach_lo:
            continue
        if teach_hi is not None and ref_t > teach_hi:
            continue
        if not (0 <= ref_t <= teach_end):
            continue
        record = _pose_at(rec_frames, t)
        reference = _pose_at(teach_frames, ref_t)
        if not record or not reference:
            continue
        a = joint_angles(record.get("pose"))
        b = joint_angles(reference.get("pose"))
        if a is None or b is None:
            continue
        n = min(len(a), len(b))
        diff = sum(abs(a[i] - b[i]) for i in range(n)) / n
        sims.append(max(0.0, min(1.0, 1 - diff / TOLERANCE_DEG)))
    if not sims:
        return None, None, 0
    return float(np.mean(sims)), float(np.median(sims)), len(sims)


def main() -> int:
    parser = argparse.ArgumentParser(description="实拍 vs 教学：扫描时间偏移")
    parser.add_argument("session_id")
    parser.add_argument("--range", type=float, default=0.8, help="±多少秒（默认 0.8）")
    parser.add_argument("--step", type=float, default=0.02, help="步长（默认 0.02 秒）")
    parser.add_argument("--trim", type=float, default=None, help="按这个 δ 剪掉开头后再评分")
    args = parser.parse_args()

    folder = ROOT / "backend/data/sessions" / args.session_id
    meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
    video_id = meta.get("video_id")
    rec = json.loads((folder / "poses.json").read_text(encoding="utf-8"))["frames"]
    teach = json.loads(
        (ROOT / "backend/data/videos" / video_id / "pose.json").read_text(encoding="utf-8")
    )["frames"]

    seg_lo = meta.get("segment_start")
    seg_hi = meta.get("segment_end")
    print(f"会话 {args.session_id}（{meta.get('title')}）")
    print(f"  实拍 {len(rec)} 帧 / {rec[-1]['t']:.2f}s，教学 {len(teach)} 帧 / {teach[-1]['t']:.2f}s")
    print(f"  教学区间 {seg_lo} ~ {seg_hi}，录制 teach_start={meta.get('teach_start')}")

    cached = (meta.get("follow") or {}).get("ratio")
    if cached is not None:
        print(f"  当前 DTW 分数（follow_score v{meta['follow'].get('version')}）= {cached:.4f}")

    best = (None, -1.0, 0)
    rows = []
    for delta in np.arange(-args.range, args.range + 1e-9, args.step):
        mean, median, n = score_at(rec, teach, float(delta), seg_lo, seg_hi)
        if mean is None:
            continue
        rows.append((float(delta), mean, median, n))
        if mean > best[1]:
            best = (float(delta), mean, n)

    if not rows:
        print("没有可比样本")
        return 1

    print("\n  δ(s)   平均重合度  中位重合度  样本")
    for delta, mean, median, n in rows[:: max(1, len(rows) // 16)]:
        mark = " ←" if abs(delta - best[0]) < args.step / 2 else ""
        print(f"  {delta:+.2f}    {mean:.4f}      {median:.4f}     {n}{mark}")
    print(f"\n  峰值：δ = {best[0]:+.2f}s，平均重合度 {best[1]:.4f}（{best[2]} 个样本）")
    zero = next((r for r in rows if abs(r[0]) < args.step / 2), None)
    if zero:
        print(f"  δ=0 时平均重合度 {zero[1]:.4f}，峰值比它高 {(best[1] - zero[1]) * 100:+.1f} 个百分点")
    if abs(best[0]) > 0.02:
        who = "快" if best[0] > 0 else "慢"
        print(f"  结论：实拍比教学{who} {abs(best[0]):.2f}s（约 {abs(best[0]) * 2:.2f} 拍，按 120BPM 算）")

    trim = args.trim if args.trim is not None else best[0]
    if trim and trim > 0:
        # 「把实拍开头剪掉 trim 秒」= 丢弃前 trim 秒的帧，时间轴整体前移
        shifted = [f for f in rec if f["t"] >= trim]
        shifted = [{**f, "t": round(f["t"] - trim, 4)} for f in shifted]
        mean, median, n = score_at(shifted, teach, 0.0, seg_lo, seg_hi)
        print(
            f"\n  剪掉开头 {trim:.2f}s 后（δ=0 直接对比）：平均重合度 {mean:.4f}，"
            f"中位 {median:.4f}，{n} 个样本"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
