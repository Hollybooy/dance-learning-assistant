"""实时跟练链路延迟探针（不依赖浏览器，直接打 WebSocket）。

用途：怀疑"摄像头慢半拍"时，先量清楚延迟到底出在浏览器侧还是后端侧。
脚本按前端同样的参数（长边 480、JPEG q55、2 帧在途）把一段本地视频推给
`/ws/practice`，统计服务端各阶段耗时和"发送→回包"的往返时间。

用法（在 backend/.venv 里跑，或先 pip install opencv-python-headless websockets）：

    python tools/ws_latency_probe.py --video backend/data/videos/<id>/source.mp4
    python tools/ws_latency_probe.py --video a.mp4 --url ws://127.0.0.1:8000/ws/practice --fps 30

读法：
  * server_ms  服务端处理一帧的总耗时（解码 + 推理 + 掩码编码）
  * e2e        本脚本发送一帧到收到对应回包的时间，含网络往返
  * infer_ms   姿态推理本体耗时；若这里很高，看 /api/perf 确认推理是不是跑在 GPU 上
  * skipped    服务端因忙丢掉的帧数；持续 > 0 说明后处理跟不上推流帧率
"""

from __future__ import annotations

import argparse
import asyncio
import collections
import json
import statistics
import sys
import time
from pathlib import Path

import cv2
import numpy as np
import websockets

LONG_SIDE = 480
JPEG_QUALITY = 55
ACK_TIMEOUT = 0.5


def load_frames(path: Path, limit: int) -> list[bytes]:
    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        raise SystemExit(f"打不开视频：{path}")
    frames: list[bytes] = []
    while len(frames) < limit:
        ok, frame = cap.read()
        if not ok:
            break
        h, w = frame.shape[:2]
        scale = min(1.0, LONG_SIDE / max(h, w))
        if scale < 1.0:
            frame = cv2.resize(frame, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
        ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, JPEG_QUALITY])
        if ok:
            frames.append(buf.tobytes())
    cap.release()
    if not frames:
        raise SystemExit(f"没读到任何帧：{path}")
    return frames


def pct(values: list[float], q: float) -> float:
    if not values:
        return float("nan")
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round(q * (len(ordered) - 1)))))
    return ordered[idx]


def fmt(values: list[float], label: str) -> str:
    if not values:
        return f"  {label:<10} -"
    return (
        f"  {label:<10} p50 {statistics.median(values):6.2f}  "
        f"p95 {pct(values, 0.95):6.2f}  max {max(values):6.2f}  (n={len(values)})"
    )


async def run(args: argparse.Namespace) -> int:
    frames = load_frames(Path(args.video), args.frames)
    stats: dict[str, list[float]] = collections.defaultdict(list)
    skipped = 0
    lost = 0
    received = 0
    closed = asyncio.Event()

    async with websockets.connect(args.url, max_size=None) as ws:
        pending: collections.deque[tuple[float, float]] = collections.deque()
        slots = asyncio.Semaphore(max(1, args.inflight))

        async def reader() -> None:
            nonlocal skipped, lost, received
            try:
                async for raw in ws:
                    msg = json.loads(raw)
                    kind = msg.get("type")
                    if kind == "skip":
                        # 服务端忙时回 skip，这一帧不会有 pose 回包：对应地丢掉最早的
                        # 在途记录，否则后面的回包会全部错位一帧，e2e 凭空多出 33ms
                        if pending:
                            pending.popleft()
                        skipped += 1
                        slots.release()
                        continue
                    if kind != "pose":
                        continue
                    received += 1
                    now = time.perf_counter()
                    # 回包按 FIFO 对应发送顺序：多帧在途时近似但不精确，看分布够用
                    if pending:
                        sent_at, _ = pending.popleft()
                        stats["e2e"].append((now - sent_at) * 1000)
                    slots.release()
                    stages = msg.get("stages") or {}
                    if isinstance(msg.get("server_ms"), (int, float)):
                        stats["server_ms"].append(float(msg["server_ms"]))
                    for key in ("decode_ms", "infer_ms", "mask_ms"):
                        val = stages.get(key)
                        if isinstance(val, (int, float)):
                            stats[key].append(float(val))
            except websockets.ConnectionClosed:
                pass
            finally:
                closed.set()

        reader_task = asyncio.create_task(reader())
        interval = 1.0 / max(1.0, args.fps)
        t0 = time.perf_counter()
        sent = 0
        for i, blob in enumerate(frames):
            due = t0 + i * interval
            delay = due - time.perf_counter()
            if delay > 0:
                await asyncio.sleep(delay)
            try:
                await asyncio.wait_for(slots.acquire(), ACK_TIMEOUT)
            except asyncio.TimeoutError:
                lost += 1
                continue
            pending.append((time.perf_counter(), 0.0))
            await ws.send(blob)
            sent += 1
        # 等最后几帧的回包
        deadline = time.perf_counter() + args.settle
        while pending and time.perf_counter() < deadline:
            await asyncio.sleep(0.02)
        lost += len(pending)
        pending.clear()
        reader_task.cancel()
        try:
            await reader_task
        except asyncio.CancelledError:
            pass
        del closed

    elapsed = time.perf_counter() - t0
    print(f"\n发送 {sent} 帧 / {elapsed:.2f}s（{sent / elapsed:.1f} fps 有效），回包 {received}，skip {skipped}，超时未回 {lost}")
    for key in ("server_ms", "e2e", "decode_ms", "infer_ms", "mask_ms"):
        print(fmt(stats[key], key))
    if not stats["server_ms"]:
        print("没有收到任何 pose 回包：确认后端已启动、payload 是二进制 JPEG 帧、路径是 /ws/practice")
        return 1
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="实时跟练 WebSocket 延迟探针")
    ap.add_argument("--video", required=True, help="用于推流的本地视频（建议一段真实练习录像）")
    ap.add_argument("--url", default="ws://127.0.0.1:8000/ws/practice")
    ap.add_argument("--frames", type=int, default=150, help="最多推多少帧")
    ap.add_argument("--fps", type=float, default=30.0, help="推流帧率，和后端/摄像头一致才接近真实")
    ap.add_argument(
        "--inflight",
        type=int,
        default=2,
        help="同时在途的帧数（前端默认 2；设 1 可量出单帧的真实往返）",
    )
    ap.add_argument("--settle", type=float, default=0.6, help="发完后等最后几帧回包的时间")
    args = ap.parse_args()
    if args.fps <= 0:
        args.frames = max(1, args.frames)
    return asyncio.run(run(args))


if __name__ == "__main__":
    sys.exit(main())
