"""ONNX Runtime 版姿态引擎：保留 MediaPipe 的 33 关键点与人物掩码输出格式。

模型来自 OpenCV Zoo（Apache License 2.0）：
* 人体检测：person_detection_mediapipe_2023mar.onnx（224x224，SSD）
* 姿态关键点：pose_estimation_mediapipe_2023mar.onnx（256x256，33 点 + 掩码）

推理后端默认 DirectML（Windows 上无需安装 CUDA），可用
DANCEMATE_ORT_PROVIDER=cpu 强制回退 CPU。
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import List, Optional

import cv2
import numpy as np

from ...config import (
    MASK_BACKEND,
    ORT_DETECT_INTERVAL,
    ORT_PROVIDER,
    POSE_THREAD_PRIORITY,
    YOLO_IMGSZ,
    YOLO_MASK_INTERVAL,
)
from ..model_store import ensure_onnx_pose_models, yolo_mask_model_path
from ..perf_tuning import boost_current_thread
from .mp_persondet import MPPersonDet
from .mp_pose import MPPose
from .ort_net import OrtNet, dml_device_label, device_label, select_dml_device

logger = logging.getLogger("dancemate.pose")


def _boost_worker_thread() -> None:
    """推理工作线程创建时提权，减少被音频/编码线程抢占的长尾。"""
    boost_current_thread(POSE_THREAD_PRIORITY)


class OnnxPoseEngine:
    # 96 时全身 1/3 高度的人物只有约 30px 宽，放大到屏幕上是糊的，边缘毛刺会看成一圈光晕；
    # 160 的 PNG 约 1.6~2KB/帧（30fps 约 50KB/s），换来的轮廓清晰度更高。
    MASK_SIZE = int(os.getenv("DANCEMATE_MASK_SIZE", "160"))
    # 检测器连续扑空时允许沿用旧 ROI 的帧数（约 1/4 秒 @30fps）
    PERSON_HOLD_FRAMES = 8
    # 姿态模型失败后的「放大 ROI」补救倍数：半身/贴脸入镜时框太紧会判低置信
    RESCUE_ENLARGE = (1.35, 1.65)
    # 中间帧沿用缓存的 ROI 时，若姿态模型已经连续失败几帧，说明 ROI 跟不上动作或人已经
    # 挪位了——先按比例放宽再送进模型（放宽几乎零成本，等比普通重检出更省）
    ROI_EXPAND_AFTER_MISSES = 3
    ROI_EXPAND_FACTOR = 1.18
    # 可信度守门：把关键点投到同一帧的人体掩码上，落在人外面的比例超过阈值就判这次推理
    # 不可信（表现为骨架飘到天花板/空气里），强制重检一次；仍不可信就当丢帧处理。
    GUARD_MIN_JOINTS = 6
    GUARD_OUTSIDE_RATIO = 0.35
    # 人物锁定：记住上一帧被接受的「躯干中心 + 躯干长度」，这一帧的骨架如果突然整体
    # 挪到别处（按躯干长度衡量）或躯干长度突变，就判成跟丢了——要么重检，要么丢帧。
    # 实测正常跳舞相邻帧的中心位移中位数只有躯干长度的 0.1~0.2 倍，漂移帧则是 3~10 倍。
    TRACK_EMA = 0.35
    # 硬阈值：超过就判跟丢。近景实测正常跳动位移 p99 只有 0.07~0.33 个躯干，
    # 大幅度转身也很少超过 0.6，所以 0.9 已经足够宽松，同时能挡住「跳到别人/背景上」。
    TRACK_MAX_JUMP_TORSO = 0.9
    # 软阈值：位移超过它就"可疑"——先扣住这一帧，等下一帧确认。真的快速移动
    # （起跳、转身）会连续两帧都落在新位置附近，确认后立刻认账，不拖慢动作。
    TRACK_SOFT_JUMP_TORSO = 0.45
    TRACK_PENDING_MATCH = 0.35
    TRACK_TORSO_RATIO = (0.62, 1.62)
    # 没有躯干参考（点太少）时的兜底：相对肩宽/髋宽 0.9 倍
    TRACK_MAX_JUMP_SPAN = 0.9
    # 连续多少帧都与锁定位置对不上就重新锁定（人真的换位置了，不能一直守）
    TRACK_RELOCK_FRAMES = 12
    # 判为跟丢后，是否在同一帧内再跑一次人体检测抢救（远景/手持镜头命中率高，
    # 但每帧多一次检测开销；近景实时可关掉换吞吐）
    TRACK_RETRY_ON_REJECT = True

    def __init__(
        self,
        model_complexity: int = 0,
        static_image_mode: bool = False,
        smooth_landmarks: bool = True,
        name: str = "pose-onnx",
        variant: str = "lite",
        with_segmentation: bool = False,
        provider: str = ORT_PROVIDER,
        detect_interval: int = ORT_DETECT_INTERVAL,
    ) -> None:
        self._with_segmentation = with_segmentation
        self._provider = provider
        self._detect_interval = max(1, detect_interval)
        self._pose: Optional[MPPose] = None
        self._det: Optional[MPPersonDet] = None
        self._person: Optional[np.ndarray] = None
        self._since_detect = 0
        # 单帧推理失败时沿用上一帧骨架，画面不闪断；错误日志 5 秒最多一条
        self._last_pose = None
        self._last_error_at = 0.0
        self._masker = None
        self._mask_png: Optional[bytes] = None
        self._since_mask = 0
        self._mask_pending = False
        self._mask_generation = 0
        self._mask_misses = 0
        self._pose_misses = 0
        # 检测器偶发扑空时沿用上一帧 ROI：站得太近/半身出画时人体检测分会掉到
        # 阈值以下，但姿态模型本身还有把握，整帧丢掉太亏（实测特写场景能救回大半）
        self._person_hold = 0
        self._detect_misses = 0
        self._rescue_hits = 0
        self._guard_hits = 0
        # 人物锁定状态：(中心 x, 中心 y, 躯干长度, 尺度)，单位像素
        self._track: Optional[tuple] = None
        # 上一帧被判成"可疑位移"的位置，用于确认这是真动作还是跟丢
        self._track_pending: Optional[tuple] = None
        self._track_rejects = 0
        self._track_holds = 0
        self._track_reject_streak = 0
        self._pose_miss_streak = 0
        self._miss_frames = 0
        self._lock = threading.Lock()
        self._executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix=name, initializer=_boost_worker_thread
        )
        # 阴影单独一个线程：YOLO 比骨架贵，异步更新，避免拖慢每帧的关键点返回
        self._mask_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix=f"{name}-mask")
        self.providers: List[str] = []
        # 实际绑定的显卡（DirectML）或 CPU，暴露给 /api/perf 做「真的用上 GPU 了吗」自检
        self._device_label = ""
        self._infer_ms_ema = 0.0
        self._frames = 0
        # 模型/EP 初始化失败的原因；非空时 /api/perf 与前端横幅会显示，便于别人排查
        self.init_error = ""

    def _ensure_model(self) -> None:
        if self._pose is not None:
            return
        with self._lock:
            if self._pose is not None:
                return
            try:
                pose_path, det_path = ensure_onnx_pose_models()
            except Exception as exc:  # noqa: BLE001
                # 模型文件不在仓库里（backend/models/ 被 .gitignore 忽略），首次运行要联网下载。
                # 下载失败时给出可执行的提示，而不是让每一帧都抛一个看不懂的堆栈。
                self.init_error = (
                    f"ONNX 姿态模型不可用：{exc}。"
                    "可运行 python download_onnx_models.py 重试，"
                    "或手动把模型放进 backend/models/，"
                    "或设 DANCEMATE_POSE_BACKEND=mediapipe 改用 MediaPipe。"
                )
                raise RuntimeError(self.init_error) from exc
            det_net = OrtNet(str(det_path), provider=self._provider)
            pose_net = OrtNet(str(pose_path), provider=self._provider)
            # 阈值比 Zoo 默认值（0.5）低一档：暗光/半身入镜时 ONNX 静态模型容易
            # 因置信度差一点就整帧丢弃，放宽后可少丢约 20% 的帧（实测 121→96/322）
            self._det = MPPersonDet(str(det_path), scoreThreshold=0.35, net=det_net)
            self._pose = MPPose(str(pose_path), confThreshold=0.3, net=pose_net)
            self.providers = pose_net.providers
            self._device_label = pose_net.device_label
            logger.info("ONNX 姿态模型已加载：%s（%s）", self.providers, self._device_label)

            if MASK_BACKEND == "yolo" and self._with_segmentation:
                mask_path = yolo_mask_model_path(YOLO_IMGSZ)
                if mask_path.exists():
                    from .yolo_seg import YoloSegMasker

                    self._masker = YoloSegMasker(mask_path, imgsz=YOLO_IMGSZ, provider=self._provider)
                else:
                    logger.warning("未找到 YOLO 分割模型 %s，回退 BlazePose 掩码", mask_path)

    def _encode_mask(self, mask: Optional[np.ndarray]) -> Optional[bytes]:
        if mask is None:
            return None
        binary = (np.asarray(mask) > 127).astype(np.uint8) * 255
        resized = cv2.resize(binary, (self.MASK_SIZE, self.MASK_SIZE), interpolation=cv2.INTER_AREA)
        rgba = np.empty((self.MASK_SIZE, self.MASK_SIZE, 4), dtype=np.uint8)
        rgba[..., 0:3] = 255
        rgba[..., 3] = resized
        ok, buffer = cv2.imencode(".png", rgba)
        return buffer.tobytes() if ok else None

    @classmethod
    def _expand_box(cls, box: np.ndarray, shape: tuple) -> np.ndarray:
        """把人体框按比例放宽并裁回画面内，其余字段（分数等）原样保留。

        缓存的 ROI 是「上一帧人在这里」的结论；人一转身、伸手、往前走半步，
        姿态模型就会因为框太紧而判低置信。放宽 18% 恰好把手臂/头部余量补回来，
        又不会把背景里的第二个人圈进来（实测放大到 1.4 倍时框内会混入旁人，
        可见肩宽估计反而变差）。
        """
        height, width = shape[:2]
        x1, y1, x2, y2 = (float(v) for v in box[:4])
        cx, cy = (x1 + x2) / 2.0, (y1 + y2) / 2.0
        half_w = (x2 - x1) * cls.ROI_EXPAND_FACTOR / 2.0
        half_h = (y2 - y1) * cls.ROI_EXPAND_FACTOR / 2.0
        widened = np.array(box, dtype=np.float32, copy=True)
        widened[0] = max(0.0, cx - half_w)
        widened[1] = max(0.0, cy - half_h)
        widened[2] = min(float(width - 1), cx + half_w)
        widened[3] = min(float(height - 1), cy + half_h)
        return widened

    def _detect_person(self, frame_bgr: np.ndarray) -> Optional[np.ndarray]:
        # 检测器比姿态模型更贵，中间帧沿用上一帧的 ROI；丢人时立即重检
        if self._person is not None and self._since_detect < self._detect_interval:
            self._since_detect += 1
            if self._pose_miss_streak >= self.ROI_EXPAND_AFTER_MISSES:
                # 连续失败说明缓存 ROI 已经不准了：先放宽再试，别急着丢整帧
                return self._expand_box(self._person, frame_bgr.shape)
            return self._person
        persons = self._det.infer(frame_bgr)
        self._since_detect = 0
        if persons is None or len(persons) == 0:
            self._detect_misses += 1
            # 检测器扑空不等于人不在：往后退半步、走到画面边缘时检测分常掉到
            # 0.35 以下，而姿态模型拿着旧 ROI 依然能出点。短暂沿用旧 ROI，
            # 连续 PERSON_HOLD_FRAMES 帧都扑空才真正判定「人已离开」。
            if self._person is not None and self._person_hold < self.PERSON_HOLD_FRAMES:
                self._person_hold += 1
                return self._person
            self._person = None
            return None
        self._person_hold = 0
        # 有人物锁定状态时优先选离上一帧位置最近、分数又不差的候选。镜头里有大片
        # 灯带/背景时检测器会冒出第二个人形框，纯按分数挑会把人框挑到墙上去。
        best = persons[int(np.argmax(persons[:, 12]))]
        if self._track is not None and len(persons) > 1:
            scores = persons[:, 12].astype(np.float32)
            top = float(scores.max())
            near = persons[scores >= top * 0.6]
            if len(near) > 0:
                cx = (near[:, 0] + near[:, 2]) / 2.0
                cy = (near[:, 1] + near[:, 3]) / 2.0
                dist = np.hypot(cx - self._track[0], cy - self._track[1])
                index = int(np.argmin(dist))
                # 最近的那个也离得太远（人真的换了位置）就还是按分数来
                limit = (
                    self._track[2] * self.TRACK_MAX_JUMP_TORSO
                    if self._track[2] > 1e-3
                    else self._track[3] * self.TRACK_MAX_JUMP_SPAN
                )
                if dist[index] <= limit:
                    best = near[index]
        self._person = best
        return self._person

    def _pose_frame_metrics(self, result) -> Optional[tuple]:
        """把一次推理结果折算成 (中心 x, 中心 y, 躯干长度, 尺度)，单位都是像素。

        用肩–髋中点当中心、肩中点到髋中点的距离当躯干长度：比整帧包围盒稳，
        摆臂抬腿不会把中心带跑（包围盒正是之前 ROI 跑偏的原因之一）。
        """
        landmarks = result[1]
        if landmarks is None:
            return None
        points = {}
        for index in (11, 12, 23, 24):
            x, y, _z, visibility, _presence = landmarks[index]
            if visibility < 0.3:
                return None
            points[index] = (float(x), float(y))
        shoulder = ((points[11][0] + points[12][0]) / 2.0, (points[11][1] + points[12][1]) / 2.0)
        hip = ((points[23][0] + points[24][0]) / 2.0, (points[23][1] + points[24][1]) / 2.0)
        torso = float(np.hypot(shoulder[0] - hip[0], shoulder[1] - hip[1]))
        span = max(
            float(np.hypot(points[12][0] - points[11][0], points[12][1] - points[11][1])),
            float(np.hypot(points[24][0] - points[23][0], points[24][1] - points[23][1])),
        )
        # 注意：关键点是归一化坐标（0~1，相对帧宽高），不是像素。这里的最小值是
        # 「躯干 / 肩宽至少要占画面的 1%」，用来丢掉几乎缩成一个点的退化结果。
        if torso < 0.01 or span < 0.01:
            return None
        cx = (shoulder[0] + hip[0]) / 2.0
        cy = (shoulder[1] + hip[1]) / 2.0
        return (cx, cy, torso, span)

    def _pose_bbox_metrics(self, result) -> Optional[tuple]:
        """肩/髋不可靠时的兜底尺度：用全部可见点的中位数中心 + 离散程度当尺度。

        模型偶尔会吐出一坨几乎重合的关键点（躯干长度接近 0），这种帧绝不能直接放行，
        否则锁定会被一次退化结果带跑；用可见点整体分布和锁定位置一比就能识破。
        """
        landmarks = result[1]
        if landmarks is None:
            return None
        xs, ys = [], []
        for landmark in landmarks[:-6]:
            x, y, _z, visibility, _presence = landmark
            if visibility >= 0.3:
                xs.append(float(x))
                ys.append(float(y))
        if len(xs) < 6:
            return None
        cx = float(np.median(xs))
        cy = float(np.median(ys))
        scale = float(max(np.std(xs), np.std(ys)))
        if scale < 0.005:
            return None
        return (cx, cy, scale, scale)

    def _track_verdict(self, result) -> str:
        """判断这一帧和锁定的那个人对不对得上：ok 收下、hold 先扣住、reject 直接丢。

        hold 是给「快速但真实」的动作留的口子：单帧跳了 0.45~0.9 个躯干时先不画，
        下一帧还落在同一个新位置附近就认账；只有真正的跟丢（跳到背景、换到别人身上）
        才会连续两帧各在别处，于是被 reject 掉。
        """
        if self._track is None:
            return "ok"
        metrics = self._pose_frame_metrics(result)
        fallback = metrics is None
        if fallback:
            metrics = self._pose_bbox_metrics(result)
        if metrics is None:
            return "ok"
        cx, cy, torso, span = metrics
        tx, ty, tt, ts = self._track
        jump = float(np.hypot(cx - tx, cy - ty))
        if fallback or tt <= 1e-3 or torso <= 1e-3:
            # 退化结果或没有躯干参考：只用「离锁定位置多远」做粗判，阈值放宽到 0.9 个尺度。
            limit = max(tt, ts, 0.05) * self.TRACK_MAX_JUMP_TORSO
            if jump > limit:
                self._track_pending = None
                return "reject"
            return "ok"
        ratio = torso / tt
        if ratio < self.TRACK_TORSO_RATIO[0] or ratio > self.TRACK_TORSO_RATIO[1]:
            self._track_pending = None
            return "reject"
        jump_torso = jump / tt
        if jump_torso > self.TRACK_MAX_JUMP_TORSO:
            self._track_pending = None
            return "reject"
        if jump_torso <= self.TRACK_SOFT_JUMP_TORSO:
            self._track_pending = None
            return "ok"
        # 可疑位移：要么和上一帧的"可疑位置"一致（确认真在动），要么再等一帧。
        pending = self._track_pending
        if pending is not None:
            px, py, pt, _ps = pending
            if float(np.hypot(cx - px, cy - py)) <= self.TRACK_PENDING_MATCH * max(pt, tt):
                self._track_pending = None
                return "ok"
        self._track_pending = metrics
        return "hold"

    def _track_update(self, result) -> None:
        metrics = self._pose_frame_metrics(result)
        if metrics is None:
            return
        if self._track is None:
            self._track = metrics
            return
        alpha = self.TRACK_EMA
        self._track = tuple(old + (new - old) * alpha for old, new in zip(self._track, metrics))

    def _pose_looks_right(self, result) -> bool:
        """关键点是否落在本次推理给出的人体掩码里。

        模型偶尔会把天花板灯带、背景墙当成"人"，回出来的骨架整块飘在画面上方；
        这种时候掩码（分割头）通常还是对着真人的，两者一比对就能识别出来。
        守门只做一次 160×160 的掩码命中检查，单帧不到 0.1ms。
        """
        mask = result[3]
        landmarks = result[1]
        if mask is None or landmarks is None:
            return True
        height, width = mask.shape[:2]
        if height < 8 or width < 8:
            return True
        solid = cv2.dilate((mask > 127).astype(np.uint8), np.ones((5, 5), np.uint8))
        inside = total = 0
        for index in range(11, 29):  # 只看躯干四肢，脸部点对掩码太敏感
            x, y, _z, visibility, _presence = landmarks[index]
            if visibility < 0.3:
                continue
            total += 1
            px = int(round(float(x)))
            py = int(round(float(y)))
            if 0 <= px < width and 0 <= py < height and solid[py, px]:
                inside += 1
        if total < self.GUARD_MIN_JOINTS:
            return True
        return (total - inside) / total <= self.GUARD_OUTSIDE_RATIO

    def _infer(self, frame_bgr: np.ndarray):
        """推理入口：单帧出错（DML 偶发 0x80004005 等）时退回上一帧骨架，避免整条链路卡住。"""
        started = time.perf_counter()
        hit = False
        try:
            pose, mask = self._infer_inner(frame_bgr)
            hit = pose is not None
            return pose, mask
        except Exception as exc:  # noqa: BLE001 - 一帧失败不能中断实时链路
            now = time.time()
            if now - self._last_error_at > 5:
                self._last_error_at = now
                logger.warning("单帧推理失败（%s: %s），沿用上一帧结果", type(exc).__name__, exc)
            self._person = None
            self._since_detect = 0
            return self._last_pose, self._mask_png
        finally:
            # 滚动平均单帧耗时（含检测/后处理/掩码），供 /api/perf 与性能面板判断长尾
            cost = (time.perf_counter() - started) * 1000.0
            self._infer_ms_ema = cost if self._infer_ms_ema <= 0 else self._infer_ms_ema * 0.9 + cost * 0.1
            self._frames += 1
            if not hit:
                self._miss_frames += 1

    def reset_perf(self) -> None:
        """清空单帧耗时统计。

        预热那一帧包含 DirectML 首次编译着色器，动辄几百毫秒；不清掉的话
        `/api/perf` 会拿它当基准，前几十帧都显示几百毫秒，看起来像"GPU 没生效"。
        """
        self._infer_ms_ema = 0.0
        self._frames = 0
        self._miss_frames = 0
        self._detect_misses = 0
        self._pose_misses = 0
        self._rescue_hits = 0
        self._guard_hits = 0
        self._track_rejects = 0
        self._track_holds = 0

    def _infer_inner(self, frame_bgr: np.ndarray):
        self._ensure_model()
        height, width = frame_bgr.shape[:2]
        result = None
        # ROI 不可靠时（上一帧骨架偏了/人快速移动）姿态模型会给出低置信度结果，
        # 立刻丢掉缓存的 ROI、重新跑一次检测器再试一帧，避免直接丢人。
        for _attempt in range(2):
            person = self._detect_person(frame_bgr)
            if person is None:
                self._mask_misses += 1
                if self._mask_misses >= 6:
                    self._reset_mask()
                return None, self._mask_png
            result = self._pose.infer(frame_bgr, person)
            if result is None:
                # 贴脸/半身入镜时旧 ROI 框得太紧，模型因上下文不足判低置信。
                # 放大一档重试（只在失败时发生，正常帧不额外开销），实测能救回大半。
                for factor in self.RESCUE_ENLARGE:
                    result = self._pose.infer(frame_bgr, person, enlarge=factor)
                    if result is not None:
                        self._rescue_hits += 1
                        break
            if result is not None:
                # 关键点必须落在人身上：掩码和关键点来自同一次推理，两者对不上说明
                # ROI 已经跟丢（常见于镜头里有大片天花板/背景灯带），这时候宁可重检
                if not self._pose_looks_right(result):
                    self._guard_hits += 1
                    result = None
                    self._person = None
                    self._since_detect = 0
                    continue
                # 还要和上一帧锁定的人对得上：整块骨架瞬移到别处、或躯干长度突变，
                # 说明这次框到的是别人/背景，丢掉重检。两轮都不过就整帧丢，交给
                # 稳定器补帧，画面表现为骨架停在原处而不是抽搐一下再回来。
                verdict = self._track_verdict(result)
                if verdict == "hold":
                    # 可疑位移：这一帧先不画，等下一帧确认是不是人真的动了。
                    # 画面表现为骨架原地停留一帧（33ms），比抽到别处再回来好得多。
                    # 同一帧里不再重跑检测：下一帧的"确认"才是关键，重检只会多花一次推理。
                    self._track_holds += 1
                    result = None
                    if not self.TRACK_RETRY_ON_REJECT:
                        break
                    continue
                if verdict == "reject":
                    self._track_rejects += 1
                    self._track_reject_streak += 1
                    if self._track_reject_streak >= self.TRACK_RELOCK_FRAMES:
                        # 连着十几帧都对不上，多半是人真的走到了别的位置（换机位、
                        # 跨到画面另一侧），再守下去就永远锁死了——重新锁定。
                        self._track = None
                        self._track_pending = None
                        self._track_update(result)
                        self._track_reject_streak = 0
                        break
                    result = None
                    self._person = None
                    self._since_detect = 0
                    # 跟丢帧默认在同一帧里重检一次（实测能把远景/手持镜头里 40% 的
                    # 空帧救回来大半，代价是这帧多一次检测）；直播近景很少触发。
                    # 想省算力可设 TRACK_RETRY_ON_REJECT=False，直接丢帧交给稳定器补。
                    if not self.TRACK_RETRY_ON_REJECT:
                        break
                    continue
                self._track_reject_streak = 0
                break
            self._person = None
            self._since_detect = 0
        if result is None:
            self._pose_misses += 1
            self._pose_miss_streak += 1
            self._mask_misses += 1
            if self._mask_misses >= 6:
                self._reset_mask()
            return None, self._mask_png
        self._mask_misses = 0
        self._pose_misses = 0
        self._pose_miss_streak = 0
        _bbox, landmarks, _world, mask, _heatmap, _conf = result
        # 模型输出 39 点：前 33 个是关键点（0–32，含鼻子/耳朵/脚踝/脚尖），
        # 后 6 个是辅助点（见 mp_pose._postprocess 注释）。裁掉尾部辅助点即可，
        # 不是砍掉脚部——27–32 与 MediaPipe 路径一致。
        pose = [
            [
                round(float(x) / width, 4),
                round(float(y) / height, 4),
                round(float(z) / width, 4),
                round(float(visibility), 3),
            ]
            for x, y, z, visibility, _presence in landmarks[:-6]
        ]
        self._last_pose = pose
        # 只有通过双重守门（掩码命中 + 与上一帧锁定位置一致）的结果才更新锁定状态，
        # 否则一次漂移就会把「参考位置」带跑，后面整段都跟着错。
        self._track_update(result)
        # 注意：不要用骨架包围盒反推下一帧 ROI。半身入镜/快速摆臂时
        # 可见点包围盒会把 ROI 带偏，实测近一半帧姿态置信度不足直接丢人，
        # 骨架表现为一顿一顿。中间帧沿用检测器给出的 ROI，失败时上面会立即重检。
        if not self._with_segmentation:
            return pose, None
        if self._masker is None:
            return pose, self._encode_mask(mask)
        # YOLO 放到后台线程更新：本帧立即返回最新缓存，不再阻塞关键点
        if not self._mask_pending and (self._mask_png is None or self._since_mask >= YOLO_MASK_INTERVAL):
            self._mask_pending = True
            self._since_mask = 0
            self._mask_executor.submit(self._update_mask, frame_bgr.copy(), self._mask_generation)
        else:
            self._since_mask += 1
        return pose, self._mask_png

    def _update_mask(self, frame_bgr: np.ndarray, generation: int) -> None:
        try:
            fresh = self._masker.mask_png(frame_bgr, self.MASK_SIZE)
            if fresh is not None and generation == self._mask_generation:
                self._mask_png = fresh
        except Exception:  # noqa: BLE001
            logger.exception("YOLO 人物阴影推理失败")
        finally:
            self._mask_pending = False

    def _reset_mask(self) -> None:
        # 让仍在跑的阴影任务作废，避免旧画面的掩码写回新会话
        self._mask_generation += 1
        self._mask_png = None
        self._since_mask = 0
        self._mask_misses = 0

    def reset_tracking(self) -> None:
        """新的练习会话开始时清掉上一段的 ROI 与阴影缓存。"""
        self._person = None
        self._since_detect = 0
        self._person_hold = 0
        self._pose_misses = 0
        self._pose_miss_streak = 0
        self._track = None
        self._track_pending = None
        self._track_reject_streak = 0
        self._reset_mask()

    def info(self) -> dict:
        """给 /api/perf 的自检信息：推理到底跑在哪、单帧多快（不触发模型加载）。"""
        device = self._device_label
        if not device:
            if self._provider == "dml":
                probe = select_dml_device()
                device = device_label(probe.device) if probe is not None else dml_device_label()
            else:
                device = "CPU"
        frames = self._frames
        return {
            "backend": "onnx",
            "provider": self._provider,
            "providers": list(self.providers) or ["（模型未加载）"],
            "device": device,
            "loaded": self._pose is not None,
            "detect_interval": self._detect_interval,
            "infer_ms_avg": round(self._infer_ms_ema, 1),
            "frames": frames,
            "detect_misses": self._detect_misses,
            "pose_misses": self._pose_misses,
            "rescue_hits": self._rescue_hits,
            "guard_hits": self._guard_hits,
            "track_rejects": self._track_rejects,
            "track_holds": self._track_holds,
            "hit_rate": round(1 - self._miss_frames / frames, 3) if frames else 0.0,
            "error": self.init_error,
        }

    # ---------- 同步接口 ----------
    def estimate_sync_with_mask(self, frame_bgr: np.ndarray):
        return self._infer(frame_bgr)

    def estimate_sync(self, frame_bgr: np.ndarray):
        pose, _mask = self._infer(frame_bgr)
        return pose

    def estimate_jpeg_sync(self, data: bytes):
        frame = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        if frame is None:
            return None
        return self.estimate_sync(frame)

    # ---------- 异步接口（实时链路用） ----------
    async def estimate_jpeg_with_mask(self, data: bytes):
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._executor, self._estimate_jpeg_sync, data)

    async def estimate_jpeg_with_mask_timed(self, data: bytes):
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._executor, self._estimate_jpeg_timed, data)

    async def estimate_jpeg(self, data: bytes):
        pose, _mask = await self.estimate_jpeg_with_mask(data)
        return pose

    async def estimate_frame(self, frame_bgr: np.ndarray):
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._executor, self.estimate_sync, frame_bgr)

    def _estimate_jpeg_sync(self, data: bytes):
        frame = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        if frame is None:
            return None, None
        return self._infer(frame)

    def _estimate_jpeg_timed(self, data: bytes):
        started = time.perf_counter()
        frame = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        decoded = time.perf_counter()
        if frame is None:
            empty = {"decode_ms": round((decoded - started) * 1000, 1), "infer_ms": 0.0, "mask_ms": 0.0}
            return None, None, empty
        pose, mask = self._infer(frame)
        finished = time.perf_counter()
        return pose, mask, {
            "decode_ms": round((decoded - started) * 1000, 1),
            "infer_ms": round((finished - decoded) * 1000, 1),
            "mask_ms": 0.0,
        }

    def close(self) -> None:
        self._pose = None
        self._det = None
        self._executor.shutdown(wait=False)
        self._mask_executor.shutdown(wait=False)
