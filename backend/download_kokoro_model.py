"""预先下载 Kokoro 语音合成模型（325MB 模型 + 28MB 音色包）。

不跑这个脚本也行：页面里第一次点「语音播报」时会自动下载，只是要等一会儿。
提前下来可以让 start.bat 之后的第一次播报立刻出声。

    cd backend
    .\.venv\Scripts\python.exe download_kokoro_model.py

下载失败会自动换镜像 / 走本机代理（同 net_download.py 的策略）。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.services.model_store import ensure_kokoro_models, kokoro_models_ready  # noqa: E402


def main() -> int:
    if kokoro_models_ready():
        print("Kokoro 模型已就绪，无需下载。")
        return 0
    print("开始下载 Kokoro 模型（约 353MB，国内走 hf-mirror / GitHub 镜像，可能要几分钟）...")
    try:
        model, voices = ensure_kokoro_models()
    except Exception as exc:  # noqa: BLE001
        print(f"下载失败：{exc}")
        print("可以手动下载后放进 backend/models/kokoro/：")
        print("  https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.onnx")
        print("  https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin")
        return 1
    print(f"完成：{model}")
    print(f"完成：{voices}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
