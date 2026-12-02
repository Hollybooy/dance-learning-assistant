"""统计一条回放的骨架漂移情况：整块瞬移帧、躯干长度突变、关节越界。

用法：
    backend\\.venv\\Scripts\\python.exe tools\\drift_check.py <session_id> [<session_id> ...]

背景：实时跟练里最刺眼的问题不是"抖动"而是"抽搐"——骨架上一秒还在人身上，
下一秒整块跳到背景/天花板。这个脚本按躯干长度归一化，把这种人眼一眼就能看出
来的坏帧量出来，改完之后用同一个口径对比。
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent / "backend"
sys.path.insert(0, str(BACKEND_DIR))

from app.config import SESSION_DIR  # noqa: E402


def metrics(pose):
    """(中心 x, 中心 y, 躯干长度) —— 用肩中点与髋中点，摆臂抬腿不会带跑中心。"""
    if not pose or len(pose) < 25:
        return None
    points = {}
    for index in (11, 12, 23, 24):
        point = pose[index]
        if not point or point[3] < 0.3:
            return None
        points[index] = (point[0], point[1])
    shoulder = ((points[11][0] + points[12][0]) / 2, (points[11][1] + points[12][1]) / 2)
    hip = ((points[23][0] + points[24][0]) / 2, (points[23][1] + points[24][1]) / 2)
    torso = math.hypot(shoulder[0] - hip[0], shoulder[1] - hip[1])
    if torso < 0.01:
        return None
    return ((shoulder[0] + hip[0]) / 2, (shoulder[1] + hip[1]) / 2, torso)


def analyse(session_dir: Path) -> dict:
    meta = json.loads((session_dir / "meta.json").read_text(encoding="utf-8"))
    frames = json.loads((session_dir / "poses.json").read_text(encoding="utf-8"))["frames"]
    total = spikes = torsos = 0
    prev = None
    worst = 0.0
    for frame in frames:
        cur = metrics(frame.get("pose"))
        if cur is None:
            prev = None
            continue
        total += 1
        if prev is not None:
            jump = math.hypot(cur[0] - prev[0], cur[1] - prev[1]) / prev[2]
            ratio = cur[2] / prev[2]
            worst = max(worst, jump)
            if jump > 1.3:
                spikes += 1
            if ratio < 0.62 or ratio > 1.62:
                torsos += 1
        prev = cur
    return {
        "id": session_dir.name,
        "title": meta.get("title", ""),
        "frames": len(frames),
        "measured": total,
        "spikes": spikes,
        "spike_rate": round(spikes / max(total - 1, 1), 4),
        "torso_jumps": torsos,
        "worst_jump_torso": round(worst, 2),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="骨架漂移统计")
    parser.add_argument("sessions", nargs="*", help="会话 id（不给就统计全部）")
    args = parser.parse_args()
    ids = args.sessions or sorted(path.name for path in SESSION_DIR.iterdir() if path.is_dir())
    rows = []
    for session_id in ids:
        target = SESSION_DIR / session_id
        if not (target / "poses.json").exists():
            print(f"{session_id}: 没有 poses.json，跳过")
            continue
        rows.append(analyse(target))
    if not rows:
        return 1
    print(f"{'会话':<16}{'帧数':>7}{'可测量':>8}{'瞬移帧':>8}{'瞬移率':>9}{'躯干突变':>9}{'最大瞬移(躯干)':>14}")
    for row in rows:
        print(
            f"{row['id']:<16}{row['frames']:>7}{row['measured']:>8}{row['spikes']:>8}"
            f"{row['spike_rate'] * 100:>8.2f}%{row['torso_jumps']:>9}{row['worst_jump_torso']:>14}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
