"""把 ONNX Runtime 包装成 cv2.dnn.Net 的最小接口，便于复用 OpenCV Zoo 的前后处理。

除了前向，这里还负责「把 DirectML 绑到正确的显卡上」并把结果打印出来：
双显卡笔记本上默认 device_id 有时会落到核显，核显跑 DirectML 比独显慢一个数量级
（本机实测 26ms vs 3.2ms/帧），而配置看起来完全正常——所以必须显式选卡 + 日志可查。
"""

from __future__ import annotations

import functools
import logging
from pathlib import Path
from typing import Any, Optional

import numpy as np
import onnxruntime as ort

from ...config import DML_DEVICE

logger = logging.getLogger("dancemate.pose")
_warned: set[str] = set()

# 厂商优先级：独显里 NVIDIA / AMD 的 DirectML 实现明显快于 Intel 核显
_VENDOR_RANK = {"nvidia": 3, "amd": 2, "intel": 1}
_CPU_FALLBACK = "CPUExecutionProvider"


def _meta(device) -> dict:
    try:
        return dict(device.metadata or {})
    except Exception:  # noqa: BLE001 - 不同 ORT 版本字段可能不同
        return {}


def _memory_mb(meta: dict) -> int:
    text = str(meta.get("DxgiVideoMemory", "0")).upper().replace("MB", "").strip()
    try:
        return int(float(text))
    except ValueError:
        return 0


def _device_rank(device) -> tuple:
    """独显优先 → NVIDIA/AMD 优先 → 显存大的优先。"""
    meta = _meta(device)
    vendor = str(getattr(device, "vendor", "") or "").lower()
    discrete = 1 if str(meta.get("Discrete", "0")) == "1" else 0
    vendor_rank = next((rank for key, rank in _VENDOR_RANK.items() if key in vendor), 0)
    return (discrete, vendor_rank, _memory_mb(meta))


def device_label(device) -> str:
    """人类可读的显卡名，用于日志与 /api/perf。"""
    meta = _meta(device)
    vendor = str(getattr(device, "vendor", "") or "").strip()
    description = str(meta.get("Description", "")).strip()
    # 有些驱动把厂商名也塞进了 Description（"NVIDIA NVIDIA GeForce ..."），去重一下
    if vendor and description and vendor.lower() in description.lower():
        parts = [description]
    else:
        parts = [piece for piece in (vendor, description) if piece]
    name = " ".join(parts).strip() or "DirectML 设备"
    suffix = []
    if meta.get("DxgiAdapterNumber") is not None:
        suffix.append(f"adapter {meta['DxgiAdapterNumber']}")
    if _memory_mb(meta):
        suffix.append(f"{_memory_mb(meta)} MB")
    if str(meta.get("Discrete", "0")) == "1":
        suffix.append("独显")
    return f"{name}（{'，'.join(suffix)}）" if suffix else name


@functools.lru_cache(maxsize=4)
def select_dml_device(preference: str = "") -> Optional[Any]:
    """按 DANCEMATE_DML_DEVICE 挑一块 DirectML 设备。

    返回 None 表示当前 ORT 不支持按设备绑定（老版本），调用方退回默认 device_id。
    """
    if not hasattr(ort, "get_ep_devices"):
        return None
    try:
        devices = [device for device in ort.get_ep_devices() if device.ep_name == "DmlExecutionProvider"]
    except Exception:  # noqa: BLE001 - 枚举失败不影响默认路径
        logger.debug("枚举 DirectML 设备失败", exc_info=True)
        return None
    if not devices:
        return None

    pref = (preference or DML_DEVICE or "auto").strip().lower()
    if pref not in ("", "auto"):
        if pref.isdigit():
            adapter = int(pref)
            for device in devices:
                if int(_meta(device.device).get("DxgiAdapterNumber", -1)) == adapter:
                    return device
        else:
            for device in devices:
                text = f"{getattr(device.device, 'vendor', '')} {_meta(device.device).get('Description', '')}"
                if pref in text.lower():
                    return device
        logger.warning(
            "DANCEMATE_DML_DEVICE=%s 未匹配到显卡，改用自动选择；候选：%s",
            pref,
            "，".join(device_label(device.device) for device in devices),
        )
    return max(devices, key=lambda device: _device_rank(device.device))


def dml_device_label() -> str:
    """会话还没加载时也能报告「将会」用哪块显卡。"""
    device = select_dml_device()
    return device_label(device.device) if device is not None else "DirectML（默认设备）"


class OrtNet:
    def __init__(self, model_path: str, provider: str = "dml") -> None:
        available = ort.get_available_providers()
        options = ort.SessionOptions()
        options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        self.session: Optional[ort.InferenceSession] = None
        self.device_label = "CPU"

        if provider == "dml" and "DmlExecutionProvider" in available:
            self.device_label = self._init_dml(model_path, options)
        elif provider == "cuda" and "CUDAExecutionProvider" in available:
            self.session = ort.InferenceSession(
                model_path,
                sess_options=options,
                providers=["CUDAExecutionProvider", _CPU_FALLBACK],
            )
            self.device_label = "CUDA"
        else:
            if provider != "cpu" and provider not in _warned:
                # 静默回退 CPU 会让实时链路慢 3~5 倍，却看不出配置哪里错了，必须显式告警
                _warned.add(provider)
                logger.warning(
                    "请求的 %s 执行提供程序不可用（可用：%s），已回退 CPU；"
                    "实时骨架会明显变慢。装 onnxruntime-directml 或把 DANCEMATE_ORT_PROVIDER 改成 cpu 可消除此警告",
                    provider,
                    ", ".join(available),
                )
            self.session = ort.InferenceSession(
                model_path, sess_options=options, providers=[_CPU_FALLBACK]
            )
            self.device_label = "CPU"

        self.providers = self.session.get_providers()
        # 关键自检：绑了独显却因为驱动问题回退 CPU 时，这一行日志就是唯一线索
        logger.info(
            "ONNX 会话：%s → providers=%s，设备=%s",
            Path(model_path).name,
            self.providers,
            self.device_label,
        )
        self._input = self.session.get_inputs()[0]
        self._output_names = [output.name for output in self.session.get_outputs()]
        self._blob: np.ndarray | None = None

    def _init_dml(self, model_path: str, options: ort.SessionOptions) -> str:
        """把会话绑到指定的 DirectML 设备；失败则退回默认 DML 设备。"""
        device = select_dml_device()
        if device is not None and hasattr(options, "add_provider_for_devices"):
            try:
                options.add_provider_for_devices([device], {})
                self.session = ort.InferenceSession(model_path, sess_options=options)
                return device_label(device.device)
            except Exception:  # noqa: BLE001 - 绑定失败不该挡住启动
                logger.exception("按设备绑定 DirectML 失败，退回默认 DML 设备")
                self.session = None

        self.session = ort.InferenceSession(
            model_path,
            sess_options=options,
            providers=["DmlExecutionProvider", _CPU_FALLBACK],
        )
        return device_label(device.device) if device is not None else "DirectML（默认设备）"

    # ---- cv2.dnn.Net 兼容接口 ----
    def setPreferableBackend(self, _backend_id: int) -> None:  # noqa: N802
        pass

    def setPreferableTarget(self, _target_id: int) -> None:  # noqa: N802
        pass

    def setInput(self, blob: np.ndarray) -> None:  # noqa: N802
        data = np.ascontiguousarray(blob, dtype=np.float32)
        shape = self._input.shape
        # 模型要 NCHW 而传入 NHWC（或反之）时自动转置，避免两套模型各写一份预处理
        if len(shape) == 4 and isinstance(shape[1], int) and shape[1] == 3 and data.shape[1] != 3:
            data = np.transpose(data, (0, 3, 1, 2))
        elif len(shape) == 4 and isinstance(shape[3], int) and shape[3] == 3 and data.shape[3] != 3:
            data = np.transpose(data, (0, 2, 3, 1))
        self._blob = data

    def forward(self, _names=None):  # noqa: N802
        if self._blob is None:
            raise RuntimeError("OrtNet.forward 前必须先 setInput")
        results = self.session.run(self._output_names, {self._input.name: self._blob})
        # 检测模型的 ONNX 输出顺序是 [score, box]，而 OpenCV Zoo 的后处理按 [box, score] 取用
        if len(results) == 2:
            first, second = results
            if first.shape[-1] == 1 and second.shape[-1] == 12:
                results = [second, first]
        return results

    def getUnconnectedOutLayersNames(self):  # noqa: N802
        return self._output_names
