"""运行时性能顺手工具（不引入依赖）。

目前只有一件事：给当前线程提优先级。Windows 上实时链路里 JPEG 编解码、掩码
编码、音频采集、日志都在抢 CPU，推理线程被调度器挤一下就是几十毫秒的长尾；
提到 ABOVE_NORMAL 基本能消掉这类抖动，又不用像实时优先级那样冒饿死系统的风险。

用在线程池的 initializer 里（见 onnx_pose/engine.py 与 pose_engine.py），
只影响当前线程，不改变进程整体优先级。
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

_ABOVE_NORMAL = 0x00008000


def boost_current_thread(enable: bool = True) -> None:
    """把当前线程优先级提到 ABOVE_NORMAL（仅 Windows，失败静默）。"""
    if not enable:
        return
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetCurrentThread()
        ok = bool(kernel32.SetThreadPriority(handle, _ABOVE_NORMAL))
        if not ok:
            logger.debug("SetThreadPriority 失败（err=%s）", kernel32.GetLastError())
    except Exception:  # noqa: BLE001 - 非 Windows 或受限环境，保持可用
        logger.debug("线程提权不可用，忽略", exc_info=True)
