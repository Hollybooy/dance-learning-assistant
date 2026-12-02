# -*- coding: utf-8 -*-
"""轮廓重合度：把教学掩码按人体尺度映射到实拍画面上，和实拍掩码算 IoU。

和回放页里那个「重合 xx%」用的是同一套几何（mapShadowRect：髋部对齐 + 躯干等比缩放，
教学画面再左右翻转），所以这个脚本算出来的数就是页面上看到的数。

修「快了半拍」的用法：

  python tools/overlap_check.py f1c4785cf550                       # 扫 δ，找峰值
  python tools/overlap_check.py f1c4785cf550 --delta 0.38          # 指定 δ 看结果
  python tools/overlap_check.py f1c4785cf550 --sweep 0 0.6 0.02    # 手动区间

δ > 0 表示要把教学往后推 δ 秒才和实拍对上（实拍领先）。
"""
from __future__ import annotations

import argparse
import io
import json
import struct
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
MASK_SIZE = 96
HIP = (23, 24)
SHOULDER = (11, 12)


def read_masks(path: Path):
    if not path.exists():
        return []
    buf = path.read_bytes()
    out, off = [], 0
    while off + 4 <= len(buf):
        n = struct.unpack("<I", buf[off : off + 4])[0]
        off += 4
        chunk = buf[off : off + n]
        off += n
        out.append(chunk or None)
    return out


def decode(chunk):
    if not chunk:
        return None
    arr = np.array(Image.open(io.BytesIO(chunk)).convert("RGBA"))
    if arr.shape[0] != MASK_SIZE or arr.shape[1] != MASK_SIZE:
        arr = cv2.resize(arr, (MASK_SIZE, MASK_SIZE), interpolation=cv2.INTER_NEAREST)
    alpha = arr[:, :, 3].astype(np.float32)
    # 有些帧存的是 α=255 实色 PNG，有些是 α 通道；两种都取「不透明且不是纯色背景」
    if alpha.max() <= 0:
        alpha = arr[:, :, 0].astype(np.float32)
    return (alpha > 127).astype(np.uint8)


def _mid(pose, pair):
    a, b = pose[pair[0]], pose[pair[1]]
    if not a or not b:
        return None
    return (a[0] + b[0]) / 2, (a[1] + b[1]) / 2


def map_mask(mask, teach_pose, rec_pose):
    """教学掩码 → 实拍画面：髋部平移到实拍髋部，躯干长度等比缩放（x 方向再镜像）。"""
    th, rh = _mid(teach_pose, HIP), _mid(rec_pose, HIP)
    ts, rs = _mid(teach_pose, SHOULDER), _mid(rec_pose, SHOULDER)
    if not (th and rh and ts and rs):
        return None
    t_len = ((th[0] - ts[0]) ** 2 + (th[1] - ts[1]) ** 2) ** 0.5
    r_len = ((rh[0] - rs[0]) ** 2 + (rh[1] - rs[1]) ** 2) ** 0.5
    if t_len < 1e-4 or r_len < 1e-4:
        return None
    scale = r_len / t_len
    # 掩码覆盖整帧：先把教学帧的髋部平移到原点、翻转 x、缩放，再落到实拍髋部
    src = np.float32(
        [[0, 0], [MASK_SIZE, 0], [0, MASK_SIZE]]
    )
    hip_px = (th[0] * MASK_SIZE, th[1] * MASK_SIZE)
    dst = np.float32(
        [
            [(0 - hip_px[0]) * scale, (0 - hip_px[1]) * scale],
            [(MASK_SIZE - hip_px[0]) * scale, (0 - hip_px[1]) * scale],
            [(0 - hip_px[0]) * scale, (MASK_SIZE - hip_px[1]) * scale],
        ]
    )
    dst[:, 0] = -dst[:, 0]  # 镜像
    dst[:, 0] += rh[0] * MASK_SIZE
    dst[:, 1] += rh[1] * MASK_SIZE
    matrix = cv2.getAffineTransform(src, dst)
    warped = cv2.warpAffine(
        mask, matrix, (MASK_SIZE, MASK_SIZE), flags=cv2.INTER_NEAREST, borderValue=0
    )
    return warped


def poses_at(frames, t):
    """返回 (帧, 数组下标)；下标用来索引教学掩码（教学 frames 里没有 i 字段）。"""
    if not frames:
        return None, -1
    lo, hi = 0, len(frames) - 1
    while lo < hi - 1:
        mid = (lo + hi) // 2
        if frames[mid]["t"] <= t:
            lo = mid
        else:
            hi = mid
    idx = lo if t - frames[lo]["t"] <= frames[hi]["t"] - t else hi
    return frames[idx], idx


def iou(a, b):
    inter = int(np.count_nonzero(a & b))
    union = int(np.count_nonzero(a | b))
    return inter / union if union else 0.0


def evaluate(rec_frames, rec_masks, teach_frames, teach_masks, delta, step=0.5, lo=0.0, hi=None):
    end = rec_frames[-1]["t"] if hi is None else min(hi, rec_frames[-1]["t"])
    vals = []
    t = lo + step / 2
    while t < end:
        rec_entry, _ = poses_at(rec_frames, t)
        idx = rec_entry.get("i")
        if idx and idx - 1 < len(rec_masks):
            rec_mask = decode(rec_masks[idx - 1])
        else:
            rec_mask = None
        teach_entry, teach_pos = poses_at(teach_frames, t + delta)
        if rec_mask is not None and rec_entry.get("pose") and teach_entry:
            teach_mask = decode(teach_masks[teach_pos]) if 0 <= teach_pos < len(teach_masks) else None
            if teach_mask is not None and teach_entry.get("pose"):
                mapped = map_mask(teach_mask, teach_entry["pose"], rec_entry["pose"])
                if mapped is not None:
                    vals.append(iou(rec_mask, mapped))
        t += step
    if not vals:
        return None, 0
    return float(np.mean(vals)), len(vals)


def main() -> int:
    parser = argparse.ArgumentParser(description="实拍 vs 教学：掩码重合度（IoU）")
    parser.add_argument("session_id")
    parser.add_argument("--delta", type=float, default=None, help="直接评估这个 δ")
    parser.add_argument("--sweep", nargs=3, type=float, metavar=("LO", "HI", "STEP"))
    parser.add_argument("--step", type=float, default=0.5, help="采样间隔（秒）")
    parser.add_argument("--lo", type=float, default=0.0)
    parser.add_argument("--hi", type=float, default=None)
    args = parser.parse_args()

    folder = ROOT / "backend/data/sessions" / args.session_id
    meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
    video_id = meta.get("video_id")
    rec_frames = json.loads((folder / "poses.json").read_text(encoding="utf-8"))["frames"]
    teach_frames = json.loads(
        (ROOT / "backend/data/videos" / video_id / "pose.json").read_text(encoding="utf-8")
    )["frames"]
    rec_masks = read_masks(folder / "masks.bin")
    teach_masks = read_masks(ROOT / "backend/data/videos" / video_id / "masks.bin")
    print(
        f"会话 {args.session_id}：实拍掩码 {len(rec_masks)}，教学掩码 {len(teach_masks)}，"
        f"参考 {video_id}"
    )

    if args.sweep:
        lo, hi, step = args.sweep
        best = (0.0, -1.0, 0)
        for delta in np.arange(lo, hi + 1e-9, step):
            mean, n = evaluate(
                rec_frames, rec_masks, teach_frames, teach_masks, float(delta), args.step, args.lo, args.hi
            )
            if mean is None:
                continue
            if mean > best[1]:
                best = (float(delta), mean, n)
            print(f"  δ={delta:+.2f}s  重合度 {mean * 100:.2f}%（{n} 个样本）")
        print(f"\n  峰值：δ={best[0]:+.2f}s，重合度 {best[1] * 100:.2f}%")
    else:
        targets = [args.delta] if args.delta is not None else [0.0]
        for delta in targets:
            mean, n = evaluate(
                rec_frames, rec_masks, teach_frames, teach_masks, float(delta), args.step, args.lo, args.hi
            )
            if mean is None:
                print(f"  δ={delta:+.2f}s  没有可比样本")
            else:
                print(f"  δ={delta:+.2f}s  重合度 {mean * 100:.2f}%（{n} 个样本）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
