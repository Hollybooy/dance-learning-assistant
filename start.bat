@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion
cd /d "%~dp0"

set "VENV=backend\.venv"
set "PY=%VENV%\Scripts\python.exe"

echo ============================================================
echo   DanceMate · 舞蹈学习助手
echo   地址：http://127.0.0.1:8000
echo   关闭此窗口即停止服务（电脑重启后需重新双击本文件）
echo ============================================================
echo.

rem ---------- 1. 找一个能用的 Python ----------
if not exist "%PY%" (
  where python >nul 2>nul
  if errorlevel 1 (
    echo [错误] 没有找到 Python。
    echo        请先安装 Python 3.11（勾选 "Add python.exe to PATH"）：
    echo        https://www.python.org/downloads/release/python-3119/
    echo.
    pause
    exit /b 1
  )
  for /f "tokens=2" %%v in ('python -c "import sys;print(sys.version.split()[0])"') do set "PYVER=%%v"
  echo [1/3] 首次运行，正在创建虚拟环境（Python !PYVER!，约 1 分钟）...
  python -m venv "%VENV%"
  if errorlevel 1 (
    echo [错误] 创建虚拟环境失败，请确认 Python 安装完整。
    pause
    exit /b 1
  )
) else (
  echo [1/3] 虚拟环境已就绪。
)

rem ---------- 2. 装依赖（只在缺 fastapi 时安装） ----------
"%PY%" -c "import fastapi" >nul 2>nul
if errorlevel 1 (
  echo [2/3] 正在安装依赖（首次约 3~10 分钟，取决于网速）...
  "%PY%" -m pip install --upgrade pip -q
  "%PY%" -m pip install -r backend\requirements.txt -q
  if errorlevel 1 (
    echo [提示] 直连官方源失败，改用清华镜像重试...
    "%PY%" -m pip install -r backend\requirements.txt -q -i https://pypi.tuna.tsinghua.edu.cn/simple
  )
  "%PY%" -c "import fastapi" >nul 2>nul
  if errorlevel 1 (
    echo [错误] 依赖安装失败。请检查网络后重新双击本文件。
    pause
    exit /b 1
  )
) else (
  echo [2/3] 依赖已就绪。
)

rem ---------- 3. 自检：姿态模型在不在 ----------
if not exist "backend\models\pose_landmarker_lite.task" (
  if not exist "backend\models\pose_estimation_mediapipe_2023mar.onnx" (
    echo [3/3] 提示：仓库里没有姿态模型，首次启动会尝试联网下载 5~17MB。
    echo        网络不通时请手动下载放到 backend\models\ 目录，详见 README。
  ) else (
    echo [3/3] 姿态模型已就绪。
  )
) else (
  echo [3/3] 姿态模型已就绪。
)

echo.
echo 启动中...（浏览器会在 3 秒后自动打开，按 Ctrl+C 停止）
echo.
start "" cmd /c "timeout /t 3 >nul && start http://127.0.0.1:8000"
cd /d "%~dp0backend"
"%PY%" run.py
echo.
echo 服务已停止。如果上面有红色报错，把窗口内容截图发出来即可定位。
pause
