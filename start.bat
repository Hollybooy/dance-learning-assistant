@echo off
rem ---------------------------------------------------------------
rem  DanceMate one-click launcher (kept ASCII-only on purpose:
rem  a UTF-8 .bat is mis-parsed by cmd.exe on Chinese Windows).
rem  Usage: double-click. Second time it just starts the server.
rem
rem  Runtime order:
rem    1. backend\.py312\python.exe  (embedded 3.12, mediapipe 0.10.35)
rem    2. backend\.venv              (created on demand)
rem  The embedded runtime wins because pip only ships mediapipe 0.10.30 for
rem  Python 3.13, which dies on load with "function 'free' not found".
rem ---------------------------------------------------------------
setlocal enabledelayedexpansion
cd /d "%~dp0"

set "VENV=backend\.venv"
set "PY=%VENV%\Scripts\python.exe"
set "PORTABLE=backend\.py312\python.exe"
set "MIRROR=-i https://pypi.tuna.tsinghua.edu.cn/simple --timeout 60"

echo ============================================================
echo   DanceMate - dance learning assistant
echo   URL: http://127.0.0.1:8000
echo   Close this window to stop the server.
echo ============================================================
echo.

rem ---------- 0. preferred runtime: embedded Python 3.12 ----------
set "RUNTIME="
if exist "%PORTABLE%" (
  "%PORTABLE%" -c "import fastapi, uvicorn, mediapipe, cv2" >nul 2>nul
  if not errorlevel 1 (
    set "RUNTIME=portable"
    set "PY=%PORTABLE%"
  )
)

if "%RUNTIME%"=="portable" (
  echo [1/5] Portable runtime ready ^(backend\.py312, mediapipe 0.10.35^).
  echo [2/5] Requirements bundled with the portable runtime.
  echo [3/5] Voice stack: optional, install into backend\.py312 if needed.
  goto :models
)

rem ---------- 1. virtualenv: missing or wrong Python version -> rebuild ----------
set "PYOK="
if exist "%PY%" (
  "%PY%" -c "import sys;print(sys.version_info[1])" > "%TEMP%\dm_pyminor.txt" 2>nul
  set /p PYMIN=<"%TEMP%\dm_pyminor.txt"
  if defined PYMIN if !PYMIN! GEQ 10 if !PYMIN! LEQ 13 set "PYOK=1"
)

if not defined PYOK (
  set "BASEPY="
  for %%v in (3.12 3.11 3.13 3.10) do (
    if not defined BASEPY (
      py -%%v -c "import sys" >nul 2>nul && set "BASEPY=py -%%v"
    )
  )
  if not defined BASEPY (
    where python >nul 2>nul
    if not errorlevel 1 (
      for /f %%v in ('python -c "import sys;print(sys.version_info[1])"') do (
        if %%v GEQ 10 if %%v LEQ 13 set "BASEPY=python"
      )
    )
  )
  if not defined BASEPY (
    echo [ERROR] Python 3.10 - 3.13 is required. Python 3.14 has no mediapipe wheels yet.
    echo         Install Python 3.12 and tick "Add python.exe to PATH":
    echo         https://www.python.org/downloads/release/python-3129/
    echo.
    pause
    exit /b 1
  )
  if exist "%VENV%" (
    echo [1/5] Existing virtualenv has the wrong Python version, rebuilding...
    rmdir /s /q "%VENV%"
  ) else (
    echo [1/5] First run: creating virtualenv, about 1 minute...
  )
  !BASEPY! -m venv "%VENV%"
  if errorlevel 1 (
    echo [ERROR] Could not create the virtualenv. Please check your Python install.
    pause
    exit /b 1
  )
) else (
  echo [1/5] Virtualenv ready.
)

rem ---------- 2. base requirements (only when fastapi is missing) ----------
"%PY%" -c "import fastapi, uvicorn" >nul 2>nul
if errorlevel 1 (
  echo [2/5] Installing requirements, first run needs 3-10 minutes...
  "%PY%" -m pip install --upgrade pip -q %MIRROR% >nul 2>nul
  "%PY%" -m pip install -r backend\requirements.txt %MIRROR%
  "%PY%" -c "import fastapi" >nul 2>nul
  if errorlevel 1 (
    echo [WARN] Mirror failed, retrying with the official index...
    "%PY%" -m pip install -r backend\requirements.txt --timeout 60
    "%PY%" -c "import fastapi" >nul 2>nul
    if errorlevel 1 (
      echo [ERROR] Dependency install failed - usually a network problem.
      pause
      exit /b 1
    )
  )
) else (
  echo [2/5] Requirements ready.
)

rem ---------- 3. optional voice stack (never fatal) ----------
"%PY%" -c "import faster_whisper, sounddevice, kokoro_onnx" >nul 2>nul
if errorlevel 1 (
  echo [3/5] Installing optional voice stack, 2-5 minutes...
  "%PY%" -m pip install -r backend\requirements-voice.txt %MIRROR% >nul 2>nul
  "%PY%" -m pip install --no-deps kokoro-onnx %MIRROR% >nul 2>nul
  "%PY%" -c "import faster_whisper, sounddevice, kokoro_onnx" >nul 2>nul
  if errorlevel 1 (
    echo       Voice commands unavailable. Practice / record / replay still work.
  ) else (
    echo       Voice stack ready.
  )
) else (
  echo [3/5] Voice stack ready.
)

rem voice packages can drag in the official onnxruntime and silently kill DirectML,
rem which would drop pose inference back to CPU. Restore the DirectML build if needed.
"%PY%" -c "import sys, onnxruntime as o; sys.exit(0 if 'DmlExecutionProvider' in o.get_available_providers() else 1)" >nul 2>nul
if errorlevel 1 (
  echo       Restoring DirectML onnxruntime ^(GPU pose inference^)...
  "%PY%" -m pip install --force-reinstall --no-deps onnxruntime-directml %MIRROR% >nul 2>nul
  "%PY%" -c "import sys, onnxruntime as o; sys.exit(0 if 'DmlExecutionProvider' in o.get_available_providers() else 1)" >nul 2>nul
  if errorlevel 1 echo       [WARN] DirectML still unavailable, pose inference will use CPU.
)

:models
rem ---------- 4. pose models (shipped with the repo) ----------
if exist "backend\models\pose_landmarker_lite.task" (
  echo [4/5] Pose model ready ^(MediaPipe, bundled^).
) else if exist "backend\models\pose_estimation_mediapipe_2023mar.onnx" (
  echo [4/5] Pose model ready ^(ONNX, bundled^).
) else (
  echo [4/5] No bundled pose model found, will download 5-17MB on first use.
)

rem ---------- 5. built-in course skeletons (bundled) ----------
if exist "builtin\poses.zip" (
  echo [5/5] Built-in course skeletons bundled ^(auto-extracted on first start^).
) else (
  echo [5/5] No built-in skeleton bundle, courses play as plain videos.
)

echo.
echo Starting... the browser opens in 3 seconds, press Ctrl+C to stop.
echo.
echo Note: voice models (Whisper 145MB + Kokoro 350MB) are not bundled.
echo       Need voice? run backend\download_whisper_model.py and
echo       backend\download_kokoro_model.py once, then restart.
echo.
start "" cmd /c "timeout /t 3 >nul && start http://127.0.0.1:8000"
cd /d "%~dp0backend"
"%~dp0%PY%" run.py
echo.
echo Server stopped. If you saw a red traceback above, screenshot the window.
pause
