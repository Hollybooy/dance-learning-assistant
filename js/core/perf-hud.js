/**
 * 性能面板埋点：只负责计数器与面板文字，不参与业务判断。
 *
 * 计数由 app.js 在拿到姿态包、教学视频出帧时累加，这里每秒读一次并清零。
 * 「软件渲染」那条提示来自 core/gpu.js 的检测结果。
 */

import { $ } from './dom.js';
import { LOW_GPU } from './gpu.js';

/** 各处共享的计数器；直接改字段即可，读在 tick() 里做。 */
export const perf = {
  teach: 0,
  live: 0,
  replay: 0,
  dropped: 0,
  serverMs: 0,
  stages: null,
  encodeMs: 0,
  frameAgeMs: 0,
  cameraMs: 0,
};

let isVisible = () => false;
let teachFpsHandle = 0;
let teachFpsMode = '';

/** app.js 告诉这里「什么时候该显示面板」。 */
export function configurePerfHud({ visible }) {
  if (typeof visible === 'function') isVisible = visible;
}

export function syncPerfHud() {
  const hud = $('perf-hud');
  if (hud) hud.hidden = !isVisible();
}

export function startTeachFps() {
  if (teachFpsHandle) return;
  const video = $('teach-video');
  if (video?.requestVideoFrameCallback) {
    // requestVideoFrameCallback 统计的是实际送显帧，能区分「视频掉帧」与「屏幕刷新」
    teachFpsMode = 'video';
    const tick = () => {
      perf.teach += 1;
      teachFpsHandle = video.requestVideoFrameCallback(tick);
    };
    teachFpsHandle = video.requestVideoFrameCallback(tick);
  } else {
    teachFpsMode = 'raf';
    const tick = () => {
      perf.teach += 1;
      teachFpsHandle = requestAnimationFrame(tick);
    };
    teachFpsHandle = requestAnimationFrame(tick);
  }
}

export function stopTeachFps() {
  if (!teachFpsHandle) return;
  if (teachFpsMode === 'video') $('teach-video')?.cancelVideoFrameCallback?.(teachFpsHandle);
  else cancelAnimationFrame(teachFpsHandle);
  teachFpsHandle = 0;
  teachFpsMode = '';
}

export function initPerfHud() {
  window.setInterval(() => {
    if (!isVisible()) return;
    $('perf-teach').textContent = `教学 ${perf.teach} fps`;
    $('perf-live').textContent = `接收 ${perf.live} fps · 推理 ${Math.round(perf.serverMs)}ms`;
    const stages = perf.stages;
    $('perf-stage').textContent = stages
      ? `解码 ${stages.decode_ms} · 骨架 ${stages.infer_ms} · 掩码 ${stages.mask_ms} · 编码 ${Math.round(perf.encodeMs)} ms`
      : `分阶段耗时 -- · 编码 ${Math.round(perf.encodeMs)} ms`;
    if ($('perf-hud-note')) {
      // 抓帧→回显的实测总时长；相机列是摄像头自身出帧延迟，>120ms 通常是曝光/虚拟摄像头
      const gpuNote = LOW_GPU ? ' · 软件渲染（帧率上限约 15fps，打开显卡加速可到 60）' : '';
      $('perf-hud-note').textContent =
        `抓帧→回显 ${Math.round(perf.frameAgeMs)}ms · 相机 ${Math.round(perf.cameraMs)}ms` + gpuNote;
    }
    $('perf-drop').textContent = `丢帧 ${perf.dropped}/s`;
    $('perf-replay').textContent = `回放 ${perf.replay} fps`;
    perf.teach = 0;
    perf.live = 0;
    perf.replay = 0;
    perf.dropped = 0;
  }, 1000);
}
