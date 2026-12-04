"""DanceMate 后端入口。

启动：
    cd backend
    python -m venv .venv && .venv\\Scripts\\activate
    pip install -r requirements.txt
    python run.py            # http://127.0.0.1:8000
"""

from __future__ import annotations

import asyncio
import logging
import re
import threading
from contextlib import asynccontextmanager

import numpy as np
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from .api import sessions, videos, voice, ws_practice
from .config import (
    DATA_DIR,
    FRONTEND_DIR,
    POSE_SMOOTH,
    TTS_BACKEND,
    TTS_CPU_THREADS,
    VOICE_CPU_THREADS,
    VOICE_ENABLED,
    WHISPER_MODEL,
    ensure_dirs,
)
from .services.pose_engine import live_pose_engine
from .services.tts import tts
from .services.video_store import video_store
from .services.voice_assistant import voice_assistant
from .services.builtin_bundle import bundle_info

logger = logging.getLogger("dancemate.main")

# /diag.html 上报的浏览器自检结果（只在内存里保留最近一次，用于对照 /api/perf）
_DIAG: dict = {}
# 内置课程（js/catalog.js 的 backendId）在本机的导入情况，见 _check_builtin_courses()
_BUILTIN: dict = {"linked": 0, "missing": []}

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
)


def _warmup_pose_engine() -> None:
    """提前加载模型并跑一帧，避免用户第一帧等 2 秒以上。"""
    frame = np.zeros((480, 640, 3), dtype=np.uint8)
    live_pose_engine.estimate_sync_with_mask(frame)
    # 预热帧含着色器编译（DirectML 首次可达数百毫秒），别让它污染 /api/perf 的平均耗时
    live_pose_engine.reset_perf()


def _quiet_windows_disconnect_noise() -> None:
    """Windows 上浏览器中断 Range 请求时，asyncio 会打一堆 ConnectionResetError 红字。

    它来自 proactor 的 _call_connection_lost（客户端已断开后再 shutdown socket），
    对功能没有任何影响，但会把 cmd 窗口刷成一片红色，看起来像程序崩了。
    """
    if not isinstance(asyncio.get_event_loop_policy(), asyncio.WindowsProactorEventLoopPolicy):
        return
    loop = asyncio.get_running_loop()
    previous = loop.get_exception_handler()

    def handler(loop_obj, context):  # type: ignore[no-untyped-def]
        exc = context.get("exception")
        if isinstance(exc, (ConnectionResetError, ConnectionAbortedError)):
            return
        if previous is not None:
            previous(loop_obj, context)
        else:
            loop_obj.default_exception_handler(context)

    loop.set_exception_handler(handler)


def _check_builtin_courses() -> None:
    """检查内置课程（js/catalog.js 里的 backendId）在本机数据目录里是否存在。

    backend/data 不进 git，所以别人 clone 下来时这些 ID 一定不存在：课程会静默
    退回"纯视频播放"（没有教学骨架、没有阴影、跟随度算不出来）。这里提前把情况
    打进日志并在 /api/health 里暴露，前端会提示去跑 import_builtin.py。
    """
    global _BUILTIN
    catalog = FRONTEND_DIR / "js" / "catalog.js"
    try:
        text = catalog.read_text(encoding="utf-8")
    except OSError:
        return
    linked = re.findall(r"backendId:\s*'([0-9a-zA-Z_-]+)'", text)
    known = {item["id"] for item in video_store.list()}
    missing = [video_id for video_id in linked if video_id not in known]
    _BUILTIN = {"linked": len(linked), "missing": missing}
    if missing:
        logger.warning(
            "内置课程骨架未导入：%s 在后端不存在（共 %s 个关联课程缺 %s 个）。"
            "课程会回退成纯视频播放。运行 python backend/import_builtin.py 可补齐。",
            missing,
            len(linked),
            len(missing),
        )



def _warm_follow_scores() -> None:
    """后台补齐历史回放的跟随度缓存（每条 ~0.1~0.4s），History 的进度条才不会空着。"""
    from .services.follow_score import SCORE_VERSION, score_session
    from .services.session_store import session_store

    for item in session_store.list():
        if not item.get("video_id"):
            continue
        cached = item.get("follow") or {}
        if cached.get("version") == SCORE_VERSION:
            continue
        try:
            score_session(item["id"])
        except Exception:  # noqa: BLE001
            logging.getLogger("dancemate.score").exception(
                "回放跟随度计算失败：%s", item.get("id")
            )


@asynccontextmanager
async def lifespan(_: FastAPI):
    ensure_dirs()
    _quiet_windows_disconnect_noise()
    # 内置课程的骨架/掩码随仓库打包，这里解到数据目录，clone 下来即有教学骨架
    from .services.builtin_bundle import ensure_builtin_bundles

    ensure_builtin_bundles()
    _check_builtin_courses()
    # 预热放到后台线程：首次运行可能要下载 5~17MB 姿态模型（国内常常很慢甚至超时），
    # 之前 await 它会让整个应用在下载期间不可访问——别人 clone 下来打开页面就是
    # "连接被拒绝"，看起来像项目根本跑不起来，其实是卡在模型下载上。
    def _warm_pose() -> None:
        try:
            _warmup_pose_engine()
        except Exception:  # noqa: BLE001
            logging.getLogger("dancemate.startup").exception(
                "姿态引擎预热失败：首帧会现场加载；若模型没下载成功，前端会弹出原因"
            )

    threading.Thread(target=_warm_pose, name="pose-warm", daemon=True).start()
    if TTS_BACKEND == "kokoro":
        # 后台加载 Kokoro（首次还可能要下 350MB），不拖慢启动；未就绪时前端用浏览器语音
        threading.Thread(target=tts.warm, name="tts-warm", daemon=True).start()
    # 历史回放的跟随度缓存放在后台补，不阻塞启动
    threading.Thread(target=_warm_follow_scores, name="score-warm", daemon=True).start()
    await voice_assistant.start()
    yield
    voice_assistant.stop()
    live_pose_engine.close()


app = FastAPI(title="DanceMate API", version="1.0.0", lifespan=lifespan)

# 本地开发时前端可能跑在其它端口（如 Live Server 5500）
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(videos.router)
app.include_router(sessions.router)
app.include_router(voice.router)
app.include_router(ws_practice.router)


@app.get("/api/health")
async def health():
    return {
        "status": "ok",
        "service": "dancemate",
        "pose": live_pose_engine.info(),
        # 内置课程在本机的导入情况：缺失时前端提示去跑 import_builtin.py
        "builtin": _BUILTIN,
        "bundle": bundle_info(),
    }


@app.post("/api/diag")
async def diag_report(payload: dict):
    """接收 /diag.html 的浏览器自检结果（抓帧/编码/rAF 实测）。

    服务端指标看不出"慢在浏览器还是慢在模型"，这份数据能直接对上：
    encode p50 若是几十毫秒 → 模型/链路问题；若是几百毫秒以上 → 浏览器侧读回或渲染被拖住。
    """
    global _DIAG
    _DIAG = payload
    logger.info(
        "浏览器自检：rAF=%s fps，编码 p50=%sms",
        payload.get("raf", {}).get("fps"),
        (payload.get("cam") or payload.get("synth") or {}).get("encode", {}).get("p50"),
    )
    return {"ok": True}


@app.get("/api/perf")
async def perf():
    """性能自检：姿态推理实际跑在哪块 GPU、语音链路是否都在 CPU。

    排查「为什么还是慢」时先看这里：device 应显示独立显卡（如 GTX 1650 Ti），
    providers 里应有 DmlExecutionProvider；落到 CPU 说明驱动/包版本有问题。
    """
    return {
        "pose": live_pose_engine.info(),
        # 前端是否真的在推帧、推得多快（骨架慢时先看这里，分清"没推帧"还是"推了但慢"）
        "live": ws_practice.link_stats(),
        "smoothing": POSE_SMOOTH,
        # /diag.html 上报的浏览器自检（最近一次）
        "diag": _DIAG,
        "voice": {
            "enabled": bool(VOICE_ENABLED),
            "device": "cpu",
            "whisper": WHISPER_MODEL,
            "cpu_threads": VOICE_CPU_THREADS,
        },
        "tts": {
            "backend": TTS_BACKEND,
            "device": "cpu",
            "cpu_threads": TTS_CPU_THREADS,
        },
    }


# 练习帧、缩略图等静态资源
app.mount("/media", StaticFiles(directory=DATA_DIR), name="media")

# 前端静态页面（放在最后，避免覆盖 /api 路由）
class _NoCacheStaticFiles(StaticFiles):
    """前端脚本改动频繁：禁止浏览器强缓存旧 JS，每次都向服务端校验 ETag。"""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


app.mount("/", _NoCacheStaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")
