"""端到端自检：模拟一次录制（WS 推帧 → 停止），确认跟随度在后台算完并写进 meta。

用法：backend/.venv/Scripts/python.exe tools/record_check.py --frames 90
"""

from __future__ import annotations

import argparse
import asyncio
import json
import time
import urllib.request
from pathlib import Path

import websockets

ROOT = Path(__file__).resolve().parents[1]
VIDEO_ID = "39182f8bdb23"  # 内置课程《古风燃脂 第一课》


def api(path: str):
    with urllib.request.urlopen(f"http://127.0.0.1:8000{path}") as res:
        return json.loads(res.read().decode("utf-8"))


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--frames", type=int, default=90)
    parser.add_argument("--fps", type=float, default=20.0)
    args = parser.parse_args()

    source = sorted((ROOT / "backend/data/sessions/93eed490b4b3/frames").glob("*.jpg"))
    if not source:
        raise SystemExit("找不到测试帧")
    frames = source[: args.frames]

    async with websockets.connect("ws://127.0.0.1:8000/ws/practice", max_size=None) as ws:
        await ws.send(json.dumps({"type": "hello", "role": "practice"}))
        await ws.send(
            json.dumps(
                {
                    "type": "record_start",
                    "video_id": VIDEO_ID,
                    "segment_index": 0,
                    "teach_time": 0.0,
                    "teach_rate": 1.0,
                    "title": "自检录制",
                },
            )
        )
        session_id = None
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not session_id:
            msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=5))
            if msg.get("type") == "record_started":
                session_id = msg["session_id"]
        if not session_id:
            raise SystemExit("没有收到 record_started")

        for path in frames:
            await ws.send(path.read_bytes())
            await asyncio.sleep(1 / args.fps)
        await asyncio.sleep(0.6)

        await ws.send(json.dumps({"type": "record_stop"}))
        stopped = None
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and not stopped:
            msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=15))
            if msg.get("type") == "record_stopped":
                stopped = msg["session"]
        if not stopped:
            raise SystemExit("没有收到 record_stopped")

    print("录制完成：", session_id, "帧", stopped["frame_count"], "时长", stopped["duration"])

    # 跟随度是后台任务算的，给它几秒，然后确认接口和列表里都能读到
    follow = None
    for _ in range(40):
        await asyncio.sleep(0.5)
        try:
            follow = api(f"/api/sessions/{session_id}/follow")
            break
        except Exception:  # noqa: BLE001
            continue
    if not follow:
        raise SystemExit("跟随度没有算出来")

    listed = next(
        (item for item in api("/api/sessions")["items"] if item["id"] == session_id), None
    )
    print(
        "跟随度：",
        f"平均 {follow['ratio'] * 100:.0f}%",
        f"良好 {follow['good']}/{follow['scored']}",
        "| 列表里带 follow：",
        bool(listed and listed.get("follow")),
    )
    if not (listed and listed.get("follow")):
        raise SystemExit("列表没有带上 follow，History 的学习进度会空着")

    api_call = urllib.request.Request(f"http://127.0.0.1:8000/api/sessions/{session_id}", method="DELETE")
    with urllib.request.urlopen(api_call) as res:
        print("清理测试回放：", res.status)


asyncio.run(main())
