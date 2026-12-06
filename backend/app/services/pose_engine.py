"""MediaPipe Pose 封装（兼容 Legacy Solutions 与 Tasks API）。

关键设计（低延时）：
* 每个引擎固定单线程执行器，推理严格串行，避免 MediaPipe 实例并发不安全；
* 实时链路只保留"最新一帧"，旧帧直接丢弃（不排队），端到端延时稳定在 1 帧推理时间；
* 模型复杂度默认 Lite，输入分辨率由前端压到长边 480（保持原始比例，不做裁切）；
* mediapipe >= 0.10.20 / 1.x 已移除 legacy solutions 时，自动切换到 Tasks API。
"""

from __future__ import annotations

import asyncio
import logging
import math
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import List, Optional

import cv2
import numpy as np

from ..config import ORT_PROVIDER, POSE_BACKEND, POSE_MODEL_COMPLEXITY, POSE_MODEL_VARIANT, POSE_SMOOTH
from .model_store import ensure_pose_model
from .perf_tuning import boost_current_thread

logger = logging.getLogger("dancemate.pose")


def _boost_worker_thread() -> None:
    """推理线程创建时提权，避免被浏览器/音频线程抢占而产生长尾卡顿。"""
    boost_current_thread(True)


class PoseEngine:
    """串行执行 MediaPipe Pose 推理的引擎。"""

    MASK_SIZE = 96  # 人物分割掩码统一缩放到的边长（前端再拉伸绘制）

    def __init__(
        self,
        model_complexity: int = POSE_MODEL_COMPLEXITY,
        static_image_mode: bool = False,
        smooth_landmarks: bool = True,
        name: str = "pose",
        variant: str = POSE_MODEL_VARIANT,
        with_segmentation: bool = False,
    ) -> None:
        self._model_complexity = model_complexity
        self._static_image_mode = static_image_mode
        self._smooth = smooth_landmarks
        self._variant = variant
        self._with_segmentation = with_segmentation
        self._impl: Optional[str] = None
        self._pose = None
        self._lock = threading.Lock()
        self._executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix=name, initializer=_boost_worker_thread
        )
        self._timestamp_ms = 0
        # 右侧补边后，真实画面宽度占整幅的比例（1.0 表示没有补边）
        self._pad_ratio = 1.0

    # ---------- 内部 ----------

    def _ensure_model(self):
        if self._pose is not None:
            return self._pose
        with self._lock:
            if self._pose is not None:
                return self._pose

            import mediapipe as mp

            self._mp = mp
            legacy = getattr(mp, "solutions", None)
            legacy_pose = getattr(legacy, "pose", None) if legacy else None

            if legacy_pose is not None:
                self._impl = "solutions"
                self._pose = legacy_pose.Pose(
                    static_image_mode=self._static_image_mode,
                    model_complexity=self._model_complexity,
                    smooth_landmarks=self._smooth,
                    enable_segmentation=self._with_segmentation,
                    min_detection_confidence=0.5,
                    min_tracking_confidence=0.5,
                )
            else:
                from mediapipe.tasks import python as mp_python
                from mediapipe.tasks.python import vision

                self._impl = "tasks"
                model_path = ensure_pose_model(self._variant)
                options = vision.PoseLandmarkerOptions(
                    base_options=mp_python.BaseOptions(model_asset_path=str(model_path)),
                    running_mode=vision.RunningMode.VIDEO,
                    num_poses=1,
                    min_pose_detection_confidence=0.5,
                    min_pose_presence_confidence=0.5,
                    min_tracking_confidence=0.5,
                    output_segmentation_masks=self._with_segmentation,
                )
                self._pose = vision.PoseLandmarker.create_from_options(options)
        return self._pose

    # ---------- 同步接口（离线分析用） ----------

    def _encode_mask(self, result) -> Optional[bytes]:
        """提取人物分割掩码并编码为 PNG。

        形状信息必须放在 alpha 通道（RGB 全白、A=人物区域），
        前端用 source-in 合成直接染色；灰度亮度通道无法参与 canvas 合成。
        掩码来自与骨架同一次推理（MediaPipe 自带人物分割），无需额外模型。
        """
        masks = getattr(result, "segmentation_masks", None)
        if not masks:
            return None
        raw = masks[0].numpy_view()
        binary = (raw[..., 0] > 0.5).astype(np.uint8) * 255
        if self._pad_ratio < 1.0:
            # 掩码是按补边后的画面算的，先切掉右侧那几列黑边再缩放
            keep = max(1, int(round(binary.shape[1] * self._pad_ratio)))
            binary = binary[:, :keep]
        resized = cv2.resize(binary, (self.MASK_SIZE, self.MASK_SIZE), interpolation=cv2.INTER_AREA)
        rgba = np.empty((self.MASK_SIZE, self.MASK_SIZE, 4), dtype=np.uint8)
        rgba[..., 0:3] = 255
        rgba[..., 3] = resized
        ok, buf = cv2.imencode(".png", rgba)
        return bytes(buf) if ok else None

    def _format_landmarks(self, landmarks) -> List[List[float]]:
        return [
            [
                round(lm.x, 4),
                round(lm.y, 4),
                round(lm.z, 4),
                round(getattr(lm, "visibility", 1.0) or 1.0, 3),
            ]
            for lm in landmarks
        ]

    def _detect(self, frame_bgr: np.ndarray):
        """执行一次推理，返回 (landmarks, result)。"""
        pose = self._ensure_model()
        height, width = frame_bgr.shape[:2]
        # MediaPipe 的 ImageFrame 要求行字节 4 字节对齐。宽度×3 不能被 4 整除时
        # （674 / 854 / 641 / 630…），带分割输出的推理会在掩码回投影阶段触发原生
        # 断言 `image_frame.cc:415 Check failed: 1 == ChannelSize() (1 vs. 4)`，
        # 直接把整个进程干掉（不是 Python 异常，捕获不到）。右侧补 1~3 列黑边到
        # 4 的倍数即可，归一化坐标再按真实宽度还原，误差 < 0.5% 像素。
        pad = (-width) % 4
        self._pad_ratio = width / (width + pad) if pad else 1.0
        if pad:
            frame_bgr = cv2.copyMakeBorder(
                frame_bgr, 0, 0, 0, pad, cv2.BORDER_CONSTANT, value=(0, 0, 0)
            )
        rgb = np.ascontiguousarray(cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB))
        rgb.flags.writeable = False

        if self._impl == "solutions":
            result = pose.process(rgb)
            landmarks = result.pose_landmarks.landmark if result.pose_landmarks else None
        else:
            image = self._mp.Image(image_format=self._mp.ImageFormat.SRGB, data=rgb)
            # 时间戳必须来自真实单调时钟：原来写死「每帧 +33ms」，实际帧率不足 30 时
            # Tasks API 会以为帧间隔恒定 33ms，跟踪平滑度被放大，动作看起来更拖。
            now_ms = int(time.monotonic() * 1000.0)
            self._timestamp_ms = now_ms if now_ms > self._timestamp_ms else self._timestamp_ms + 1
            result = pose.detect_for_video(image, self._timestamp_ms)
            landmarks = result.pose_landmarks[0] if result.pose_landmarks else None
        if pad and landmarks:
            # 把补边后的归一化 x 还原到真实画面宽度
            ratio = self._pad_ratio
            for lm in landmarks:
                lm.x *= ratio
        return landmarks, result

    def estimate_sync(self, frame_bgr: np.ndarray) -> Optional[List[List[float]]]:
        """返回 33 个关键点 [[x, y, z, visibility], ...]，未检测到返回 None。"""
        landmarks, _ = self._detect(frame_bgr)
        if not landmarks:
            return None
        return self._format_landmarks(landmarks)

    def estimate_sync_with_mask(
        self, frame_bgr: np.ndarray
    ) -> "tuple[Optional[List[List[float]]], Optional[bytes]]":
        """返回 (关键点, 人物掩码 PNG)；未检测到人时返回 (None, None)。"""
        landmarks, result = self._detect(frame_bgr)
        if not landmarks:
            return None, None
        return self._format_landmarks(landmarks), self._encode_mask(result)

    def info(self) -> dict:
        """给 /api/perf 的自检信息。"""
        return {
            "backend": "mediapipe",
            "provider": "cpu",
            "providers": ["CPUExecutionProvider"],
            "device": "CPU",
            "loaded": self._pose is not None,
            # 从 ONNX 降级过来的原因（为空表示没降级）
            "error": POSE_INIT_ERROR,
        }

    def reset_perf(self) -> None:
        """MediaPipe 这里没有耗时段，保留接口是为了和 ONNX 引擎统一调用。"""

    def estimate_jpeg_sync(self, data: bytes) -> Optional[List[List[float]]]:
        frame = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        if frame is None:
            return None
        return self.estimate_sync(frame)

    # ---------- 异步接口（实时链路用） ----------

    async def estimate_jpeg(self, data: bytes) -> Optional[List[List[float]]]:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._executor, self.estimate_jpeg_sync, data)

    async def estimate_jpeg_with_mask(
        self, data: bytes
    ) -> "tuple[Optional[List[List[float]]], Optional[bytes]]":
        """推理并返回 (关键点, 人物掩码 PNG)，供实时阴影绘制。"""
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._executor, self._estimate_jpeg_mask_sync, data)

    async def estimate_jpeg_with_mask_timed(self, data: bytes):
        """同 estimate_jpeg_with_mask，但附带解码/推理/掩码各阶段耗时（毫秒）。"""
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._executor, self._estimate_jpeg_mask_sync_timed, data)

    def _estimate_jpeg_mask_sync_timed(self, data: bytes):
        started = time.perf_counter()
        frame = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        decoded = time.perf_counter()
        if frame is None:
            empty = {"decode_ms": round((decoded - started) * 1000, 1), "infer_ms": 0.0, "mask_ms": 0.0}
            return None, None, empty
        landmarks, result = self._detect(frame)
        inferred = time.perf_counter()
        pose = self._format_landmarks(landmarks) if landmarks else None
        mask = self._encode_mask(result) if landmarks else None
        encoded = time.perf_counter()
        return pose, mask, {
            "decode_ms": round((decoded - started) * 1000, 1),
            "infer_ms": round((inferred - decoded) * 1000, 1),
            "mask_ms": round((encoded - inferred) * 1000, 1),
        }

    def _estimate_jpeg_mask_sync(self, data: bytes):
        frame = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        if frame is None:
            return None, None
        return self.estimate_sync_with_mask(frame)

    async def estimate_frame(self, frame_bgr: np.ndarray) -> Optional[List[List[float]]]:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._executor, self.estimate_sync, frame_bgr)

    def close(self) -> None:
        try:
            if self._pose is not None:
                self._pose.close()
        finally:
            self._pose = None
            self._executor.shutdown(wait=False)


def create_pose_engine(**kwargs):
    """按 DANCEMATE_POSE_BACKEND 选择 MediaPipe 或 ONNX Runtime（GPU）实现。

    auto：装了 onnxruntime 且两个 ONNX 模型都在本地时才走 GPU，否则回退 MediaPipe。
    任何一步失败都不让应用起不来：ONNX 初始化失败（没装 onnxruntime、模型下载不到、
    DirectML 初始化异常）会自动降级到 MediaPipe，并把原因记进 POSE_INIT_ERROR，
    前端与本机日志都能看到，而不是"画面上什么骨架都没有"。
    """
    global POSE_INIT_ERROR

    backend = POSE_BACKEND
    if backend == "auto":
        import importlib.util

        from .model_store import onnx_models_ready

        backend = "onnx" if importlib.util.find_spec("onnxruntime") and onnx_models_ready() else "mediapipe"
    if backend == "onnx":
        try:
            from .onnx_pose import OnnxPoseEngine

            logger.info("姿态推理后端：ONNX Runtime（provider=%s）", ORT_PROVIDER)
            return OnnxPoseEngine(**kwargs)
        except Exception as exc:  # noqa: BLE001
            POSE_INIT_ERROR = f"ONNX 后端不可用（{exc}），已回退 MediaPipe"
            logger.warning("%s", POSE_INIT_ERROR)
    logger.info("姿态推理后端：MediaPipe（CPU）")
    return PoseEngine(**kwargs)


# 最近一次后端降级的原因（空字符串表示按预期选到后端）；/api/health 与前端横幅会读它
POSE_INIT_ERROR = ""


# 实时链路共享引擎：所有 WebSocket 会话串行使用，保证 CPU 不被多路抢占；
# 开启人物分割掩码（与骨架同一次推理，供前端绘制人物阴影）
live_pose_engine = create_pose_engine(
    model_complexity=POSE_MODEL_COMPLEXITY, name="pose-live", with_segmentation=True
)


class PoseStabilizer:
    """实时骨架稳定器：异常漂移帧剔除 + 自适应平滑 + 丢帧补齐。

    - 漂移检测：用可见关节位移的**中位数**衡量整帧跳变（对个别点噪声不敏感），
      超过阈值判定为漂移帧，连续少量漂移帧直接沿用上一帧（等于补帧）；
      连续多帧大跳变则接受——那是真实的快速移动或重新入镜，不能永久冻结。
    - 逐点钳制：整帧平稳但个别关节瞬间飞出（典型误识别），单独钳回上一帧位置。
    - 自适应平滑：位移越大 alpha 越高（跟手），位移越小越平滑（去抖动）。
    - 丢帧补齐：短暂检测不到人（丢帧/遮挡）时沿用上一骨架，超过时限才置空。
    """

    # 核心关节：头/肩/肘/腕/髋/膝/踝——漂移检测只看这些，
    # 避免大量低可见度或静止点稀释中位数信号
    CORE_JOINTS = (0, 11, 12, 13, 14, 15, 16, 23, 24, 25, 26, 27, 28)
    # 手部点：手腕 + 6 个手指关节（高频抖动源，单独加强平滑）
    HAND_JOINTS = frozenset((15, 16, 17, 18, 19, 20, 21, 22))
    # 判定「整块骨架瞬移」的位移下限（归一化坐标、中位关节位移）与确认帧数
    SUSPECT_JUMP_FLOOR = 0.34
    SUSPECT_MATCH = 0.3
    SUSPECT_CONFIRM = 3
    # 连续挂起上限：再稳也不能把人冻住，超过这么多帧就认账重新锁定
    SUSPECT_MAX_BLOCK = 9

    # 三档平滑强度（DANCEMATE_POSE_SMOOTH）：
    #   light（默认）：不整帧冻结，改用 max_step 速度限幅（每帧最多走 0.16 归一化单位），
    #                  静止 alpha 0.85；快速动作能跟上，又不会瞬移
    #   on（原默认） ：更稳，适合光线差、单人讲解场景，静止跟随滞后约 18ms
    #   off          ：只做单点钳制与丢帧补齐，完全不插值，适合调试或追求极致跟手
    _PRESETS = {
        "light": dict(jump=0.18, joint=0.5, max_drift=0, alpha_min=0.85, alpha_max=0.97,
                      hand=0.8, hold=0.5, max_step=0.16),
        "on": dict(jump=0.14, joint=0.45, max_drift=1, alpha_min=0.68, alpha_max=0.95,
                   hand=0.5, hold=0.6, max_step=0.0),
        "off": dict(jump=float("inf"), joint=float("inf"), max_drift=0, alpha_min=1.0,
                    alpha_max=1.0, hand=1.0, hold=0.4, max_step=0.0),
    }

    def __init__(self, mode: str = POSE_SMOOTH) -> None:
        name = (mode or "light").strip().lower()
        preset_name = name if name in self._PRESETS else "on"
        preset = self._PRESETS[preset_name]
        self.mode = preset_name
        self.jump_threshold = preset["jump"]
        self.per_joint_limit = preset["joint"]
        self.max_hold_drift = preset["max_drift"]
        self.alpha_min = preset["alpha_min"]
        self.alpha_max = preset["alpha_max"]
        self.hand_alpha_cap = preset["hand"]
        self.hold_seconds = preset["hold"]
        # 每帧单点最大位移（归一化坐标）；0 表示不启用（走老的「整帧冻结」策略）
        self.max_step = float(preset.get("max_step", 0.0))
        self._prev: Optional[List[List[float]]] = None
        self._hold_until = 0.0
        self._drift_streak = 0
        # 整块骨架瞬移（识别跟丢到别的人/背景）的确认机制：先挂起，连续
        # SUSPECT_CONFIRM 帧都指向同一个新位置才承认人真的换位置了
        self._suspect: Optional[List[List[float]]] = None
        self._suspect_n = 0
        self._suspect_block = 0
        self.rejected = 0
        # 当前骨架是「补帧」时，记下首次丢人的时刻，供前端做淡出
        self._lost_at = 0.0
        self._stale_ms = 0.0

    @classmethod
    def _median_jump(cls, pose: List[List[float]], prev: List[List[float]]) -> float:
        dists: List[float] = []
        for i in cls.CORE_JOINTS:
            if i >= len(pose) or i >= len(prev):
                continue
            cur, old = pose[i], prev[i]
            if not cur or not old or len(cur) < 4 or len(old) < 4:
                continue
            if cur[3] < 0.3 or old[3] < 0.3:
                continue
            dists.append(math.hypot(cur[0] - old[0], cur[1] - old[1]))
        if not dists:
            return 0.0
        dists.sort()
        return dists[len(dists) // 2]

    def filter_meta(
        self, pose: Optional[List[List[float]]]
    ) -> "tuple[Optional[List[List[float]]], float, int]":
        """同 filter，额外返回 (补帧已持续毫秒, 补帧上限毫秒)。

        前端据此把沿用的骨架渐隐：stale_ms=0 表示本帧是真的检测结果，
        否则骨架正在「撑住」，越接近上限越透明，避免到点硬切消失。
        """
        filtered = self.filter(pose)
        return filtered, self._stale_ms, int(self.hold_seconds * 1000)

    def filter(self, pose: Optional[List[List[float]]]) -> Optional[List[List[float]]]:
        now = time.perf_counter()

        # 没检测到人：短时间内补帧（沿用上一骨架），超时才承认丢失
        if not pose:
            if self._prev is not None and now < self._hold_until:
                if not self._lost_at:
                    self._lost_at = now
                self._stale_ms = round((now - self._lost_at) * 1000.0, 1)
                return self._prev
            self._lost_at = 0.0
            self._stale_ms = 0.0
            return None

        # 真实结果回来了：补帧计时清零（漂移剔除属于平滑，不算丢帧，不淡出）
        self._lost_at = 0.0
        self._stale_ms = 0.0

        if self._prev is None:
            self._prev = [list(p) if p else None for p in pose]  # type: ignore[arg-type]
            self._hold_until = now + self.hold_seconds
            return self._prev

        jump = self._median_jump(pose, self._prev)
        if self.max_step > 0 and jump > max(self.SUSPECT_JUMP_FLOOR, self.max_step * 2.2):
            # 整块骨架突然出现在别的位置（典型是 ROI 跟丢到背景/天花板，或者
            # 框到了画面里的第二个人）。单帧就信它会让画面「抽搐」一下再回来，
            # 所以先挂起：连续几帧都落在同一个新位置才承认人真的挪过去了。
            if self._suspect is not None and self._median_jump(pose, self._suspect) < self.SUSPECT_MATCH:
                self._suspect_n += 1
            else:
                self._suspect = [list(p) if p else None for p in pose]  # type: ignore[list-item]
                self._suspect_n = 1
            self._suspect_block += 1
            if self._suspect_n < self.SUSPECT_CONFIRM and self._suspect_block < self.SUSPECT_MAX_BLOCK:
                self.rejected += 1
                self._hold_until = now + self.hold_seconds
                return self._prev
            # 确认（或连续挂起太久）：人确实在快速移动/换位置，重新锁定。
            # 没有这个兜底，一路小跑或急转身时每帧位置都在变，会永远锁在原地。
            self._suspect = None
            self._suspect_n = 0
            self._suspect_block = 0
            self._prev = [list(p) if p else None for p in pose]  # type: ignore[list-item]
            self._hold_until = now + self.hold_seconds
            return self._prev
        self._suspect = None
        self._suspect_n = 0
        self._suspect_block = 0

        if jump > self.jump_threshold and self.max_step <= 0 and self._drift_streak < self.max_hold_drift:
            # 异常漂移帧：剔除，沿用上一帧
            self._drift_streak += 1
            return self._prev
        self._drift_streak = 0

        # 自适应平滑：动得越快越跟手，动得越慢越稳
        alpha = min(self.alpha_max, self.alpha_min + jump * 12.0)
        out: List[List[float]] = []
        for i, (cur, old) in enumerate(zip(pose, self._prev)):
            if not cur:
                out.append(old)
                continue
            if not old or len(old) < 4 or len(cur) < 4:
                out.append(list(cur))
                continue
            d = math.hypot(cur[0] - old[0], cur[1] - old[1])
            if d > self.per_joint_limit and jump <= self.jump_threshold:
                # 个别关节瞬间飞出（误识别）：钳回上一帧位置，可见度取当前值
                out.append([old[0], old[1], old[2], cur[3]])
                continue
            # 手部点识别噪声大：无论快慢都压低平滑系数上限，抑制抽搐
            alpha_j = min(alpha, self.hand_alpha_cap) if i in self.HAND_JOINTS else alpha
            nx = old[0] + (cur[0] - old[0]) * alpha_j
            ny = old[1] + (cur[1] - old[1]) * alpha_j
            if self.max_step > 0:
                # 速度限幅：单帧位移封顶。快动作既不会被整帧丢弃（旧策略会冻结再跳），
                # 也不会因为一次误识别直接瞬移到画面另一头（实测约 7~11% 的帧会触发跳跃阈值）。
                sx, sy = nx - old[0], ny - old[1]
                step = math.hypot(sx, sy)
                if step > self.max_step:
                    k = self.max_step / step
                    nx, ny = old[0] + sx * k, old[1] + sy * k
            out.append(
                [
                    round(nx, 4),
                    round(ny, 4),
                    round(old[2] + (cur[2] - old[2]) * alpha_j, 4),
                    cur[3],
                ]
            )
        self._prev = out
        self._hold_until = now + self.hold_seconds
        return out
