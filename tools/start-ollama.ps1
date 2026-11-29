# 常驻启动 Ollama（无窗口，可放启动文件夹）
#
# 用法：
#   powershell -ExecutionPolicy Bypass -File tools\start-ollama.ps1
#   powershell -ExecutionPolicy Bypass -File tools\start-ollama.ps1 -EnsureModel
#
# 行为：
#   - 没装 Ollama：静默退出（退出码 0），不弹窗、不报错，适合放进启动文件夹
#   - 已经在跑（11434 有监听）：直接退出
#   - 否则后台拉起 `ollama serve`，日志写到 %TEMP%\dancemate-ollama.log
#   - 默认设置 OLLAMA_KEEP_ALIVE=15m / OLLAMA_HOST=127.0.0.1:11434，
#     这样模型加载后 15 分钟内不会因为闲置被卸载，每条语音指令少等 1~2 秒

[CmdletBinding()]
param(
    [switch]$EnsureModel,
    [string]$Model = 'qwen2.5:0.5b-instruct'
)

$ErrorActionPreference = 'Continue'
$Host.UI.RawUI.WindowTitle = 'DanceMate · Ollama'

$log = Join-Path $env:TEMP 'dancemate-ollama.log'
function Write-Log($text) {
    $line = '[{0}] {1}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $text
    Add-Content -Path $log -Value $line -Encoding UTF8
}

# 端口已占用 = 已经在跑
$listening = Get-NetTCPConnection -LocalPort 11434 -State Listen -ErrorAction SilentlyContinue
if ($listening) { Write-Log 'port 11434 already listening, nothing to do'; exit 0 }

# 找 ollama.exe
$candidates = @(
    (Join-Path $env:LOCALAPPDATA 'Programs\Ollama\ollama.exe'),
    (Join-Path $env:ProgramFiles 'Ollama\ollama.exe'),
    (Join-Path ${env:ProgramFiles(x86)} 'Ollama\ollama.exe')
)
$exe = $candidates | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
if (-not $exe) {
    $cmd = Get-Command ollama -ErrorAction SilentlyContinue
    if ($cmd) { $exe = $cmd.Source }
}
if (-not $exe) {
    Write-Log 'ollama.exe not found, skip (run tools\install-ollama.ps1 first)'
    exit 0
}

# 默认参数（不覆盖用户自己设的）
if (-not $env:OLLAMA_KEEP_ALIVE) { $env:OLLAMA_KEEP_ALIVE = '15m' }
if (-not $env:OLLAMA_HOST) { $env:OLLAMA_HOST = '127.0.0.1:11434' }

Write-Log "start ollama serve ($exe), keep_alive=$($env:OLLAMA_KEEP_ALIVE)"
Start-Process -FilePath $exe -ArgumentList 'serve' -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $env:TEMP 'dancemate-ollama.out') `
    -RedirectStandardError (Join-Path $env:TEMP 'dancemate-ollama.err')

# 等它起来
for ($i = 0; $i -lt 40; $i++) {
    Start-Sleep -Milliseconds 500
    if (Get-NetTCPConnection -LocalPort 11434 -State Listen -ErrorAction SilentlyContinue) { break }
}
if (-not (Get-NetTCPConnection -LocalPort 11434 -State Listen -ErrorAction SilentlyContinue)) {
    Write-Log 'ollama serve did not open 11434, see %TEMP%\dancemate-ollama.err'
    exit 1
}
Write-Log 'ollama serve is up'

# 预热：让模型按 15m 的 keep_alive 常驻内存
$models = @()
try { $models = (& $exe list 2>$null) -split "`r?`n" } catch { }
$hasModel = $models | Where-Object { $_ -match [regex]::Escape(($Model -split ':')[0]) }
if (-not $hasModel) {
    if ($EnsureModel) {
        Write-Log "pull $Model"
        & $exe pull $Model
    } else {
        Write-Log "model $Model not found; run: ollama pull $Model"
    }
}

if ($models -and ($hasModel -or $EnsureModel)) {
    try {
        $body = @{ model = $Model; prompt = 'ok'; stream = $false; options = @{ num_predict = 1 }; keep_alive = $env:OLLAMA_KEEP_ALIVE } | ConvertTo-Json -Depth 4
        $sw = [System.Diagnostics.Stopwatch]::StartNew()
        Invoke-RestMethod -Uri 'http://127.0.0.1:11434/api/generate' -Method Post -Body $body -ContentType 'application/json' -TimeoutSec 120 | Out-Null
        $sw.Stop()
        Write-Log ("warmup $Model done in {0} ms" -f [int]$sw.Elapsed.TotalMilliseconds)
    } catch {
        Write-Log "warmup failed: $($_.Exception.Message)"
    }
}

exit 0
