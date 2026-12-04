# DanceMate · 舞蹈学习助手

根据舞蹈学习者提供的教学视频辅助学习：教学视频按固定时间间隔切片，摄像头实时捕捉练习者，
两侧骨架轮廓叠加对比；练习过程可录制，回放时将教学轮廓映射到练习者身上做纠错对比。

```
┌──────────────┐  JPEG 长边 480 q0.55   ┌─────────────────┐
│  浏览器摄像头 │ ──────────────────────▶ │  FastAPI 后端    │
│  Canvas 叠加  │ ◀────────────────────── │  MediaPipe Pose │
└──────────────┘  33 关键点 + 人物掩码     └─────────────────┘
        │                                        │
        │ 录制：帧 + 骨架 + 掩码                  │ 教学视频离线骨架 + 掩码
        ▼                                        ▼
   backend/data/sessions/<id>/             backend/data/videos/<id>/
   {frames/*.jpg, poses.json, masks.bin}   {pose.json, masks.bin}
```

## 快速开始

**Windows 用户：双击 `start.bat` 就行了。** 它会自动建虚拟环境、装依赖、启动服务并打开浏览器，
第二次双击就直接启动（依赖已装好）。没有 Python 会提示去装 3.11/3.12。
（启动窗口里是英文提示——`.bat` 里写中文在 cmd 下容易乱码，功能说明都在本 README。）

macOS / Linux：`chmod +x start.sh && ./start.sh`。

仓库自带的东西（clone 下来就有，不用联网）：

| 随包内容 | 说明 |
|---|---|
| `backend/models/*.task / *.onnx` | 22MB 姿态模型，**不联网也能出骨架** |
| `builtin/poses.zip`（13MB） | 内置课程的教学骨架 + 掩码 + 分段缩略图，首次启动自动解包 |
| `assets/media/`（76MB） | 内置课程视频、封面、首屏配图 |

只有**语音指令 / 小教练播报**还需要额外下载（Whisper 145MB、Kokoro 350MB，GitHub 单文件上限放不下）：
没下载时页面照常可用，语音按钮点了会提示，按 README 里的脚本下载即可。

手动启动（macOS / Linux / 想自己控制环境时）：

```powershell
cd dance-learning-assistant\backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python run.py
```

浏览器打开 <http://127.0.0.1:8000>（前后端同源，摄像头要求 localhost 或 HTTPS）。

> **Windows 一键启动**：双击项目根目录的 `start.bat`，会自动启动后端并打开浏览器。
> 电脑重启后服务不会自动启动，重新双击即可；如需开机自启，把 `start.bat` 的快捷方式
> 放到 `shell:startup` 目录（Win+R 输入 `shell:startup`）。

> Python 版本：建议 3.10～3.13（实测 3.12 正常）。骨架默认走 MediaPipe，模型缺失时才会
> 联网下载；仓库已带 MediaPipe 的 `pose_landmarker_lite.task`，正常情况下不需要下载。
>
> 国内网络安装依赖可加镜像：`pip install -i https://pypi.tuna.tsinghua.edu.cn/simple -r requirements.txt`
>
> 模型下载默认走「镜像直连 → 官方直连 → 镜像/官方 + 本机代理」（见 `backend/app/services/net_download.py`）：
> `python download_onnx_models.py` 拉 ONNX 模型（GitHub 镜像）、`python download_whisper_model.py`
> 拉语音模型（hf-mirror）。代理默认探测 `127.0.0.1:7890`，需要时用 `DANCEMATE_PROXY` 指定，
> 想强制纯直连可设 `DANCEMATE_NO_PROXY=1`。依赖统一用清华源直连安装，通常比走代理更快。
>
> 实测（本机，MediaPipe + BlazePose 阴影，长边 480 输入）：含分割单帧约 18ms（p95 24ms）；同模型 ONNX+DirectML 约 15ms，但暗光下丢帧更多。WebSocket 往返约 17ms。
>
> 上传的视频会自动用内置 ffmpeg（imageio-ffmpeg）转码为 **H.264 + AAC + faststart**：
> 微信/手机拍摄的视频常见 HEVC 编码，Chrome 桌面版无法解码（表现为黑屏、进度条不动）。

## 别人 clone 下来"没有骨架"？先看这一节

仓库里**不包含模型文件**（`backend/models/` 在 `.gitignore` 里，ONNX 姿态模型 5.6MB + 12MB、
Kokoro 350MB、Whisper 100~500MB），第一次运行必须联网下载。骨架出不来，按顺序排查：

1. **看 `/api/perf` 的 `pose` 字段**（或启动日志第一屏）：
   - `backend: "onnx"`、`device` 是显卡、`providers` 含 `DmlExecutionProvider` → 正常。
   - `error` 非空 → 后端已经降级或模型没就绪，里面写着具体原因。
2. **ONNX 模型没下载成功**（国内直连 GitHub 经常失败）：
   ```powershell
   cd backend
   .\.venv\Scripts\python.exe download_onnx_models.py
   ```
   或手动下载这两个文件放进 `backend/models/`：
   `pose_estimation_mediapipe_2023mar.onnx`、`person_detection_mediapipe_2023mar.onnx`
   （来源：https://github.com/opencv/opencv_zoo/tree/main/models ）。
3. **没装 `onnxruntime`**：`DANCEMATE_POSE_BACKEND` 默认是 `auto`，会回退 MediaPipe（CPU），
   此时还要下载 `pose_landmarker_lite.task`（5.5MB，`storage.googleapis.com`，国内可能不通），
   同样可以手动放进 `backend/models/`。
4. **非 Windows 系统**：`onnxruntime-directml` 只有 Windows 包；macOS / Linux 由 requirements
   自动装 CPU 版 `onnxruntime`，能跑但没有 DirectML 加速（约 10ms/帧）。
5. **摄像头被浏览器拦了**：`getUserMedia` 只在 `http://localhost`、`http://127.0.0.1` 或 HTTPS
   下可用。从局域网用 `http://192.168.x.x:8000` 打开页面，页面上不会有任何骨架（页面底部会
   提示摄像头不可用），和后端模型无关。
6. **姿态失败时前端会弹提示**：服务端推理异常只回一次 `{"type":"error"}`，页面右下角 toast
   会显示原因和下一步该做什么，不再是"静默无骨架"。

## 前端开发预览（改完自动刷新）

只改 HTML / CSS / JS 时，不必重启后端，用仓库自带的标准库开发服务器即可：

```powershell
python backend\run.py          # 终端 1：后端（8000），提供 /api、/media、/ws
python dev.py --port 5500      # 终端 2：前端预览（5500），保存文件后浏览器自动刷新
```

打开 <http://127.0.0.1:5500>。`dev.py` 会以 no-store 方式托管静态文件、监听 `.html/.css/.js`
变更并通过 SSE 触发刷新，同时自动把 `/api`、`/media`、`/ws` 代理地址注入为
`window.__DANCEMATE_API__`（可通过 `--api http://127.0.0.1:8001` 改后端端口）。

- 局域网协作预览：`python dev.py --host 0.0.0.0`，队友访问打印出的内网地址即可看界面。
- 摄像头仅在本机 `127.0.0.1` / `localhost`（安全上下文）可用，局域网 http 访问只能看界面。
- 直接部署 / 交付时不需要 `dev.py`：后端同源托管 `index.html`，前端零构建步骤。

## 分享给他人

仓库地址（已公开）：<https://github.com/Hollybooy/dance-learning-assistant>

| 需求 | 做法 |
|------|------|
| 给源码（最常见） | 直接发仓库链接；对方 `git clone`，或在页面点 **Code → Download ZIP** |
| 邀请一起开发 | 仓库 **Settings → Collaborators → Add people**，对方接受邀请后获得写权限 |
| 冻结一个可交付版本 | **Releases → Draft a new release** 打 tag，GitHub 自动生成源码 zip / tar.gz |
| 临时在线演示 | 本机启动后 `cloudflared tunnel --url http://127.0.0.1:8000`，把临时 HTTPS 地址发给对方 |
| 长期在线 | 按下文「部署」章节用 Docker + Caddy 上服务器 |

对方拿到代码后的运行方式：

```powershell
git clone https://github.com/Hollybooy/dance-learning-assistant.git
cd dance-learning-assistant
.\start.bat                 # Windows 一键启动
# 或手动：
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python run.py
```

首次运行会自动下载约 5.5MB 的 `pose_landmarker_lite.task` 到 `backend/models/`。上传的教学视频与录制数据都存放在 `backend/data/`，已被 git 忽略，不会随仓库分发。

## 页面说明

前端是单页应用，hash 路由，无构建步骤：

| 路由 | 页面 | 功能 |
|------|------|------|
| `#/cover` | 封面 | 主视觉轮播、进入 App、切换主题 |
| `#/home` | 首页 | 推荐课程、最近练习、继续跟练 |
| `#/classes` | 课程大厅 | 舞种分类、弧形轮播、搜索视频库、手动上传教学视频 |
| `#/class/:id` | 课程详情 | 课程介绍、切片胶片条、收藏、开始跟练 |
| `#/learning` | 跟练舞台 | 左：教学片段 + 教学骨架/阴影 + **你的人物轮廓映射 + 重合度**；右：摄像头小窗实时骨架 + **教学轮廓映射对比**；可录制（倒计时 / 倍速 / 片段切换） |
| `#/history` | 练习记录 | 回放列表（可切换、删除）、学习进度 |
| `#/correct/:id` | 纠错回放 | 逐帧回放 + 练习骨架 + **映射到人物身上的教学轮廓** + 跟随度曲线 |
| `#/about` `#/profile` | 关于 / 个人中心 | 项目说明；头像、学习记录、好友、设置（本地存储，不涉后端） |

前端分层（`js/core` / `js/voice` / 业务视图各自负责什么、依赖方向、实时链路的数据流）见
[`docs/前端架构.md`](docs/前端架构.md)。改代码前先确认改动落在哪一层。

## 低延时设计（第二页）

| 措施 | 说明 |
|------|------|
| 2 帧在途 | 前端最多同时有 2 帧未回包，吞吐不再被单次往返卡死，端到端延时仍只有一帧左右 |
| 抓帧同步 | `requestVideoFrameCallback` 等到摄像头出新帧才抓图，不重复发同一帧；顺带测出摄像头自身出帧延迟 |
| 编码离线程 | JPEG 编码放在 `js/encode-worker.js`（Web Worker + `OffscreenCanvas` + `transferToImageBitmap` 零拷贝），主线程只剩一次 `drawImage`；不支持时自动退回主线程 `toBlob`，`/api/perf` 的 `client.worker` / `encoder_note` 可查走的哪条路 |
| 后台不抓帧 | 标签页切到后台时暂停采集，不再空转 CPU/GPU，切回来立刻恢复 |
| 服务端丢帧 | 新帧到达时若上一帧仍在推理，直接丢弃，链路始终处理最新画面 |
| 推理串行 | 每个 MediaPipe 实例固定单线程执行器，避免实例并发不安全与 CPU 抢占 |
| 推理后端 | 默认 `POSE_BACKEND=onnx` + `ORT_PROVIDER=dml`，姿态推理独立显卡独占 GPU；ONNX 姿态网络单帧实测 3.2ms（256×256），整帧含解码/掩码约 9–18ms |
| 显式选卡 | `DANCEMATE_DML_DEVICE` 按厂商或适配器号绑定独显（双显卡笔记本默认可能落到核显，核显慢约 8 倍）；启动日志与 `/api/perf` 可查实际设备 |
| 线程优先级 | Windows 上推理线程提到 `ABOVE_NORMAL`，减少被编码/音频线程抢占的长尾 |
| 平滑档位 | `DANCEMATE_POSE_SMOOTH=light`（默认）不整帧冻结，改用每帧最多 0.16 的位移限幅（快动作跟得上、也不瞬移）；`on` 更稳，`off` 只去噪不插值 |
| 关键点精度 | 预处理放大用 `INTER_CUBIC`（384 长边采集时中位误差 1.47px，`INTER_AREA` 是 1.72px）；热图精修实测更差，默认关闭 |
| 资源分工 | whisper 识别、Kokoro 合成、Ollama 意图解析全在 CPU，语音负载不抢 GPU，骨架帧率不受播报影响 |
| 语音限线程 | `DANCEMATE_VOICE_THREADS` / `DANCEMATE_TTS_THREADS` / `DANCEMATE_OLLAMA_NUM_THREAD` 限制后台线程数，4 核机器上不把 CPU 占满 |
| 暗光回退 | ONNX 无跨帧跟踪，暗光丢帧高于 MediaPipe（322 帧实测 38% vs 12%）；稳定器补帧 + 前端渐隐缓解，想更稳可临时设 `mediapipe` |
| 轻量模型 | `POSE_MODEL_COMPLEXITY=0`（Lite）；采集保持摄像头原始比例、长边压到 480，JPEG q=0.55 |
| 阴影复用 | 默认 `MASK_BACKEND=blazepose`：人物掩码直接取姿态模型的分割输出，不再多跑一路 YOLO |
| 端上绘制 | 服务端只回 33 个关键点 + 160×160 掩码（`DANCEMATE_MASK_SIZE` 可调），骨架与阴影由 Canvas 绘制；阴影只在掩码 140ms 内新鲜时绘制，避免旧掩码挂成一块对不上的绿影 |
| 关闭心跳 | 启动参数 `ws_ping_interval=None`，减少控制帧干扰 |

界面右上角会显示 `延时 xx ms · 推理 xx ms`（RTT 为端到端往返）；打开设置里的「性能面板」
还能看到 JPEG 编码耗时、抓帧→回显总时长和摄像头出帧延迟（`相机 xx ms`，超过 120ms
通常是曝光不足或 OBS 之类的虚拟摄像头）。想知道姿态推理到底跑在哪块卡上，直接访问
`GET /api/perf`，`device` 应显示独立显卡、`providers` 里应有 `DmlExecutionProvider`。

## 人物阴影与显示开关

轮廓来自 **MediaPipe 自带的人物分割**——与骨架**同一次推理**输出，不需要 SAM3 / YOLO 等额外模型（实测仅增加约 6.5ms）。

| 元素 | 颜色 | 说明 |
|------|------|------|
| 教学画面 | 橙色 | 老师的人物剪影 + 骨架参考 |
| 摄像头画面 | 绿色 | 你自己的人物剪影 + 骨架 |
| 对比轮廓 | 粉色 | 教学人物剪影与骨架，翻转后映射到你的身体尺度 |

跟练页操作条上的「骨架」「阴影」两个 chip 可独立开关：关掉骨架后阴影成为主视觉，关掉阴影后回到纯骨架模式。

操作条上还有一个「自动播放」/「手动播放」按钮（默认自动，设置里也有「教程自动连播」开关）：
自动时本段播完会停 0.9 秒、自动进入下一段，到最后一段提示「全部片段已完成」；手动时停在原地，
等你自己点下一段。录制期间不会自动跳段。
骨架线透明度 0.8、关节点 0.45，避免抢走阴影的视觉焦点。竖版灵动岛另有两个开关：
「教学骨架」控制教学画面上的橙色叠加，「FULL」把摄像头画面改为全屏叠加模式。

骨架由 **22 个关节圆点**（肩/肘/腕 + 拇指/食指/小指 + 髋/膝/踝 + 脚跟/脚尖）和 26 条连线组成，
面部另落 7 个小点（鼻尖、双眼、双耳、嘴角）做方位参照，画得比关节淡。头部不画面部点（鼻/眼/耳），而是取鼻子与双耳
可见点的平均作为「头心」，由脖子连上去并在头心画一个点——人形是完整的，又不会
出现"脸上一个鼻尖点"的怪异观感。头部三点都不可见时（背对镜头、低头出画）不画头部。

单帧没检测到人时，服务端会沿用上一帧骨架最多 0.5 秒（`light` 档的 `hold_seconds`，
`on` 档为 0.6 秒），并通过 `stale` / `held_ms` / `hold_ms` 告诉前端；前端在这段时间里把骨架与练习者阴影
渐隐，到点自然消失而不是硬切。暗光、快速摆臂、短暂遮挡造成的 ONNX 丢帧因此几乎看不出来。

**为什么以前经常"看不到腿和手"**：ONNX 版姿态模型对膝/踝/手指的 `visibility` 常年偏低（实测膝盖 11%、
脚踝 12%、手 8% 的帧低于 0.3），而前端原先以 0.3 为硬门槛、且连线要求两端都过门槛——于是整条腿或整只手
会被一次性剪掉，约 1/4 的帧至少缺一段。现在前端门槛降到 `MIN_VISIBILITY = 0.15`，0.15~0.3 的点以半透明
淡画，线段不再整段消失。服务端同时补了三层兜底：检测器扑空时最多沿用旧 ROI 8 帧
（`PERSON_HOLD_FRAMES`），姿态模型判低置信时按 1.35×/1.65× 放大 ROI 重试（`RESCUE_ENLARGE`，
实测能救回约 15% 的帧、把检出率从 0.85 拉到 1.0），姿态连续失败 3 帧后把缓存的 ROI 放宽 18%
再送进模型（`ROI_EXPAND_AFTER_MISSES` / `ROI_EXPAND_FACTOR`，走位、转身、大摆臂时比"沿用固定框"
更跟得上，代价只是零成本的坐标缩放）。`/api/perf` 的 `pose.hit_rate` /
`rescue_hits` / `detect_misses` / `guard_hits` 可以直接看这些兜底是否在生效。

**为什么远景素材会把天花板认成人**：镜头里人只占画面 5% 高、上方又有一整排灯带时，检测器偶尔会把灯带
当成人体候选，ROI 框到天花板上；姿态模型在这种裁剪里照样会"回归"出一个形状完整的人，于是骨架整块飘在
画面上方——但同一次推理的分割掩码往往还贴着真人，两者对不上。现在有两道修正：

- 守门（`GUARD_OUTSIDE_RATIO = 0.35`）：把 11–28 号关键点投到同一帧的掩码上，落在人外面的比例超过 35%
  就判定这次推理不可信，丢掉 ROI 缓存重新检测再试一帧；仍不可信就当丢帧交给稳定器。
- 掩码反旋的数学错误：旧代码把掩码绕「裁剪框中心」按 `-angle` 转回去，而关键点用的是绕「髋部旋转中心」
  的逆变换。舞者一倾斜、髋部又不在框中心时，掩码和骨架各转各的——这正是"人在这儿、骨架在天花板"的
  直接来源。现在两者共用 `cv.invertAffineTransform(rotation_matrix)`。

离线导入回放时还能单独把推理分辨率拉高：`tools/import_session.py --detect-long-side 1280`（默认值；
`0` 表示用原始分辨率）。画面只存 480 长边，但送进姿态网络的是 1280，远景里的膝踝腕会明显更稳。

**为什么会"抽搐"一下又回来**：跟丢往往只发生一两帧——检测器某一帧框到了别的人或背景，姿态模型照样
给出一个完整的骨架，于是画面里的骨架整块瞬移到别处，下一帧又回到人身上。两道"别急着信"的机制：

- 引擎侧人物锁定（`OnnxPoseEngine.TRACK_*`）：用肩中点–髋中点当中心、躯干长度当尺度，接近正常舞蹈的
  位移直接放行，**大面积瞬移先扣住一帧**：这一帧的骨架相对锁定位置平移超过
  `TRACK_MAX_JUMP_TORSO = 0.9` 倍躯干、或躯干长度突变到 `0.62~1.62` 倍之外，就判成跟丢；落在
  `TRACK_SOFT_JUMP_TORSO = 0.45`（软阈值）与硬阈值之间时，先看下一帧——下一帧还落在同一个新位置附近
  就认账（起跳、转身这类真动作只慢一帧，约 33ms），否则才丢。肩/髋点不可靠时退到「全部可见点的中位数
  中心 + 离散度」兜底，模型偶尔吐出的退化骨架（躯干几乎缩成一个点）也过不去。跟丢帧默认在同一帧里
  重检一次捞回来（`TRACK_RETRY_ON_REJECT`，远景/手持镜头实测命中率 0.59 → 0.91，代价是这帧多一次
  检测）；只有通过校验的帧才会更新锁定状态。连续 `TRACK_RELOCK_FRAMES = 12` 帧都对不上才重新锁定。
  `/api/perf` 的 `track_rejects` / `track_holds` 分别是被硬闸、软闸拦下的帧数。
- 稳定器侧瞬移确认（`PoseStabilizer.SUSPECT_*`）：单帧中位关节位移超过 `max(0.34, 2.2×max_step)`、
  且连续 3 帧都指向同一个新位置才承认，否则保持上一帧；连续挂起超过 9 帧就认账重新锁定（避免急转身/
  一路小跑时被永久冻住）。实测「瞬移帧」（中心位移 > 1.3 倍躯干）占比：两条远景实拍 **15.0% / 11.9%
  → 1.9% / 0.8%**；正常近景录制本来就接近 0。
- 前端兜底（`js/pose.js` 的 `isTeleport` + `app.js` 的 `guardLivePose`）：万一后端还是漏过来一帧，
  浏览器侧再拦一次——相对当前画面整块瞬移超过 0.55 个躯干就不画，等下一帧确认。实测近景录像触发率 0%，
  远景录像 1.7~2.5%（基本都是源视频的硬切镜头）。

想看某条回放到底抖不抖：`backend\.venv\Scripts\python.exe tools\drift_check.py <session_id>`
（输出瞬移帧数、瞬移率、躯干突变帧数、最大瞬移倍数）。

教学画面左下角的 `重合 xx%` 是**教学剪影与你剪影的 IoU 重合度**：你的掩码先做水平翻转、
再按髋部对齐 + 躯干缩放映射到教学帧坐标系，然后在 96×96 网格上算交并比，
所以它反映的是"两个人身体占位有多接近"，不是动作对错评分。

## 轮廓对比原理

1. 教学视频上传后，后端用 MediaPipe 按 `TEACH_SAMPLE_FPS`（默认 15）抽帧提取 33 点骨架，存入 `pose.json`；
2. 实时链路的每帧骨架时间戳与教学视频 `currentTime` 对齐，取最近的教学帧；
3. 前端 `js/pose.js` 的 `mapPose()` 做**髋部对齐 + 躯干长度等比缩放**，把教学骨架映射到练习者的身体尺度上；
4. 教学画面叠加练习者轮廓（绿虚线 + 绿色剪影），摄像头画面叠加教学轮廓（粉虚线 + 粉色剪影），直观看出动作差异；
5. 两边剪影落在同一坐标系后，按 96×96 栅格算 IoU，实时显示重合百分比；
6. 回放页用录制时保存的逐帧骨架，按录制时长与片段时长的比例映射教学时间轴，实现"教学轮廓映射在人物动作回放上"。
7. 回放是 30fps、屏幕是 60fps，直接逐帧画会「一顿一顿 + 关节每帧跳一次」；
   播放器先按时间在相邻两帧之间插值，再做一次指数平滑（`js/replay.js` 的 `_poseForDraw`），
   可见度的平滑更慢——`tools/flicker_check.mjs` 实测连线不透明度变化量下降 82~88%。

### 回放跟随度怎么算（`backend/app/services/follow_score.py`）

1. **比夹角，不比坐标**：取左右手肘、左右膝盖、躯干扭角、肩髋夹角共 8 个夹角，
   平均角差 `d` 映射成 `1 - d/60°`。夹角与身高、胖瘦、离镜头远近无关，
   换成「关键点绝对位置」算法时，同一支舞换个体型或站位就会从 90% 掉到 40%。
2. **DTW 时间对齐**：实拍不会严格同速，先跳两秒、中途歇一下都会让「同一秒对比」全线低分。
   两条夹角序列按 0.25 秒采样后用 DTW 对齐（窗口 ±25 秒），每格取对齐后的教学姿势。
   实测同一支舞两次实拍，按时间直比 36%，DTW 对齐后 50%，逐帧找最像的姿势上限 86.8%。
3. **量程**：同一视频错位 200ms ≈ 89.7%，完全不同的舞蹈 ≈ 44%，所以「跟随良好」定在 70%。
4. **只算一次，两处共用**：结果由 `GET /api/sessions/{id}/follow` 返回并缓存进该回放的
   `meta.json`（`follow` 字段，带 `version`，算法改了就自动重算）；录制结束时后台补算，
   启动时也会补齐历史回放。
   回放页的 60 格分段条和 History 的「学习进度」读的是同一份数据，不会出现两处对不上。
5. **History 的学习进度**：同一门课下所有回放里挑「跟随良好占比最高」的那条当样本，
   显示 `跟随良好格数 / 有数据格数`；没有回放的课程显示 0%。

`tools/` 里有几支离线核对脚本：`import_session.py`（把本地视频导入成练习回放）、
`align_check.py`（和每门课最佳偏移的相似度）、`dtw_check.py`（DTW 对齐效果复算）、
`flicker_check.mjs`（回放骨架的抖动/闪烁度量）。

## 语音指令（可选，需麦克风）

页面打开后前端连 `/ws/voice`，后端才开始录音（关掉页面即停，不后台常驻）。链路是：
能量 VAD 切句 → faster-whisper（CPU int8）识别中文 → 必须含唤醒词「小教练」→
固定指令走规则解析，播放某个课程这类模糊意图交给 Ollama 上的 Qwen2.5-0.5B 输出 JSON。

> **三层都压 CPU**：Whisper int8、Kokoro 合成、Ollama 意图解析都不占 GPU（请求里带
> `options.num_gpu=0`），GPU 只留给姿态推理。否则 LLM 抢显卡会让在途帧推理变慢、
> 被服务端 skip，实时骨架出现长尾卡顿。

语音依赖 + 模型都可以一条命令补齐（`start.bat` 首次运行也会自动尝试装语音依赖）：

```powershell
cd backend
.\.venv\Scripts\python.exe -m pip install -r requirements-voice.txt   # faster-whisper / sounddevice / Kokoro 的 G2P
.\.venv\Scripts\python.exe -m pip install --no-deps kokoro-onnx       # 必须 --no-deps，否则覆盖 DirectML 版 onnxruntime
.\.venv\Scripts\python.exe download_whisper_model.py                  # 默认 whisper-base，走 hf-mirror
.\.venv\Scripts\python.exe download_kokoro_model.py                   # 325MB 合成模型 + 音色包，走 hf-mirror
```

> 没装语音依赖时页面照常可用（跟练 / 录制 / 回放 / 收藏都不受影响），点语音按钮会提示缺什么。
> Kokoro 与 Whisper 模型加起来 470MB，超过 GitHub 单文件 100MB 上限，所以只能靠脚本下载，不进仓库。


Ollama 与模型不走 pip：

```powershell
ollama pull qwen2.5:0.5b-instruct     # 约 400MB，默认
# ollama pull qwen2.5:1.5b-instruct   # 约 1GB，模糊说法理解更稳，改 DANCEMATE_OLLAMA_MODEL 即可
```

> **国内下载实测**：Ollama 官方 registry 直连约 285–328 KB/s，走 7890 代理只有 14 KB/s（慢 20 倍以上），
> 1.5B 的 986MB 直连约 50 分钟。更快的是 ModelScope：同一个 Qwen2.5 q4_k_m GGUF 直连 **8.8 MB/s**，
> 1.04GB 约 2 分钟下完，写个 `FROM ./qwen2.5-1.5b-instruct-q4_k_m.gguf` 的 Modelfile，
> 再 `ollama create qwen2.5:1.5b-instruct -f Modelfile` 即可（模板/系统提示可从 registry 同 tag 的
> `application/vnd.ollama.image.template` / `...system` 层取）。0.5B 同理，体积约 400MB，直连也在可接受范围。

### 让 Ollama 常驻（每条指令少等 1~2 秒）

`ollama serve` 默认在模型空闲 5 分钟后就把它卸载，下一条指令要重新加载权重，体感就是「说完要等一下」。
仓库里有两个脚本把这件事固定下来：

```powershell
# 装 Ollama（免管理员，解压到 %LOCALAPPDATA%\Programs\Ollama，注册开机自启，并拉 qwen2.5:0.5b-instruct）
powershell -ExecutionPolicy Bypass -File tools\install-ollama.ps1
# 已经手动下好 zip 的，跳过下载：
#   ... -File tools\install-ollama.ps1 -Zip D:\下载\ollama-windows-amd64.zip

# 只拉服务（开机自启跑的就是它；没装 Ollama 时静默退出，不弹窗）
powershell -ExecutionPolicy Bypass -File tools\start-ollama.ps1
```

做了什么：

| 项 | 值 | 说明 |
|---|---|---|
| `OLLAMA_KEEP_ALIVE` | `15m` | 写在用户环境变量里，服务端默认值也是 15m；后端每次请求还会再带一遍 |
| `OLLAMA_HOST` | `127.0.0.1:11434` | 只监听本机 |
| 开机自启 | `HKCU\Software\Microsoft\Windows\CurrentVersion\Run` → `DanceMate-Ollama` | 不需要管理员权限；删掉这个键即可取消 |
| 日志 | `%TEMP%\dancemate-ollama.log`、`dancemate-ollama.out/.err` | 启动失败先看这里 |
| 预热 | `start-ollama.ps1` 启动后会发一条 `num_predict=1` 的请求 | 让模型立刻按 15m 驻留，第一条真实指令不用等加载 |

> 顺序建议：先 `install-ollama.ps1`（含 `ollama pull 0.5b`），再重启一次后端；
> 之后开机时自启脚本会把 `ollama serve` 拉起来并预热。想换 1.5B：
> `setx DANCEMATE_OLLAMA_MODEL qwen2.5:1.5b-instruct` 然后重启服务。

可用指令：

| 类别 | 说法示例 |
|---|---|
| 播放控制 | 暂停、继续播放、上一片段、下一片段、重播本段、从头重新播放、开始跟练、播放〈课程名〉 |
| 播放模式 | 自动播放 / 手动播放 / 切换播放模式 |
| 画面 | 显示骨架、隐藏骨架、显示阴影、隐藏阴影（「把骨架隐藏」这类语序也认） |
| 速度 | 快一点、慢一点、恢复原速 |
| 录制 | 开始录制、结束录制 |
| 状态 | 现在进度怎么样、第几段了、多少分 |
| 其他 | 收藏这个课程、安静一点（关播报）、可以说话了、你会什么 |

完整口令表（含同义说法、主动播报时机、排错步骤）见 [`docs/小教练口令合集.md`](docs/小教练口令合集.md)。

小教练的播报默认由**后端本地合成**（Kokoro-82M，ONNX，CPU），音色固定为普通话女声
`zf_xiaoxiao`，不依赖系统语音包，也不会出现"播成粤语/找不到普通话音色"的问题；设置里只有
语音开关和语速，没有音色选择。后端未就绪、请求失败或超过 10s 时自动回退浏览器
`speechSynthesis`。

本地合成是一次性可选安装（`kokoro-onnx` 声明依赖官方 onnxruntime，会覆盖本项目的
`onnxruntime-directml`，所以必须 `--no-deps`）：

```bash
pip install --no-deps kokoro-onnx>=0.6.1
pip install "misaki[zh]>=0.7.4" phonemizer>=3.4 espeakng-loader>=0.2.4
```

模型（`kokoro-v1.0.onnx` 325MB + `voices-v1.0.bin` 28MB）首次启动时后台下载到
`backend/models/kokoro/`，也可以手动放进去；下载完成前接口返回 503，前端继续用浏览器音色。
`GET /api/voice/tts/status` 可查模型是否就绪。

`/api/voice/status` 会返回 `disabled / paused / loading / listening / error` 之一；
没麦克风、没装依赖或 Ollama 没启动都不影响跟练：前端静默降级，意图解析自动回退规则 + 标题模糊匹配。

## 目录结构

```
dance-learning-assistant/
├── index.html
├── css/style.css
├── js/
│   ├── app.js        # 页面主逻辑（路由 / 课程 / 跟练 / 回放 / 个人中心）
│   ├── core/         # 与业务无关的基础设施（见 docs/前端架构.md）
│   │   ├── dom.js        # $ / $$ / sleep / escapeHtml
│   │   ├── format.js     # 时间格式化
│   │   ├── storage.js    # localStorage 容错读写
│   │   ├── toast.js      # 轻提示 + 加载遮罩
│   │   ├── gpu.js        # 渲染档位探测（软件光栅化时降级）
│   │   └── perf-hud.js   # 性能面板埋点
│   ├── voice/coach-voice.js  # 小教练播报（气泡 + TTS + 音色挑选）
│   ├── api.js        # 后端接口
│   ├── config.js     # API base 注入（同源 或 dev.py 代理）
│   ├── catalog.js    # 内置课程目录 + 前端虚拟切片
│   ├── pose.js       # 骨架绘制 + 轮廓映射 + IoU 用的掩码工具
│   ├── live.js       # 低延时 WebSocket 实时链路
│   ├── encode-worker.js # Worker 里用 OffscreenCanvas 编码 JPEG
│   └── replay.js     # 回放播放器
├── assets/media/     # 内置课程视频、封面、首屏配图（离线可用）
├── dev.py            # 前端开发服务器（自动刷新 + /api 代理）
├── Dockerfile
├── docker-compose.yml
├── .env.example
├── deploy/Caddyfile   # 自动 HTTPS + WebSocket 反代
├── backend/
│   ├── run.py
│   ├── requirements.txt
│   ├── app/
│   │   ├── main.py            # FastAPI 入口（托管前端）
│   │   ├── config.py
│   │   ├── api/videos.py      # 上传/切片/搜索/Range 播放/骨架分析
│   │   ├── api/sessions.py    # 回放列表与详情
│   │   ├── api/ws_practice.py # 实时骨架 + 录制
│   │   ├── api/voice.py       # 语音状态 + 指令推送（/ws/voice）
│   │   └── services/
│   │       ├── pose_engine.py    # MediaPipe 封装（串行、单帧）
│   │       ├── teach_pose.py     # 教学视频离线骨架提取
│   │       ├── video_store.py    # 视频库
│   │       └── session_store.py  # 录制存储
│   └── data/                  # 运行时数据（git 忽略）
│       ├── videos/<id>/{source.mp4, meta.json, pose.json, masks.bin}
│       └── sessions/<id>/{frames/*.jpg, poses.json, masks.bin, meta.json}
├── DEVLOG.md / DEVLOG.txt      # 开发日志（技术栈 / Bug 复盘 / 优化 / 时间线）
```

> `masks.bin` 为人物分割掩码：每帧 `uint32(LE) 长度 + PNG 字节`，与 `pose.json` 帧一一对应。

## 内置课程与演示数据

`assets/media/` 里的内置课程（古风燃脂 10 个切片 + 6 个舞种）是随包的静态素材，
由 `js/catalog.js` 声明，**不经过后端**：前端直接播放，因此没有教学骨架与人物掩码，
骨架 / 轮廓对比 / 重合度只对「课程大厅 → 上传视频」进来的课程生效。

「练习回放」里的演示记录由 `js/app.js` 的 `buildDemoSessions()` 生成，默认关闭
（`SHOW_DEMO_SESSIONS = false`）：它们没有真实录制文件、分数是写死的，
打开后会带「演示」角标。真实录制来自跟练页的录制按钮，保存在 `backend/data/sessions/`。

### 想让内置课程也有教学骨架？跑一次 import_builtin

上面说过内置课程默认「不经过后端」。如果你希望古风燃脂 / 各舞种课程也能看到教学骨架、
人物阴影和跟随度，需要把 `assets/media` 里的素材导入后端分析一遍：

```bash
# 先启动后端（另开一个窗口），然后：
python backend/import_builtin.py
```

脚本会复用已有的同名视频、上传缺的、等骨架分析完成，并把生成的 ID 回填到
`js/catalog.js` 的 `backendId`（所以导入后 `git diff js/catalog.js` 会有改动，
这是正常的——但注意**这些 ID 只在你本机的 `backend/data` 里有效**）。

`backend/data` 和 `backend/models` 都不进 git，所以别人 clone 下来时这些 ID 必然
对不上：课程会静默退成本地静态播放（没有骨架），以前控制台只会出现一堆
`/api/videos/xxxx 404`。现在后端启动时会扫一遍 `js/catalog.js`：

- 缺哪个就在 cmd 里 WARNING `内置课程骨架未导入：['39182f8bdb23', ...]`
- `GET /api/health` 的 `builtin.missing` 里列出缺失的 ID
- 前端启动时弹一条提示，直接告诉你跑 `python backend/import_builtin.py`

首屏与关于页的配图是本地静态图（`assets/media/hero-*.jpg`），不依赖任何外链图床。

## 部署（Docker + Caddy，自动 HTTPS）

前置条件：

1. 一台能运行 Docker 的服务器（Linux，2 核 2G 以上；无 GPU 也能跑，CPU 推理约 20~40ms/帧）。
2. 一个域名，DNS **A 记录指向服务器公网 IP**。
3. 服务器安全组/防火墙放行 **80、443**（80 用于 Let's Encrypt 验证）。

```bash
# 1. 上传代码（或 git clone）
git clone https://github.com/Hollybooy/dance-learning-assistant.git
cd dance-learning-assistant

# 2. 配置域名
cp .env.example .env
vi .env          # DOMAIN=dance.example.com  EMAIL=you@example.com

# 3. 启动（首次会构建镜像并下载模型，约 3~5 分钟）
docker compose up -d --build

# 4. 查看证书 / 日志
docker compose logs -f caddy
docker compose ps
```

启动后访问 `https://<你的域名>`，Caddy 会自动申请并续期 Let's Encrypt 证书（HTTPS 是摄像头可用的前提）。

要点：

- `reverse_proxy` 已设置 `flush_interval -1`，避免实时骨架数据被缓冲；WebSocket 由 Caddy 自动升级，无需额外配置。
- 上传视频与练习回放持久化在宿主机 `./backend/data`，重建容器不丢数据。
- `run.py` 只允许单 worker（MediaPipe 引擎为进程内单例），扩缩容请横向加机器而不是加 worker。
- 中国大陆服务器绑定域名需备案；仅 IP 无法签发 Let's Encrypt 证书。
- 容器默认以 root 运行，数据文件属主为 root；如遇权限问题：`sudo chown -R $USER:$USER backend/data`。

### 临时公网演示（内网穿透，免域名）

```bash
# 本机先启动服务
python backend/run.py

# 另开终端，cloudflared 快速隧道（自带 HTTPS，地址随机且进程退出即失效）
cloudflared tunnel --url http://127.0.0.1:8000
```

适合临时给他人演示，不适合长期使用（地址不固定、带宽有限）。

## API

| 方法 | 路径 | 说明 |
|------|------|------|
| POST | `/api/videos/upload` | 上传教学视频，自动转码 H.264、切片并触发骨架分析 |
| GET | `/api/videos` | 视频库列表 |
| GET | `/api/videos/search?q=` | 按标题搜索 |
| GET | `/api/videos/{id}` | 元数据 + 切片 + 骨架状态 |
| GET | `/api/videos/{id}/stream` | 支持 Range 的视频流（拖动进度条无延迟） |
| POST | `/api/videos/{id}/analyze` | 重新提取教学骨架 |
| GET | `/api/videos/{id}/pose?start=&end=` | 教学骨架帧 |
| GET | `/api/sessions` | 练习回放列表 |
| GET | `/api/sessions/{id}` | 回放元数据 + 逐帧骨架 |
| GET | `/api/sessions/{id}/follow` | 回放跟随度（60 格分数 + 平均值，带缓存；`?refresh=1` 强制重算） |
| WS | `/ws/practice` | 实时骨架推流、录制开关 |

WebSocket 协议：

```jsonc
// 客户端 → 服务端
// binary: JPEG 帧
{"type": "record_start", "video_id": "...", "segment_index": 0, "title": "..."}
{"type": "record_stop"}

// 服务端 → 客户端
{"type": "pose", "pose": [[x,y,z,v], ...] | null, "server_ms": 18.2, "dropped": 0}
{"type": "record_started", "session_id": "..."}
{"type": "record_stopped", "session": { /* meta */ }}
```

## 可调参数（环境变量）

| 变量 | 默认 | 说明 |
|------|------|------|
| `DANCEMATE_SEGMENT_SECONDS` | 7 | 切片间隔 |
| `DANCEMATE_TEACH_FPS` | 15 | 教学骨架采样帧率 |
| `DANCEMATE_RECORD_FPS` | 30 | 回放录制帧率（实际受机器负载与网络影响，`meta.fps` 记的是实测值）|
| `DANCEMATE_POSE_COMPLEXITY` | 0 | 0=Lite，1=Full（更准但更慢） |
| `DANCEMATE_POSE_BACKEND` | onnx | onnx（GPU）/ mediapipe（CPU）/ auto |
| `DANCEMATE_ORT_PROVIDER` | dml | ONNX 执行提供程序：dml / cuda / cpu |
| `DANCEMATE_DML_DEVICE` | auto | DirectML 绑哪块卡：auto / nvidia\|amd\|intel / 适配器号（如 1） |
| `DANCEMATE_POSE_SMOOTH` | light | 骨架平滑档位：light（跟手）/ on（更稳）/ off（不插值） |
| `DANCEMATE_POSE_PRIORITY` | 1 | 0 关闭推理线程优先级提升（仅 Windows） |
| `DANCEMATE_MASK_SIZE` | 160 | 回给前端的阴影掩码边长（像素）；调大轮廓更清晰、带宽更大，96 时边缘会糊成一圈光晕 |
| `DANCEMATE_VOICE_THREADS` | CPU 核数一半 | Whisper 的 CPU 线程数 |
| `DANCEMATE_TTS_THREADS` | 2 | Kokoro 合成的 ONNX 线程数 |
| `DANCEMATE_OLLAMA_NUM_THREAD` | CPU 核数一半 | Ollama 意图解析的 CPU 线程数 |
| `DANCEMATE_MAX_UPLOAD_MB` | 800 | 上传大小上限 |
| `DANCEMATE_DATA_DIR` | `backend/data` | 数据目录 |
| `DANCEMATE_VOICE` | 1 | 0 关闭语音助手 |
| `DANCEMATE_WAKE_WORD` | 小教练 | 唤醒词 |
| `DANCEMATE_VOICE_SILENCE` | 0.3 | 说完多久判定结束（秒，按 100ms 一帧计；调大更稳、响应更慢） |
| `DANCEMATE_WHISPER_MODEL` | whisper-base | 模型目录名，可换 whisper-small |
| `DANCEMATE_WHISPER_COMPUTE` | int8 | CTranslate2 计算类型 |
| `DANCEMATE_OLLAMA_URL` | `http://127.0.0.1:11434` | Ollama 地址 |
| `DANCEMATE_TTS_BACKEND` | kokoro | 播报引擎：kokoro（本地合成）/ off（只用浏览器语音） |
| `DANCEMATE_TTS_VOICE` | zf_xiaoxiao | Kokoro 普通话音色（另有 zf_xiaobei/zf_xiaoni/zm_yunxi 等） |
| `DANCEMATE_OLLAMA_MODEL` | qwen2.5:0.5b-instruct | 意图解析模型（1.5b-instruct 更稳，约 1GB） |
| `DANCEMATE_OLLAMA_NUM_GPU` | 0 | 0 强制 CPU，把 GPU 留给姿态推理 |
| `DANCEMATE_OLLAMA_KEEP_ALIVE` | 15m | 模型闲置多久卸载，`-1` 常驻；太短会让每条指令多等 1~2 秒冷加载 |
| `DANCEMATE_PROXY` | 自动探测 `127.0.0.1:7890` | 模型下载代理（仅镜像/官方源都慢时使用）|
| `DANCEMATE_HF_ENDPOINT` | `https://hf-mirror.com` | HuggingFace 镜像 |
| `DANCEMATE_NO_PROXY` | — | 设为 1 只直连，不做代理回退 |

## 后续可优化

- [ ] 教学视频搜索接入外部平台（当前搜索的是本地视频库）
- [ ] 使用 GPU / TFLite delegate 进一步降低推理耗时
- [ ] 骨骼角度序列相似度评分（自动指出错误关节）
- [ ] 多机位与多人场景
