"""内置课程骨架包：把仓库自带的 builtin/poses.zip 解到数据目录。

为什么需要它：内置课程（古风燃脂 + 6 个舞种）的视频本体随仓库放在 assets/media，
但教学骨架（pose.json）、人物掩码（masks.bin）、分段缩略图是分析产物，存在
backend/data/videos/<id>/ 下，而 backend/data 不进 git。少了这些，课程会静默
退化成"纯视频播放"——跟练时看不到教学骨架，看上去像骨骼识别坏了。

所以把这些分析结果打成一个 13MB 的压缩包放进仓库，首次启动自动解包，
别人 clone 下来不跑任何脚本也能直接跟练。
"""

from __future__ import annotations

import json
import logging
import re
import threading
import zipfile
from pathlib import Path

from ..config import FRONTEND_DIR, VIDEO_DIR

logger = logging.getLogger("dancemate.builtin")

BUNDLE = FRONTEND_DIR / "builtin" / "poses.zip"
CATALOG = FRONTEND_DIR / "js" / "catalog.js"

_lock = threading.Lock()
_state: dict = {"extracted": 0, "skipped": False, "error": ""}


def _wanted_ids() -> list[str]:
    try:
        text = CATALOG.read_text(encoding="utf-8")
    except OSError:
        return []
    seen: list[str] = []
    for video_id in re.findall(r"backendId:\s*'([0-9a-zA-Z_-]+)'", text):
        if video_id not in seen:
            seen.append(video_id)
    return seen


def _extract_one(video_id: str) -> bool:
    """解一个课程：已经完整（meta+pose）就跳过，避免覆盖用户自己的数据。"""
    folder = VIDEO_DIR / video_id
    if (folder / "meta.json").exists() and (folder / "pose.json").exists():
        return False
    folder.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(BUNDLE) as zf:
        for name in zf.namelist():
            if not name.startswith(f"{video_id}/"):
                continue
            target = folder / name[len(video_id) + 1 :]
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(name) as src:
                data = src.read()
            if target.suffix == ".json":
                # meta.json 是项目内生成的可信内容；解析一遍顺带校验没坏
                json.loads(data.decode("utf-8"))
            target.write_bytes(data)
    return True


def ensure_builtin_bundles() -> dict:
    """把内置课程骨架解包到数据目录（幂等，失败只记日志不影响启动）。"""
    global _state
    if not BUNDLE.exists():
        return _state
    wanted = _wanted_ids()
    if not wanted:
        return _state
    with _lock:
        extracted = 0
        for video_id in wanted:
            try:
                if _extract_one(video_id):
                    extracted += 1
            except Exception:  # noqa: BLE001
                logger.exception("内置课程骨架解包失败：%s", video_id)
                _state["error"] = f"解包失败：{video_id}"
                return _state
        _state = {"extracted": extracted, "skipped": extracted == 0, "error": ""}
        if extracted:
            logger.info(
                "已从 builtin/poses.zip 解包 %s 个内置课程的骨架数据（%s）",
                extracted,
                "首次运行，之后不会重复",
            )
    return _state


def bundle_info() -> dict:
    return {**_state, "bundle": BUNDLE.exists(), "size_mb": round(BUNDLE.stat().st_size / 1048576, 1) if BUNDLE.exists() else 0}
