# 安装 Ollama（Windows，免管理员）
#
# 用法：
#   powershell -ExecutionPolicy Bypass -File tools\install-ollama.ps1
#   powershell -ExecutionPolicy Bypass -File tools\install-ollama.ps1 -Zip D:\下载\ollama-windows-amd64.zip
#
# 说明：
#   - 默认从 GitHub 官方 release 下载 ollama-windows-amd64.zip（约 1.7 GB），支持断点续传；
#     直连失败会依次尝试社区镜像。
#   - 已经手动下好 zip 的，用 -Zip 指定本地文件，跳过下载。
#   - 解压到 %LOCALAPPDATA%\Programs\Ollama，不需要管理员权限，可以从「设置 → 应用」卸载。

[CmdletBinding()]
param(
    [string]$Zip,
    [string]$InstallDir = (Join-Path $env:LOCALAPPDATA 'Programs\Ollama'),
    [switch]$Force
)

$ErrorActionPreference = 'Stop'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$assetPath = 'https://github.com/ollama/ollama/releases/latest/download/ollama-windows-amd64.zip'
$mirrors = @(
    $assetPath,
    "https://gh-proxy.com/$assetPath",
    "https://ghfast.top/$assetPath"
)

function Write-Step($text) { Write-Host "==> $text" -ForegroundColor Cyan }
function Write-Warn2($text) { Write-Host "    $text" -ForegroundColor Yellow }

function Get-RemoteWithResume {
    param([string[]]$Urls, [string]$Dest)
    if (-not (Test-Path $Dest)) { New-Item -ItemType File -Path $Dest -Force | Out-Null }

    foreach ($url in $Urls) {
        Write-Step "下载 $url"
        for ($attempt = 1; $attempt -le 4; $attempt++) {
            $have = (Get-Item $Dest).Length
            try {
                $req = [System.Net.HttpWebRequest]::Create($url)
                $req.Proxy = [System.Net.WebRequest]::GetSystemWebProxy()
                $req.Timeout = 30000
                $req.ReadWriteTimeout = 60000
                $req.UserAgent = 'Mozilla/5.0'
                if ($have -gt 0) { $req.AddRange([long]$have) }

                $res = $req.GetResponse()
                $total = $res.ContentLength
                if ($have -gt 0 -and $res.StatusCode -ne [System.Net.HttpStatusCode]::PartialContent) {
                    $have = 0
                    $fs = [System.IO.File]::Create($Dest)
                } elseif ($have -eq 0) {
                    $fs = [System.IO.File]::Create($Dest)
                } else {
                    $fs = [System.IO.File]::Open($Dest, [System.IO.FileMode]::Append, [System.IO.FileAccess]::Write)
                }

                $src = $res.GetResponseStream()
                $buf = New-Object byte[] 262144
                $lastReport = [System.Diagnostics.Stopwatch]::StartNew()
                $lastBytes = (Get-Item $Dest).Length
                while ($true) {
                    $n = $src.Read($buf, 0, $buf.Length)
                    if ($n -le 0) { break }
                    $fs.Write($buf, 0, $n)
                    if ($lastReport.Elapsed.TotalSeconds -ge 5) {
                        $now = (Get-Item $Dest).Length
                        $speed = [math]::Round(($now - $lastBytes) / $lastReport.Elapsed.TotalSeconds / 1KB, 0)
                        Write-Host ("    {0} MB / {1} MB  ({2} KB/s)" -f [math]::Round($now / 1MB, 1), [math]::Round($total / 1MB, 1), $speed)
                        $lastReport.Restart()
                        $lastBytes = $now
                    }
                }
                $fs.Close(); $src.Close(); $res.Close()

                $size = (Get-Item $Dest).Length
                if ($total -gt 0 -and $size -ge $total) {
                    Write-Step ("下载完成：{0} MB" -f [math]::Round($size / 1MB, 1))
                    return $true
                }
                Write-Warn2 ("第 {0} 次尝试中断在 {1} MB，继续续传" -f $attempt, [math]::Round($size / 1MB, 1))
            } catch {
                Write-Warn2 ("第 {0} 次尝试失败：{1}" -f $attempt, $_.Exception.Message)
                Start-Sleep -Seconds 2
            }
        }
        Write-Warn2 '这个源不通，换下一个'
        Remove-Item $Dest -Force -ErrorAction SilentlyContinue
        New-Item -ItemType File -Path $Dest -Force | Out-Null
    }
    return $false
}

# 1. 找到或下载 zip
if (-not $Zip) {
    $Zip = Join-Path $env:TEMP 'ollama-windows-amd64.zip'
    if ((Test-Path $Zip) -and -not $Force) {
        Write-Step "发现已下载的 $Zip（想重新下载加 -Force）"
    } elseif (-not (Get-RemoteWithResume -Urls $mirrors -Dest $Zip)) {
        throw "下载失败。请手动下载 $assetPath 后用 -Zip 指定路径。"
    }
} elseif (-not (Test-Path $Zip)) {
    throw "找不到 $Zip"
}

$zipMb = [math]::Round((Get-Item $Zip).Length / 1MB, 1)
Write-Step "使用 $Zip（$zipMb MB）"

# 2. 解压
if (Test-Path $InstallDir) {
    if ($Force) {
        Write-Step "清空旧目录 $InstallDir"
        Remove-Item $InstallDir -Recurse -Force
    } else {
        Write-Warn2 "$InstallDir 已存在，直接覆盖（加 -Force 可先清空）"
    }
}
New-Item -ItemType Directory -Path $InstallDir -Force | Out-Null
Write-Step "解压到 $InstallDir"
Expand-Archive -Path $Zip -DestinationPath $InstallDir -Force

$exe = Join-Path $InstallDir 'ollama.exe'
if (-not (Test-Path $exe)) { throw "解压后没有找到 ollama.exe，包里结构可能变了" }

# 3. 冒烟
Write-Step "检查版本"
& $exe --version

# 4. 加到用户 PATH
$userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
if ($userPath -notlike "*$InstallDir*") {
    [Environment]::SetEnvironmentVariable('Path', "$userPath;$InstallDir", 'User')
    Write-Step "已把 $InstallDir 加入用户 PATH（新开的终端生效）"
}

# 5. 常驻 + 开机自启
$startScript = Join-Path $PSScriptRoot 'start-ollama.ps1'
if (Test-Path $startScript) {
    Write-Step "注册开机自启（启动文件夹里的 vbs，无窗口）"
    $startup = [Environment]::GetFolderPath('Startup')
    $vbs = Join-Path $startup 'DanceMate-Ollama.vbs'
    $cmd = "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$startScript`""
    $content = "Set sh = CreateObject(""WScript.Shell"")`r`nsh.Run ""$cmd"", 0, False`r`n"
    [System.IO.File]::WriteAllText($vbs, $content, (New-Object System.Text.UTF8Encoding($false)))
    Write-Step "自启脚本：$vbs"
    Write-Step "现在就把服务拉起来"
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File $startScript
} else {
    Write-Warn2 "没找到 $startScript，跳过低延时启动器（可以直接 ollama serve）"
}

# 6. 模型
Write-Step "拉取意图解析用小模型 qwen2.5:0.5b-instruct（约 400 MB）"
try { & $exe pull qwen2.5:0.5b-instruct } catch { Write-Warn2 "拉模型失败，联网后手动执行：ollama pull qwen2.5:0.5b-instruct" }

Write-Host ''
Write-Host '完成。检查：' -ForegroundColor Green
Write-Host '  ollama list                       # 应能看到 qwen2.5:0.5b-instruct'
Write-Host '  curl http://127.0.0.1:11434/api/tags'
Write-Host '  打开应用说「小教练，开始录制」验证语音链路'
