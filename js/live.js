/**
 * 实时跟练链路：摄像头 → JPEG 帧 → WebSocket → 服务端骨架 → 回包。
 *
 * 低延时设计：
 *  - JPEG 编码放进 Worker（js/encode-worker.js + OffscreenCanvas），主线程只做 drawImage；
 *  - 端上只保留少量帧在途：收到回包才释放名额，绝不堆积；
 *  - 采集长边压到 480、JPEG q=0.55（姿态模型输入只有 256x256，再大都是浪费编码时间）；
 *  - 抓帧保持摄像头原始比例、不做裁切：后端的归一化坐标直接对应整幅视频，
 *    前端用 fitRect 画骨架/阴影不会左右拉伸错位，也不会把人裁出画面；
 *  - 不做固定间隔节流，靠「在途名额 + 服务端丢帧回执」自然控流；
 *  - 骨架绘制留在前端（逐帧插值到 60fps），服务端只回 33 个关键点。
 */

import { wsUrl } from './config.js';

// 摄像头请求分辨率：只要够 480 长边重采样即可，过高只是徒增采集/编码耗时
const CAPTURE_IDEAL_WIDTH = 640;
const CAPTURE_IDEAL_HEIGHT = 480;
// 发送前把长边压到 480：姿态模型输入只有 256x256，再大都是浪费
const CAPTURE_LONG_SIDE = 480;
// 软件渲染（见 app.js 的 LOW_GPU 检测）时上传图降到 384 长边：读回+编码的像素少一半，
// 姿态模型输入本来就只有 256，精度几乎不受影响
const CAPTURE_LONG_SIDE_LOW = 384;
const JPEG_QUALITY = 0.55;
const ACK_TIMEOUT_MS = 600;
const RECONNECT_DELAY_MS = 800;
// 帧率上限：硬件加速下向摄像头要 60fps（720p 多数能到，30fps 是「老监视器」习惯，
// 跟练时手势细节全糊在一起）；软件渲染时只要 30fps——编不出来，多要给谁看都只是丢帧。
const TARGET_FPS = window.__dmLowGpu ? 30 : 60;
// 在途帧数：1 帧会被「编码 16ms + 往返 16ms」串行卡住（实测 17fps）；
// 2 帧能把吞吐顶到 21~23fps，多余的帧由服务端丢帧回执吸收（skip 不耗推理）。
const MAX_IN_FLIGHT = 2;
// 编码是瓶颈时（encode > 25ms）才多挂一帧：让「编码」和「往返」重叠起来，
// 否则加在途只是把队列堆长、延迟变高而没有吞吐收益。
const MAX_IN_FLIGHT_BURST = 3;
// 说明：不做固定间隔节流。抓帧本身要 15~20ms，再叠加间隔会把帧率压到 17fps 左右；
// 反而让在途名额（2 帧）+ 服务端丢帧回执来控流，实测骨架刷新能到 20~25fps。

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

// Worker 编码超时：超过这个值说明 Worker 没起来/被挂起了，退回主线程 toBlob
const ENCODE_TIMEOUT_MS = 3000;

export class LivePoseStream {
  constructor({ video, onPose, onStatus, onRecordState }) {
    this.video = video;
    this.onPose = onPose;
    this.onStatus = onStatus;
    this.onRecordState = onRecordState;

    this.stream = null;
    this.ws = null;
    this.running = false;
    this.recording = false;
    this.sentAt = 0;
    this._inFlight = 0;
    this._slotWaiters = [];
    // 每帧的发送时刻，按顺序记录：服务端一帧一回，回包时取最早的一条算真实 RTT
    this._sendTimes = [];
    this._lastSendAt = 0;
    this._latestMask = null; // 最近解码的人物掩码 ImageBitmap
    this._canvas = document.createElement('canvas');
    // 软件渲染时把抓帧画布固定成 CPU 后端：原本每一帧都要把 GPU 纹理读回内存，
    // 而 WARP 下这次读回会让 toBlob 排队到合成器空闲（实测 1 秒以上）。
    // willReadFrequently 让 Skia 直接在内存里画，toBlob 立刻能编码。
    this._ctx = this._canvas.getContext('2d', {
      alpha: false,
      willReadFrequently: Boolean(window.__dmLowGpu),
    });
    // Worker 编码（离线线程）：可用时主线程只保留 drawImage，编码不再卡渲染
    this._encoder = null;
    this._encoderTried = false;
    this._encoderRetryAt = 0;
    this._encoderReason = '';
    this._workerEncode = false;
    this._encodeSeq = 0;
    this._encodeWaiters = new Map();
    this._offscreen = null;
    this._offCtx = null;
    this._loopRunning = false;
    // 每 2 秒把浏览器侧的真实数字报给服务端（/api/perf 可查）：
    // 骨架"慢"到底慢在采集、编码还是相机，光看服务端指标是分辨不出来的
    this._statsTimer = null;
    this._statsPrev = 0;
    this._statsFrames = 0;
    this._lastRtt = 0;
  }

  async start() {
    if (this.running) return;
    this.running = true;
    this._resetSlots();
    this.onStatus?.('正在请求摄像头…');

    try {
      this.stream = await this._openWithFallback();
    } catch (error) {
      this.running = false;
      this.onStatus?.('摄像头不可用');
      throw error;
    }

    this.video.srcObject = this.stream;
    await this.video.play().catch(() => {});
    this._connect();
    if (!this._loopRunning) {
      this._loopRunning = true;
      this._loop();
    }
    this._startStats();
  }

  stop() {
    this.running = false;
    this._stopStats();
    this._resetSlots();
    this._closeSocket();
    this._shutdownEncoder();
    if (this.stream) {
      this.stream.getTracks().forEach((track) => track.stop());
      this.stream = null;
    }
    this.video.srcObject = null;
    this.onStatus?.('已停止');
  }

  /** 带兜底的摄像头打开：默认设备失败时，逐个尝试其余摄像头。 */
  async _openWithFallback() {
    try {
      return await this._openStream();
    } catch (error) {
      // 只有"设备本身打不开"类错误才值得换设备重试；权限拒绝直接抛出
      const retryable = ['NotReadableError', 'TrackStartError', 'AbortError', 'NotFoundError'];
      if (!retryable.includes(error?.name)) throw error;

      let devices = [];
      try {
        devices = (await navigator.mediaDevices.enumerateDevices()).filter(
          (d) => d.kind === 'videoinput'
        );
      } catch {
        /* 枚举失败则维持原错误 */
      }
      if (devices.length <= 1) throw error;

      let lastError = error;
      for (const device of devices) {
        this.onStatus?.(`正在尝试摄像头：${device.label || '未命名设备'}`);
        try {
          return await navigator.mediaDevices.getUserMedia({
            video: {
              deviceId: { exact: device.deviceId },
              width: { ideal: CAPTURE_IDEAL_WIDTH },
              height: { ideal: CAPTURE_IDEAL_HEIGHT },
              frameRate: { ideal: TARGET_FPS },
            },
            audio: false,
          });
        } catch (deviceError) {
          lastError = deviceError;
        }
      }
      throw lastError;
    }
  }

  async _openStream() {
    try {
      return await navigator.mediaDevices.getUserMedia({
        video: {
          width: { ideal: CAPTURE_IDEAL_WIDTH },
          height: { ideal: CAPTURE_IDEAL_HEIGHT },
          frameRate: { ideal: TARGET_FPS },
        },
        audio: false,
      });
    } catch (error) {
      // 分辨率/帧率约束不被支持时，降级为"任意摄像头"再试一次
      if (error?.name === 'OverconstrainedError') {
        return navigator.mediaDevices.getUserMedia({ video: true, audio: false });
      }
      throw error;
    }
  }

  _connect() {
    const ws = new WebSocket(wsUrl('/ws/practice'));
    ws.binaryType = 'arraybuffer';
    this.ws = ws;

    ws.onopen = () => {
      // 新连接从零开始：丢掉上一次连接遗留的在途名额与发送时刻，避免断线重连后
      // 采集循环永远卡在 _acquireSlot 上（表现为连接正常但一帧都不发）
      this._resetSlots();
      this.onStatus?.('实时骨架已连接');
    };

    ws.onmessage = (event) => {
      let message;
      try {
        message = JSON.parse(event.data);
      } catch {
        return;
      }
      this._handle(message);
    };

    ws.onclose = () => {
      if (!this.running) return;
      // 服务端没了就永远不会回包，在途名额必须在这里复位，否则重连后采集循环死锁
      this._resetSlots();
      this.onStatus?.('连接断开，重连中…');
      setTimeout(() => {
        if (this.running) this._connect();
      }, RECONNECT_DELAY_MS);
    };

    ws.onerror = () => {
      /* onclose 里统一处理重连 */
    };
  }

  _closeSocket() {
    const ws = this.ws;
    this.ws = null;
    if (ws) {
      ws.onclose = null;
      ws.onmessage = null;
      try {
        ws.close();
      } catch {
        /* ignore */
      }
    }
  }

  /**
   * 回包到达：取对应那一帧的发送时刻算真实往返（含服务端推理）。
   * 服务端收到新帧发现上一帧还在推理时会立刻回 skip，所以 skip 可能先于
   * 上一帧的 pose 到达：pose 配最早的一帧，skip 配最新的一帧。
   */
  _takeRtt(forSkip = false) {
    if (!this._sendTimes.length) return 0;
    const sentAt = forSkip ? this._sendTimes.pop() : this._sendTimes.shift();
    return sentAt ? performance.now() - sentAt : 0;
  }

  _handle(message) {
    if (message.type === 'pose') {
      const rtt = this._takeRtt();
      this._lastRtt = rtt;
      // 掩码异步解码：骨架先走不阻塞显示，位图就位后下一帧起用于绘制阴影
      if (message.mask) {
        const binary = atob(message.mask);
        const bytes = new Uint8Array(binary.length);
        for (let i = 0; i < binary.length; i += 1) bytes[i] = binary.charCodeAt(i);
        createImageBitmap(new Blob([bytes], { type: 'image/png' }))
          .then((bitmap) => {
            this._latestMask = bitmap;
          })
          .catch(() => {});
      } else {
        this._latestMask = null;
      }
      this.onPose?.({
        pose: message.pose,
        mask: this._latestMask ?? null,
        serverMs: message.server_ms ?? 0,
        stages: message.stages ?? null,
        rtt,
        dropped: message.dropped ?? 0,
        // 服务端丢帧补齐：这一帧的骨架是沿用的上一帧，heldMs 已沿用多久
        stale: Boolean(message.stale),
        heldMs: message.held_ms ?? 0,
        holdMs: message.hold_ms ?? 0,
        // 分段耗时：编码（toBlob）与「抓帧→回显」总时长，用来定位延迟到底花在哪
        encodeMs: this._encodeMs ?? 0,
        frameAgeMs: this._lastGrabAt ? performance.now() - this._lastGrabAt : 0,
        cameraMs: this._cameraMs ?? 0,
      });
      this._releaseSlot();
    } else if (message.type === 'skip') {
      // 服务端丢帧（上一帧还在推理）也会回执，收到就释放名额，避免等 ACK 超时才复位
      this.skipped = (this.skipped || 0) + 1;
      this._takeRtt(true); // 这一帧没有结果，但仍要出队，保证后续 RTT 对齐
      this._releaseSlot();
    } else if (message.type === 'ready') {
      this.onStatus?.(`实时骨架已连接 · 录制 ${message.record_fps}fps`);
    } else if (message.type === 'record_started') {
      this.recording = true;
      this.onRecordState?.({ recording: true, sessionId: message.session_id, title: message.title });
    } else if (message.type === 'record_stopped') {
      this.recording = false;
      this.onRecordState?.({ recording: false, session: message.session });
    } else if (message.type === 'error') {
      // 服务端推理异常（模型缺失/下载失败最常见）：把 hint 也带上，别只丢一行栈信息
      this.onStatus?.(`识别失败：${message.message}`);
      this.onError?.(message.hint ? `${message.message}（${message.hint}）` : message.message);
    }
  }

  /** 占用一个在途名额；满员时等待回包释放 */
  _acquireSlot() {
    const limit = this._maxInFlight || MAX_IN_FLIGHT;
    if (this._inFlight < limit) {
      this._inFlight += 1;
      return Promise.resolve();
    }
    return new Promise((resolve) => {
      this._slotWaiters.push(resolve);
    }).then(() => {
      this._inFlight += 1;
    });
  }

  _releaseSlot() {
    this._inFlight = Math.max(0, this._inFlight - 1);
    const waiters = this._slotWaiters.splice(0);
    waiters.forEach((resolve) => resolve());
  }

  /** 长时间收不到回包（服务端卡住/网络抖动）时复位名额，避免链路停摆 */
  _resetSlots() {
    this._inFlight = 0;
    this._sendTimes.length = 0; // 丢弃失配的发送时刻，否则 RTT 会一直错位
    const waiters = this._slotWaiters.splice(0);
    waiters.forEach((resolve) => resolve());
  }

  /** 每 2 秒上报一次浏览器侧指标，服务端 /api/perf 可查，不用再手动看面板 */
  _startStats() {
    if (this._statsTimer) return;
    this._statsPrev = performance.now();
    this._statsFrames = 0;
    this._longPrev = (window.__dmDiag && window.__dmDiag.longMs) || 0;
    this._statsTimer = setInterval(() => {
      const now = performance.now();
      // 看门狗：回包迟迟不来（服务端卡死/半开连接）时主动复位在途名额。
      // 放在定时器里而不是采集循环顶部——循环一旦阻塞在 _acquireSlot 就再也走不到顶部
      if (this._inFlight > 0 && now - this._lastSendAt > ACK_TIMEOUT_MS + 400) {
        this._resetSlots();
      }
      const seconds = (now - this._statsPrev) / 1000;
      const captureFps = seconds > 0 ? this._statsFrames / seconds : 0;
      this._statsPrev = now;
      this._statsFrames = 0;
      // 主线程开销：叠加层绘制耗时 / rAF 帧率 / 这 2 秒里的长任务总时长。
      // 这三项高说明是「画骨架」把主线程占满，连带着抓帧编码也被拖慢
      const diag = window.__dmDiag || {};
      const longNow = diag.longMs || 0;
      const longDelta = longNow - (this._longPrev || 0);
      this._longPrev = longNow;
      // 在途帧数自适应：编码慢就把管线填满（编码与往返重叠），延迟抬头就收回 2 帧保跟手
      const rtt = this._lastRtt || 0;
      if ((this._encodeMs || 0) > 25 && rtt > 0 && rtt < 120) this._maxInFlight = MAX_IN_FLIGHT_BURST;
      else if (rtt > 150) this._maxInFlight = MAX_IN_FLIGHT;
      if (!this.ws || this.ws.readyState !== WebSocket.OPEN) return;
      try {
        this.ws.send(
          JSON.stringify({
            type: 'client_stats',
            capture_fps: Number(captureFps.toFixed(1)),
            target_fps: TARGET_FPS,
            in_flight: this._inFlight,
            max_in_flight: this._maxInFlight || MAX_IN_FLIGHT,
            raf_fps: Number((diag.rafFps || 0).toFixed(1)),
            overlay_ms: Number((diag.drawMs || 0).toFixed(1)),
            long_ms: Number(longDelta.toFixed(0)),
            // 标签页可见性：后台/被遮挡时浏览器会把定时器与 toBlob 回调限流到 ~1 次/秒，
            // 采集帧率会假性崩塌，和「模型慢」不是一回事
            vis: document.visibilityState,
            low_gpu: Boolean(window.__dmLowGpu),
            wait_ms: Number((this._waitMs || 0).toFixed(1)),
            draw_ms: Number((this._drawMs || 0).toFixed(1)),
            encode_ms: Number((this._encodeMs || 0).toFixed(1)),
            // 编码是否在 Worker 里跑：true 表示这几毫秒不占用主线程
            worker: this._workerEncode,
            encoder_note: this._encoderReason || '',
            // 抓帧时刻到现在：含编码 + 发送 + 服务端 + 回包 + 浏览器解析
            frame_age_ms: this._lastGrabAt ? Number((now - this._lastGrabAt).toFixed(1)) : null,
            camera_ms: this._cameraMs ? Number(this._cameraMs.toFixed(1)) : null,
            rtt_ms: Number((this._lastRtt || 0).toFixed(1)),
            skipped: this.skipped || 0,
          })
        );
      } catch {
        /* 连接刚断，忽略 */
      }
    }, 2000);
  }

  _stopStats() {
    if (this._statsTimer) {
      clearInterval(this._statsTimer);
      this._statsTimer = null;
    }
  }

  async _loop() {
    while (this._loopRunning) {
      if (!this.running || !this.ws || this.ws.readyState !== WebSocket.OPEN) {
        await sleep(60);
        continue;
      }
      if (document.hidden) {
        // 切到别的标签页时别继续抓帧：白白占 CPU/GPU，回包也没人看
        await sleep(250);
        continue;
      }
      if (this.video.readyState < 2 || !this.video.videoWidth) {
        await sleep(60);
        continue;
      }
      if (this._inFlight > 0 && performance.now() - this._lastSendAt > ACK_TIMEOUT_MS + 400) {
        this._resetSlots();
      }

      await this._acquireSlot();
      if (!this.running || !this.ws || this.ws.readyState !== WebSocket.OPEN) {
        this._releaseSlot();
        await sleep(60);
        continue;
      }

      const blob = await this._grab();
      if (!blob) {
        this._releaseSlot();
        await sleep(20);
        continue;
      }

      this.sentAt = performance.now();
      this._lastSendAt = this.sentAt;
      try {
        this.ws.send(blob);
        this._sendTimes.push(this.sentAt);
      } catch {
        this._releaseSlot();
        await sleep(100);
        continue;
      }
    }
  }

  /**
   * 等「下一帧真实画面」再抓图。
   * 以前直接用 drawImage 抓，摄像头 30fps 而循环跑得更快时会重复抓同一帧：
   * 既浪费带宽，也让 RTT 与延迟统计偏小、掩盖真实问题。
   * 不支持 requestVideoFrameCallback 的浏览器退回 ~33ms 定时。
   */
  _waitVideoFrame(timeoutMs = 90) {
    const started = performance.now();
    return new Promise((resolve) => {
      let settled = false;
      let viaCallback = false;
      const finish = () => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        // 回调没来（隐藏/离屏 video 在部分浏览器不派发帧回调）就永久降级成定时兜底，
        // 否则每一帧都要空等超时，反而把采集帧率拖死
        if (!viaCallback) this._rvfcUsable = false;
        this._waitMs = performance.now() - started;
        resolve();
      };
      // 视频暂停/已结束说明等不到新画面，直接抓当前帧，别白等
      if (this.video.paused || this.video.ended) {
        this._waitMs = 0;
        resolve();
        return;
      }
      const timer = setTimeout(finish, timeoutMs);
      if (typeof this.video.requestVideoFrameCallback === 'function' && this._rvfcUsable !== false) {
        this.video.requestVideoFrameCallback((_now, meta) => {
          viaCallback = true;
          this._rvfcUsable = true;
          const capture = Number(meta?.captureTime);
          if (capture > 0) {
            const lag = performance.now() - capture;
            // captureTime 与 performance.now() 同源时才是有效测量，个别平台恒为 0
            if (lag > 0 && lag < 1000) this._cameraMs = lag;
          }
          finish();
        });
      } else {
        setTimeout(finish, 33);
      }
    });
  }

  async _grab() {
    const video = this.video;
    const vw = video.videoWidth;
    const vh = video.videoHeight;
    if (!vw || !vh) return null;

    // 只在「当前这帧已经抓过」时才等下一帧。抓帧循环本身比摄像头慢（实测约 60ms/帧）时，
    // currentTime 必然已经前进，再等一帧纯属白等 30~40ms，这就是骨架慢半拍的来源之一。
    const shownAt = video.currentTime;
    if (!this._noWaitFrame && shownAt === this._lastVideoTime) {
      await this._waitVideoFrame(25);
      if (video.currentTime === shownAt) {
        this._dupStreak = (this._dupStreak || 0) + 1;
        // 少数设备 currentTime 不随画面前进，连续抓到同一帧就彻底放弃等待
        if (this._dupStreak >= 3) this._noWaitFrame = true;
      } else {
        this._dupStreak = 0;
      }
    }
    this._lastVideoTime = video.currentTime;
    if (!this.running || video.readyState < 2) return null;

    // 保持整幅画面（不裁切）：长边压到 480（软件渲染 384），短边按摄像头比例算。
    // 这样归一化坐标 == 视频坐标，前端 fitRect 映射时骨架不会横向拉伸。
    const longSide = window.__dmLowGpu ? CAPTURE_LONG_SIDE_LOW : CAPTURE_LONG_SIDE;
    const scale = Math.min(1, longSide / Math.max(vw, vh));
    const cw = Math.max(2, Math.round(vw * scale));
    const ch = Math.max(2, Math.round(vh * scale));

    const drawStart = performance.now();
    let blob = null;
    if (this._ensureEncoder()) {
      if (this._offscreen.width !== cw || this._offscreen.height !== ch) {
        this._offscreen.width = cw;
        this._offscreen.height = ch;
      }
      this._offCtx.drawImage(video, 0, 0, cw, ch);
      this._drawMs = performance.now() - drawStart;
      this._lastGrabAt = performance.now();
      // transferToImageBitmap 是零拷贝转移：画布内容直接交给 Worker，主线程不再碰像素
      const bitmap = this._offscreen.transferToImageBitmap();
      blob = await this._encodeInWorker(bitmap);
      if (!blob) blob = await this._encodeOnCanvas(video, cw, ch);
    } else {
      blob = await this._encodeOnCanvas(video, cw, ch, drawStart);
    }
    if (!blob) return null;
    this._statsFrames += 1;
    return blob;
  }

  /** 主线程兜底：drawImage + toBlob（Worker 不可用或超时时走这里）。 */
  async _encodeOnCanvas(video, cw, ch, drawStarted) {
    if (this._canvas.width !== cw || this._canvas.height !== ch) {
      this._canvas.width = cw;
      this._canvas.height = ch;
    }
    const drawStart = drawStarted ?? performance.now();
    this._ctx.drawImage(video, 0, 0, cw, ch);
    this._drawMs = performance.now() - drawStart;
    this._lastGrabAt = performance.now();
    const encodeStart = performance.now();
    const blob = await new Promise((resolve) => {
      this._canvas.toBlob((b) => resolve(b), 'image/jpeg', JPEG_QUALITY);
    });
    this._encodeMs = performance.now() - encodeStart;
    this._workerEncode = false;
    return blob;
  }

  /**
   * 建 Worker 编码器。不可用（老浏览器/Worker 起不来）时返回 null，
   * 并在 `_encoderReason` 里留下原因，方便 /api/perf 排查。
   */
  _ensureEncoder() {
    if (this._encoder) return this._encoder;
    if (this._encoderTried) {
      // 兼容性不支持就别再试了；超时 / Worker 报错这类偶发问题，30 秒后允许重来一次
      if (!this._encoderRetryAt || performance.now() < this._encoderRetryAt) return null;
    }
    this._encoderTried = true;
    try {
      if (typeof Worker !== 'function' || typeof OffscreenCanvas === 'undefined') {
        this._encoderReason = 'browser-unsupported';
        return null;
      }
      if (typeof OffscreenCanvas.prototype.transferToImageBitmap !== 'function') {
        this._encoderReason = 'no-transferToImageBitmap';
        return null;
      }
      this._offscreen = new OffscreenCanvas(2, 2);
      this._offCtx = this._offscreen.getContext('2d', { alpha: false });
      if (!this._offCtx) {
        this._encoderReason = 'no-offscreen-2d';
        this._offscreen = null;
        return null;
      }
      const worker = new Worker(new URL('./encode-worker.js', import.meta.url), { type: 'module' });
      worker.onmessage = (event) => {
        const { id, blob, error } = event.data || {};
        const waiter = this._encodeWaiters.get(id);
        if (!waiter) return;
        this._encodeWaiters.delete(id);
        if (error) {
          this._disableEncoder(`encode-error: ${error}`);
          waiter(null);
          return;
        }
        waiter(blob);
      };
      worker.onerror = (event) => {
        this._disableEncoder(`worker-error: ${event?.message || 'unknown'}`);
        for (const waiter of this._encodeWaiters.values()) waiter(null);
        this._encodeWaiters.clear();
      };
      this._encoder = worker;
      return worker;
    } catch (error) {
      this._disableEncoder(String((error && error.message) || error));
      return null;
    }
  }

  _disableEncoder(reason) {
    this._encoderReason = String(reason || 'unknown');
    this._workerEncode = false;
    this._encoderRetryAt = performance.now() + 30000;
    if (this._encoder) {
      try {
        this._encoder.terminate();
      } catch {
        /* 已经没了 */
      }
    }
    this._encoder = null;
    this._offscreen = null;
    this._offCtx = null;
  }

  /** 停流时彻底收工：Worker 停掉、还在等的编码请求直接判失败（调用方会退回主线程或丢弃）。 */
  _shutdownEncoder() {
    if (this._encoder) {
      try {
        this._encoder.terminate();
      } catch {
        /* 已经没了 */
      }
    }
    this._encoder = null;
    this._offscreen = null;
    this._offCtx = null;
    for (const [, done] of this._encodeWaiters) done(null);
    this._encodeWaiters.clear();
  }

  /** 把画布交给 Worker 编码；超时或失败返回 null，由调用方退回主线程。 */
  _encodeInWorker(bitmap) {
    const worker = this._encoder;
    if (!worker) {
      try {
        bitmap.close();
      } catch {
        /* 忽略 */
      }
      return Promise.resolve(null);
    }
    const id = ++this._encodeSeq;
    const started = performance.now();
    return new Promise((resolve) => {
      const timer = setTimeout(() => {
        if (!this._encodeWaiters.delete(id)) return; // 已被 _shutdownEncoder 收走
        this._disableEncoder('encode-timeout');
        resolve(null);
      }, ENCODE_TIMEOUT_MS);
      this._encodeWaiters.set(id, (blob) => {
        clearTimeout(timer);
        if (blob) {
          this._encodeMs = performance.now() - started;
          this._workerEncode = true;
        }
        resolve(blob);
      });
      try {
        worker.postMessage({ id, bitmap, quality: JPEG_QUALITY }, [bitmap]);
      } catch (error) {
        clearTimeout(timer);
        this._encodeWaiters.delete(id);
        this._disableEncoder(String((error && error.message) || error));
        resolve(null);
      }
    });
  }

  sendRecordStart(meta) {
    if (!this.ws || this.ws.readyState !== WebSocket.OPEN) {
      this.onStatus?.('实时链路未连接，无法录制');
      return;
    }
    this.ws.send(JSON.stringify({ type: 'record_start', ...meta }));
  }

  sendRecordStop() {
    if (!this.ws || this.ws.readyState !== WebSocket.OPEN) return;
    this.ws.send(JSON.stringify({ type: 'record_stop' }));
  }
}
