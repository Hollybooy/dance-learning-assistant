"""练习回放跟随度：关节夹角 + DTW 时间对齐。

前端不再自己算分数，回放页的「跟随度分段条」和 History 的「学习进度」都读这里的结果，
避免同一份数据在两个地方算出两个数。

算法要点（改动时请同时更新 README「回放跟随度怎么算」）：

1. 比的是**关节夹角**（肩肘腕、髋膝踝、躯干轴、肩髋夹角）而不是关键点坐标，
   所以身高、胖瘦、离镜头远近都不影响分数；
2. 实拍与教学视频不会同速同起点，先用 0.25 秒采样的夹角序列做一次 DTW 对齐，
   再按对齐结果取教学姿势打分；
3. 单格分数 = ``1 - 平均角差 / 60°``，夹到 0~1；60 格的平均值就是「平均跟随度」。
"""

from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ..config import SESSION_DIR, VIDEO_DIR

# 评分版本：算法或阈值改动时 +1，旧缓存会被重算
SCORE_VERSION = 3

# (A, 拐点 B, C) → 夹角 ∠ABC
TRIPLES: Sequence[Tuple[int, int, int]] = (
    (11, 13, 15), (12, 14, 16),      # 左右手肘
    (23, 25, 27), (24, 26, 28),      # 左右膝盖
    (11, 23, 24), (12, 24, 23),      # 躯干扭角
    (11, 12, 23), (12, 11, 24),      # 肩线与髋线的夹角
)
TOLERANCE_DEG = 60.0    # 平均角差多少度给 0 分
GOOD_RATIO = 0.9        # ≥ 90% 记为「跟随良好」（与前端 FOLLOW_GOOD_RATIO 保持一致）
BUCKETS = 60            # 分段条的格子数
ALIGN_STEP = 0.25       # 对齐采样间隔（秒）
ALIGN_WINDOW = 25.0     # DTW 允许的最大时间漂移（秒）
MIN_SAMPLES = 8
# 一条回放至少要有这么多帧、这么高的帧密度才值得评分（见 score_session 注释）
MIN_FRAMES = 30
MIN_FPS = 6.0


def _pose_at(frames: Sequence[Dict[str, Any]], t: float) -> Optional[Dict[str, Any]]:
    """按时间取最近的一帧骨架（frames 必须按 t 升序）。"""
    if not frames:
        return None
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


def joint_angles(pose: Optional[Sequence[Any]]) -> Optional[List[float]]:
    """33 点姿态 → 8 个关节夹角（度）；有效夹角不足 6 个时返回 None。"""
    if not pose:
        return None
    out: List[float] = []
    for i, j, k in TRIPLES:
        try:
            a, b, c = pose[i], pose[j], pose[k]
        except IndexError:
            return None
        if not a or not b or not c:
            continue
        v1x, v1y = a[0] - b[0], a[1] - b[1]
        v2x, v2y = c[0] - b[0], c[1] - b[1]
        n1 = math.hypot(v1x, v1y)
        n2 = math.hypot(v2x, v2y)
        if n1 < 1e-6 or n2 < 1e-6:
            continue
        cos = max(-1.0, min(1.0, (v1x * v2x + v1y * v2y) / (n1 * n2)))
        out.append(math.degrees(math.acos(cos)))
    return out if len(out) >= 6 else None


def angle_series(
    frames: Sequence[Dict[str, Any]], step: float = ALIGN_STEP
) -> Tuple[List[float], List[List[float]]]:
    """按固定间隔采样夹角序列。"""
    times: List[float] = []
    rows: List[List[float]] = []
    if not frames:
        return times, rows
    t = frames[0]["t"]
    end = frames[-1]["t"]
    guard = 0
    while t <= end and guard < 20000:
        guard += 1
        frame = _pose_at(frames, t)
        angles = joint_angles(frame.get("pose")) if frame else None
        if angles:
            times.append(round(t, 3))
            rows.append(angles)
        t += step
    return times, rows


def _distance(a: Sequence[float], b: Sequence[float]) -> float:
    n = min(len(a), len(b))
    if not n:
        return TOLERANCE_DEG
    return sum(abs(a[i] - b[i]) for i in range(n)) / n


def dtw_map(rec: Sequence[Sequence[float]], ref: Sequence[Sequence[float]]) -> Optional[List[int]]:
    """把 rec 的每一行映射到 ref 的下标；拿不到有效路径时返回 None。"""
    n, m = len(rec), len(ref)
    if n < MIN_SAMPLES or m < MIN_SAMPLES:
        return None
    band = max(MIN_SAMPLES, int(round(ALIGN_WINDOW / ALIGN_STEP)))
    inf = float("inf")
    cost = [[inf] * m for _ in range(n)]
    back = [[0] * m for _ in range(n)]  # 0=斜 1=上 2=左

    for i in range(n):
        lo = max(0, i - band)
        hi = min(m - 1, i + band)
        for j in range(lo, hi + 1):
            d = _distance(rec[i], ref[j]) / TOLERANCE_DEG
            if i == 0 and j == 0:
                cost[i][j] = d
                continue
            best, frm = inf, 0
            if i and j and cost[i - 1][j - 1] < best:
                best, frm = cost[i - 1][j - 1], 0
            if i and cost[i - 1][j] < best:
                best, frm = cost[i - 1][j], 1
            if j and cost[i][j - 1] < best:
                best, frm = cost[i][j - 1], 2
            cost[i][j] = d + best
            back[i][j] = frm

    end_j, end_cost = -1, inf
    for j in range(max(0, n - 1 - band), m):
        if cost[n - 1][j] < end_cost:
            end_cost = cost[n - 1][j]
            end_j = j
    if end_j < 0:
        return None

    mapping = [-1] * n
    i, j = n - 1, end_j
    while i >= 0 and j >= 0:
        mapping[i] = j
        if i == 0 and j == 0:
            break
        frm = back[i][j]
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
    return mapping


def score_frames(
    rec_frames: Sequence[Dict[str, Any]],
    teach_frames: Sequence[Dict[str, Any]],
    teach_start: float = 0.0,
    teach_rate: float = 1.0,
    teach_lo: Optional[float] = None,
    teach_hi: Optional[float] = None,
) -> Optional[Dict[str, Any]]:
    """算一条回放的跟随度，返回 ``{ratio, good, scored, buckets}``。

    ``teach_lo`` / ``teach_hi`` 给出这段练习对应的教学区间（录制时的片段起止）：
    只在这段区间里找对齐，否则一条 7 秒的练习可以滑到整门课任何位置去凑分数。
    """
    if not rec_frames or not teach_frames:
        return None

    if teach_lo is not None or teach_hi is not None:
        lo = teach_lo if teach_lo is not None else 0.0
        hi = teach_hi if teach_hi is not None else float("inf")
        teach_frames = [f for f in teach_frames if lo - 0.5 <= f["t"] <= hi + 0.5]
        if len(teach_frames) < MIN_SAMPLES:
            return None

    rec_times, rec_rows = angle_series(rec_frames)
    ref_times, ref_rows = angle_series(teach_frames)
    mapping = dtw_map(rec_rows, ref_rows)
    if mapping is None:
        return None

    duration = rec_frames[-1]["t"]
    if duration <= 0.05:
        return None
    teach_end = teach_frames[-1]["t"]

    buckets: List[Dict[str, Any]] = []
    total, scored, good = 0.0, 0, 0
    for bucket in range(BUCKETS):
        t = duration * (bucket + 0.5) / BUCKETS
        # 采样下标 → DTW 对齐后的教学时间（ref_times 本身就是视频里的绝对时间）
        idx = min(len(rec_times) - 1, max(0, int(round((t - rec_times[0]) / ALIGN_STEP))))
        ref_t = ref_times[mapping[idx]] if ref_times else teach_start + t * teach_rate
        record = _pose_at(rec_frames, t)
        reference = _pose_at(teach_frames, ref_t) if 0 <= ref_t <= teach_end else None
        similarity: Optional[float] = None
        if record and reference:
            a = joint_angles(record.get("pose"))
            b = joint_angles(reference.get("pose"))
            if a is not None and b is not None:
                similarity = max(0.0, min(1.0, 1 - _distance(a, b) / TOLERANCE_DEG))
        if similarity is not None:
            total += similarity
            scored += 1
            if similarity >= GOOD_RATIO:
                good += 1
        buckets.append({"t": round(t, 3), "s": None if similarity is None else round(similarity, 4)})

    # 有效样本太少时（教学区间对不上、骨架缺帧）不写分数：写 0 会让列表里显示
    # 「跟随度 0%」，那是"没算出来"，不是"跳得差"。
    if scored < MIN_SAMPLES:
        return None
    ratio = total / scored
    return {
        "version": SCORE_VERSION,
        "ratio": round(ratio, 4),
        "good": good,
        "scored": scored,
        "buckets": buckets,
        "computed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def _read_json(path: Path) -> Optional[Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def score_session(session_id: str, refresh: bool = False) -> Optional[Dict[str, Any]]:
    """算（或读缓存）一条回放的跟随度，结果同时写回 meta.json。

    帧数太少、帧密度太低的回放直接判为无法评分：早期软件渲染时一条 7 秒的录制
    只存下 8 帧，60 个格子几乎都在重复同一帧，会被算成 90% 以上——那是假高分。
    """
    folder = SESSION_DIR / session_id
    meta = _read_json(folder / "meta.json")
    if not meta:
        return None
    cached = meta.get("follow")
    if not refresh and isinstance(cached, dict) and cached.get("version") == SCORE_VERSION:
        return cached

    video_id = meta.get("video_id")
    if not video_id:
        return None
    rec = _read_json(folder / "poses.json")
    if not rec:
        return None
    rec_frames = rec.get("frames") or []
    duration = float(meta.get("duration") or 0.0)
    if not duration and rec_frames:
        duration = float(rec_frames[-1].get("t") or 0.0)
    density = len(rec_frames) / duration if duration > 1 else 0.0
    if len(rec_frames) < MIN_FRAMES or density < MIN_FPS:
        return None

    teach = _read_json(VIDEO_DIR / video_id / "pose.json")
    if not teach:
        return None

    # 录制时若指定了片段，就在这段区间里对齐。不限制的话，一条 7 秒的练习
    # 能在整门课 100 多秒里随便滑到最像的位置，分数会明显偏高。
    seg_start = meta.get("segment_start")
    seg_end = meta.get("segment_end")
    teach_lo = float(seg_start) if isinstance(seg_start, (int, float)) else None
    teach_hi = float(seg_end) if isinstance(seg_end, (int, float)) else None

    result = score_frames(
        rec_frames,
        teach.get("frames") or [],
        float(meta.get("teach_start") or 0.0),
        float(meta.get("teach_rate") or 1.0),
        teach_lo,
        teach_hi,
    )
    if result is None:
        return None

    meta["follow"] = result
    meta_path = folder / "meta.json"
    try:
        # 先写临时文件再替换：启动预热线程和 /api/sessions/{id}/follow 可能同时改这份 meta
        tmp = meta_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(meta_path)
    except OSError:
        pass
    return result
