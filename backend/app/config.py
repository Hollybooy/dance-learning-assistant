"""全局配置：路径、切片参数、实时链路参数。"""

import os
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
PROJECT_DIR = BACKEND_DIR.parent

DATA_DIR = Path(os.getenv("DANCEMATE_DATA_DIR") or (BACKEND_DIR / "data")).resolve()
VIDEO_DIR = DATA_DIR / "videos"
SESSION_DIR = DATA_DIR / "sessions"
FRONTEND_DIR = PROJECT_DIR

# 教学视频切片间隔（秒），与前端 js/catalog.js 的 SLICE_SECONDS 保持一致
SEGMENT_SECONDS = float(os.getenv("DANCEMATE_SEGMENT_SECONDS", "7"))

# 教学视频骨架采样帧率：15fps 足够逐帧对比，且离线分析速度可接受
TEACH_SAMPLE_FPS = float(os.getenv("DANCEMATE_TEACH_FPS", "15"))

# 录制回放采样帧率：跟着摄像头 30fps 存，回放才顺；磁盘约 1.2MB/s，可接受
RECORD_FPS = float(os.getenv("DANCEMATE_RECORD_FPS", "30"))

# MediaPipe 模型复杂度：0 = Lite，实时链路优先低延时
POSE_MODEL_COMPLEXITY = int(os.getenv("DANCEMATE_POSE_COMPLEXITY", "0"))

# Tasks API 模型变体：lite / full
POSE_MODEL_VARIANT = os.getenv("DANCEMATE_POSE_MODEL", "lite")

# 推理后端：auto（默认，有 ONNX Runtime 与模型时走 ONNX，否则回退 MediaPipe）/ onnx / mediapipe
# 默认必须是 auto：仓库里不带模型文件（backend/models/ 在 .gitignore 里），别人 clone 下来
# 直接 run.py 时没有 ONNX 模型，写死 onnx 会让每一帧都在下载/报错，画面上连骨架都不出现。
# 资源分工（刻意为之）：姿态推理独占 GPU，whisper / Kokoro / Ollama 全在 CPU。
# 两条链路不抢资源——语音识别或播报占满 CPU 时，实时骨架仍在 GPU 上跑。
# 取舍：ONNX 逐帧独立推理、没有 MediaPipe 的跨帧跟踪，暗光/头部出画时丢帧更多
# （322 帧实测：38% vs 12%，放宽阈值后约 30%），已由稳定器补帧 + 前端渐隐缓解；
# 暗光场景想更稳可临时设 DANCEMATE_POSE_BACKEND=mediapipe。
POSE_BACKEND = os.getenv("DANCEMATE_POSE_BACKEND", "auto").strip().lower()

# ONNX Runtime 执行提供程序：dml（默认，Windows GPU）/ cuda / cpu
# 运行时没有对应 EP 会自动回退 CPU（见 onnx_pose/ort_net.py），跨平台安全。
# 注意：DML 同时跑骨架 + YOLO 两个会话会偶发 0x80004005，阴影默认已走 blazepose，
# 不要再把 DANCEMATE_MASK_BACKEND 设成 yolo。
ORT_PROVIDER = os.getenv("DANCEMATE_ORT_PROVIDER", "dml").strip().lower()

# DirectML 绑哪块显卡：auto（默认，独显优先）/ nvidia|amd|intel / DXGI 适配器号（如 1）
# 默认 device_id 在多数双显卡笔记本上正好是独显，但驱动装错、外接显卡坞或远程桌面时
# 可能落到核显——核显跑 DirectML 比独显慢一个数量级（本机实测单帧 26ms vs 3.2ms）。
# 启动日志会打印实际选中的显卡，/api/perf 也能查，确认"后端真的在 GPU 上跑"。
DML_DEVICE = (os.getenv("DANCEMATE_DML_DEVICE", "auto") or "auto").strip().lower()

# 姿态推理线程优先级（仅 Windows，默认开）：提到 ABOVE_NORMAL。
# 实时链路里 JPEG 解码、掩码编码、音频采集都在抢 CPU，推理线程被挤一下就是几十毫秒长尾。
POSE_THREAD_PRIORITY = os.getenv("DANCEMATE_POSE_PRIORITY", "1").strip() != "0"

# ONNX 后端每隔多少帧重跑一次人体检测（中间帧沿用上一帧的 ROI，降低耗时）
# 6 帧太保守：跳舞时人动得快，ROI 过期会导致跟丢/骨架停顿，3 帧折中
ORT_DETECT_INTERVAL = max(1, int(os.getenv("DANCEMATE_ORT_DETECT_INTERVAL", "3")))

# 人物阴影来源：blazepose（与骨架同一次推理，默认）或 yolo（YOLO26n-seg）
# 实测同一台机器（录制帧回放）：YOLO 阴影每帧平均 26ms / p95 63ms，
# blazepose 阴影直接复用姿态模型的分割输出，平均 19ms / p95 34ms。
# 阴影只是装饰，默认走 blazepose，不额外抢 CPU、也不会让实时骨架出现长尾卡顿。
MASK_BACKEND = os.getenv("DANCEMATE_MASK_BACKEND", "blazepose").strip().lower()

# YOLO 分割模型输入尺寸与更新间隔（按帧计，中间帧复用上一张掩码）
# 仅当显式切回 MASK_BACKEND=yolo 时生效：640 输入单次约 90ms，每 4 帧跑一次
YOLO_IMGSZ = int(os.getenv("DANCEMATE_YOLO_IMGSZ", "640"))
YOLO_MASK_INTERVAL = max(1, int(os.getenv("DANCEMATE_YOLO_MASK_INTERVAL", "4")))

# 本地语音助手：麦克风常驻 + 唤醒词 + faster-whisper + Ollama 意图解析
VOICE_ENABLED = os.getenv("DANCEMATE_VOICE", "1").strip() != "0"
VOICE_WAKE_WORD = os.getenv("DANCEMATE_WAKE_WORD", "小教练").strip() or "小教练"
# 说完多久判定「讲完了」：0.6 秒的静音尾巴让每条指令都白等 0.6 秒，
# 0.3 秒（VAD 按 100ms 一帧计，正好 3 帧）在安静室内仍然稳，
# 低于 0.2 会把「开始…录制」中间的正常停顿切断
VOICE_SILENCE_SECONDS = float(os.getenv("DANCEMATE_VOICE_SILENCE", "0.3"))
VOICE_SAMPLE_RATE = 16000
WHISPER_MODEL = os.getenv("DANCEMATE_WHISPER_MODEL", "whisper-base").strip()
WHISPER_COMPUTE = os.getenv("DANCEMATE_WHISPER_COMPUTE", "int8").strip()
OLLAMA_URL = os.getenv("DANCEMATE_OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
# 意图解析只做「固定 JSON 输出」，0.5b 足够；要更强的模糊理解可换回 1.5b-instruct
OLLAMA_MODEL = os.getenv("DANCEMATE_OLLAMA_MODEL", "qwen2.5:0.5b-instruct").strip()
# 强制跑 CPU（num_gpu=0）：ONNX+DirectML 姿态推理要用 GPU，LLM 抢同一块显卡会让
# 在途帧推理变慢、被服务端 skip，实时骨架表现为长尾卡顿。
OLLAMA_NUM_GPU = int(os.getenv("DANCEMATE_OLLAMA_NUM_GPU", "0"))
# 常驻时长：0.5b 模型每次冷加载要 1~2 秒，用户听到的就是「说完半天没反应」。
# 固定指令走规则解析不碰它，但模糊说法（例如「帮我把这段倒回去」）会落到这里，
# 所以默认留 15 分钟；内存吃紧可以调成 2m。
OLLAMA_KEEP_ALIVE = os.getenv("DANCEMATE_OLLAMA_KEEP_ALIVE", "15m").strip() or "15m"

# CPU 侧语音链路的线程预算：姿态走 GPU，但解码/掩码/回包仍要 CPU。
# 说话那一刻 whisper、Kokoro、Ollama 若同时吃满 4 核，实时骨架必然掉帧、长尾变差，
# 所以三者都显式限流（默认各占一半核数 / 2 线程），给实时链路留出余量。
VOICE_CPU_THREADS = int(os.getenv("DANCEMATE_VOICE_THREADS", "0") or 0) or max(
    1, (os.cpu_count() or 4) // 2
)
TTS_CPU_THREADS = max(1, int(os.getenv("DANCEMATE_TTS_THREADS", "2")))
OLLAMA_NUM_THREAD = int(os.getenv("DANCEMATE_OLLAMA_NUM_THREAD", "0") or 0) or max(
    1, (os.cpu_count() or 4) // 2
)

# 中文语音合成（播报）：kokoro（本地 Kokoro-82M，固定普通话音色，不依赖系统语音包）/ off
# 音色：zf_xiaoxiao（女声，标准普通话）；另有 zf_xiaobei/zf_xiaoni/zf_xiaoyi、zm_yunxi 等
TTS_BACKEND = os.getenv("DANCEMATE_TTS_BACKEND", "kokoro").strip().lower()
TTS_VOICE = os.getenv("DANCEMATE_TTS_VOICE", "zf_xiaoxiao").strip() or "zf_xiaoxiao"

# 关键点可见度阈值
POSE_MIN_VISIBILITY = float(os.getenv("DANCEMATE_POSE_MIN_VIS", "0.3"))

# 实时骨架平滑强度，直接决定"跟手不跟手"（服务端平滑是延迟大头之一）：
#   light（默认）：抗抖但只留约 7ms 滞后；漂移帧不冻结，手部只轻压
#   on           ：旧行为，最平滑（alpha 0.68 / 手部 0.5 / 漂移帧冻结 1 帧），约 20~60ms
#   off          ：完全不平滑，最跟手；骨架带逐帧噪声，适合排查延迟
POSE_SMOOTH = (os.getenv("DANCEMATE_POSE_SMOOTH", "light") or "light").strip().lower()

MAX_UPLOAD_BYTES = int(os.getenv("DANCEMATE_MAX_UPLOAD_MB", "800")) * 1024 * 1024

VIDEO_SUFFIXES = {".mp4", ".webm", ".mov", ".m4v", ".mkv"}

MEDIA_TYPES = {
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
    ".mkv": "video/x-matroska",
}


def ensure_dirs() -> None:
    for path in (DATA_DIR, VIDEO_DIR, SESSION_DIR):
        path.mkdir(parents=True, exist_ok=True)
