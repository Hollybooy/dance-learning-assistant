"""实时跟练 WebSocket：低延时骨架推流 + 练习录制。

协议：
    客户端 → 服务端
        binary                 JPEG 帧（保持摄像头原始比例，长边 480，q=0.55）
        {"type":"record_start","video_id":..,"segment_index":..,"title":..}
        {"type":"record_stop"}
        {"type":"ping"}
    服务端 → 客户端
        {"type":"ready","record_fps":12,"server_ms":..}
        {"type":"pose","pose":[[x,y,z,v],..]|null,"mask":"<灰度PNG base64>|null","server_ms":..,"stages":{"decode_ms":..,"infer_ms":..,"mask_ms":..},"dropped":n,
         "stale":bool,"held_ms":..,"hold_ms":..,"ts":..}
        stale=true 表示本帧没检测到人、骨架是沿用的上一帧（held_ms 为已沿用多久，
        hold_ms 为上限），前端按 held_ms/hold_ms 淡出，到点自然消失而不是硬切。
        {"type":"record_started","session_id":..}
        {"type":"record_stopped","session":{...}}
        {"type":"pong"}
        {"type":"error","message":..}

低延时策略：每帧推理未完成时直接丢弃新帧（不排队），链路始终只处理最新画面。
"""

from __future__ import annotations

import asyncio
import base64
import collections
import json
import logging
import time
from typing import Any, Dict, Optional

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from ..config import POSE_SMOOTH, RECORD_FPS
from ..services.follow_score import score_session
from ..services.pose_engine import PoseStabilizer, live_pose_engine
from ..services.session_store import SessionRecorder
from ..services.video_store import video_store

logger = logging.getLogger("dancemate.ws")
router = APIRouter()

# 实时链路的到达统计：前端到底有没有在推帧、推得多快，是"骨架慢"最先要分清的事。
# 只保留最近 2 秒多的时间戳，用于 /api/perf 诊断，不参与任何推理逻辑。
_ARRIVALS: "collections.deque[float]" = collections.deque(maxlen=120)
_LINK = {"frames": 0, "errors": 0}


def link_stats() -> dict:
    """最近窗口内的到达帧率与帧间隔，供 /api/perf 使用。"""
    stamps = list(_ARRIVALS)
    intervals = [(b - a) * 1000.0 for a, b in zip(stamps, stamps[1:])]
    intervals.sort()
    n = len(intervals)
    fps = 0.0
    if n and stamps[-1] > stamps[0]:
        fps = (len(stamps) - 1) / (stamps[-1] - stamps[0])
    pick = (lambda q: intervals[min(n - 1, int(q * (n - 1)))]) if n else (lambda q: None)
    return {
        "total_frames": _LINK["frames"],
        "errors": _LINK["errors"],
        "fps": round(fps, 1),
        "interval_ms": {
            "p50": round(pick(0.5), 1) if n else None,
            "p95": round(pick(0.95), 1) if n else None,
        },
        "idle_s": round(time.monotonic() - stamps[-1], 1) if stamps else None,
        "client": _LINK.get("client"),
    }


@router.websocket("/ws/practice")
async def practice_socket(ws: WebSocket) -> None:
    await ws.accept()

    # 每次新会话重置上一段的检测 ROI 与阴影缓存，避免沿用旧画面
    reset_tracking = getattr(live_pose_engine, "reset_tracking", None)
    if callable(reset_tracking):
        reset_tracking()

    send_lock = asyncio.Lock()
    state: Dict[str, Any] = {
        "busy": False,
        "dropped": 0,
        "closed": False,
        # 最近一次稳定后的骨架与人物掩码：录制与推理解耦后，录制帧就用它们
        "latest_pose": None,
        "latest_mask": None,
        # 推理异常只报一次给前端，避免逐帧刷包
        "reported_error": False,
    }
    recorder: Optional[SessionRecorder] = None
    stabilizer = PoseStabilizer(POSE_SMOOTH)

    async def send_json(payload: Dict[str, Any]) -> None:
        async with send_lock:
            await ws.send_json(payload)

    async def process_frame(data: bytes) -> None:
        if state["closed"]:
            return
        if state["busy"]:
            # 上一帧还在推理 → 丢弃，保证端到端只有 1 帧延时。
            # 但仍要回执：前端按「一帧一回」释放在途名额，不回执会让名额卡到超时才复位（表现为画面卡住）
            state["dropped"] += 1
            try:
                await send_json({"type": "skip", "dropped": state["dropped"]})
            except Exception:  # noqa: BLE001 - 连接已断
                state["closed"] = True
            return
        state["busy"] = True
        try:
            started = time.perf_counter()
            pose, mask, stages = await live_pose_engine.estimate_jpeg_with_mask_timed(data)
            # 漂移帧剔除 + 自适应平滑 + 丢帧补齐（实时显示与录制共用同一结果）
            pose, held_ms, hold_ms = stabilizer.filter_meta(pose)
            state["latest_pose"] = pose
            state["latest_mask"] = mask
            server_ms = (time.perf_counter() - started) * 1000.0
            await send_json(
                {
                    "type": "pose",
                    "pose": pose,
                    # 人物分割掩码（灰度 PNG base64），前端着色绘制人物阴影
                    "mask": base64.b64encode(mask).decode("ascii") if mask else None,
                    "server_ms": round(server_ms, 1),
                    "stages": stages,
                    "dropped": state["dropped"],
                    # 本帧是否为「丢帧补齐」的沿用骨架，以及已沿用多久/上限多久：
                    # 前端据此淡出，避免补帧到点后骨架突然消失
                    "stale": held_ms > 0,
                    "held_ms": held_ms,
                    "hold_ms": hold_ms,
                    "ts": round(time.time(), 4),
                }
            )
            state["dropped"] = 0
        except (WebSocketDisconnect, RuntimeError):
            state["closed"] = True
        except Exception as exc:  # noqa: BLE001
            _LINK["errors"] += 1
            logger.exception("实时推理失败")
            # 只报一次：模型没下载到、onnxruntime 缺失这类问题会每帧都失败，
            # 逐帧回包会把 WebSocket 刷爆，而前端至少要拿到一条能看懂的原因。
            if not state["reported_error"]:
                state["reported_error"] = True
                try:
                    await send_json(
                        {
                            "type": "error",
                            "message": f"姿态识别失败：{exc}",
                            "hint": "若刚 clone 项目，请先运行 python download_onnx_models.py，"
                            "或设 DANCEMATE_POSE_BACKEND=mediapipe",
                        }
                    )
                except Exception:  # noqa: BLE001 - 连接已断
                    state["closed"] = True
        finally:
            state["busy"] = False

    await send_json({"type": "ready", "record_fps": RECORD_FPS})

    try:
        while True:
            message = await ws.receive()
            if message["type"] == "websocket.disconnect":
                break

            data = message.get("bytes")
            if data is not None:
                _LINK["frames"] += 1
                _ARRIVALS.append(time.monotonic())
                # 录制与推理解耦：推理忙时也按帧率存帧，骨架沿用最近一次稳定结果，
                # 这样录制帧率不再被推理吞吐卡住（回放更流畅）
                if recorder is not None:
                    recorder.submit(data, state["latest_pose"], state["latest_mask"])
                asyncio.create_task(process_frame(data))
                continue

            text = message.get("text")
            if not text:
                continue

            try:
                command = json.loads(text)
            except json.JSONDecodeError:
                continue

            kind = command.get("type")

            if kind == "client_stats":
                # 浏览器自报的采集速率/编码耗时/相机延迟：服务端指标看不出"慢在采集还是慢在显示"
                _LINK["client"] = {
                    key: value for key, value in command.items() if key != "type"
                } | {"at": round(time.time(), 1)}
                continue

            if kind == "record_start":
                if recorder is not None:
                    await recorder.stop()
                    recorder = None

                video_id = command.get("video_id")
                segment_index = command.get("segment_index")
                video_meta = video_store.get(video_id) if video_id else None
                segment = None
                if video_meta and isinstance(segment_index, int):
                    segments = video_meta.get("segments") or []
                    if 0 <= segment_index < len(segments):
                        segment = segments[segment_index]

                title = command.get("title") or (
                    f"{video_meta['title']} · 片段 {segment_index + 1}"
                    if video_meta and isinstance(segment_index, int)
                    else "自由练习回放"
                )

                teach_time = command.get("teach_time")
                teach_rate = command.get("teach_rate")
                recorder = SessionRecorder(
                    title=title,
                    video_id=video_id,
                    video_title=video_meta["title"] if video_meta else None,
                    segment_index=segment_index,
                    segment_start=segment["start"] if segment else None,
                    segment_end=segment["end"] if segment else None,
                    teach_start=float(teach_time) if isinstance(teach_time, (int, float)) else None,
                    teach_rate=float(teach_rate) if isinstance(teach_rate, (int, float)) and teach_rate > 0 else None,
                )
                await send_json(
                    {"type": "record_started", "session_id": recorder.id, "title": title}
                )

            elif kind == "record_stop":
                if recorder is None:
                    await send_json({"type": "error", "message": "当前没有进行中的录制"})
                    continue
                recorder_id = recorder.id
                meta = await recorder.stop()
                recorder = None
                if not meta.get("frame_count"):
                    # 一帧都没抓到（按下录制就断线/摄像头没起来）：
                    # 留一条 0 帧的会话只会在 History 里显示破图和「0 帧」，
                    # 直接清掉并把原因告诉前端。
                    from ..services.session_store import session_store

                    session_store.delete(recorder_id)
                    await send_json(
                        {
                            "type": "error",
                            "message": "这一遍没有抓到任何画面（摄像头或网络中断），未保存回放",
                        }
                    )
                    continue
                # 跟随度放到后台算（读两端 pose.json 再做 DTW，几十到几百毫秒），
                # 先回包让前端立刻跳回放页，History 的进度条随后自动带上分数
                asyncio.create_task(asyncio.to_thread(score_session, meta["id"]))
                await send_json({"type": "record_stopped", "session": meta})

            elif kind == "ping":
                await send_json({"type": "pong", "ts": round(time.time(), 4)})

    except WebSocketDisconnect:
        pass
    except Exception:  # noqa: BLE001
        logger.exception("WebSocket 异常关闭")
    finally:
        state["closed"] = True
        if recorder is not None:
            try:
                await recorder.stop()
            except Exception:  # noqa: BLE001
                logger.exception("关闭时保存录制失败")
        try:
            await ws.close()
        except Exception:  # noqa: BLE001
            pass
