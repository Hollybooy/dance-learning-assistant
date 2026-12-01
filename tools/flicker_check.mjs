/**
 * 回放骨架闪烁度量：对比「按帧直画」与「插值 + 指数平滑」两种画法。
 *
 * 用法（在仓库根目录）：
 *   node tools/flicker_check.mjs backend/data/sessions/<id>/poses.json [另一个...]
 *
 * 指标是「相邻两次绘制之间，每条连线不透明度的平均变化量」和「消失/出现次数」：
 * 数值越小越稳。之前反馈的"骨头一直在闪"就是这两个值偏高。
 */
import fs from 'node:fs';
import { CONNECTIONS, strength } from '../js/pose.js';

const SMOOTH = 0.62;
const PAINT_FPS = 60;

function lerpPose(from, to, alpha) {
  const out = new Array(to.length);
  for (let i = 0; i < to.length; i += 1) {
    const a = from[i];
    const b = to[i];
    if (!a || !b) {
      out[i] = b || a;
      continue;
    }
    out[i] = [
      a[0] + (b[0] - a[0]) * alpha,
      a[1] + (b[1] - a[1]) * alpha,
      a[2] + (b[2] - a[2]) * alpha,
      a[3] + ((b[3] ?? 0) - (a[3] ?? 0)) * alpha,
    ];
  }
  return out;
}

function smoothPose(prev, next, factor) {
  const t = Math.min(0.95, Math.max(0.05, factor));
  const vis = 0.35;
  return next.map((to, i) => {
    const from = prev?.[i];
    if (!from || !to) return to;
    return [
      from[0] + (to[0] - from[0]) * t,
      from[1] + (to[1] - from[1]) * t,
      from[2] + (to[2] - from[2]) * t,
      from[3] + ((to[3] ?? 0) - (from[3] ?? 0)) * vis,
    ];
  });
}

function connectionAlphas(pose) {
  const out = new Array(CONNECTIONS.length);
  for (let i = 0; i < CONNECTIONS.length; i += 1) {
    const [a, b] = CONNECTIONS[i];
    out[i] = Math.min(strength(pose[a]), strength(pose[b]));
  }
  return out;
}

function measure(alphas) {
  let delta = 0;
  let flips = 0;
  for (let i = 1; i < alphas.length; i += 1) {
    for (let c = 0; c < alphas[i].length; c += 1) {
      const before = alphas[i - 1][c];
      const after = alphas[i][c];
      delta += Math.abs(after - before);
      if ((before < 0.15 && after > 0.5) || (before > 0.5 && after < 0.15)) flips += 1;
    }
  }
  const frames = Math.max(1, alphas.length - 1);
  return {
    delta: +(delta / (frames * CONNECTIONS.length)).toFixed(4),
    flips: +(flips / frames).toFixed(3),
  };
}

function run(file) {
  const frames = JSON.parse(fs.readFileSync(file, 'utf8')).frames.filter((f) => f.pose);
  if (frames.length < 10) return null;
  const start = frames[0].t;
  const end = frames[frames.length - 1].t;

  // 旧画法：30fps 逐帧，直接画
  const raw = frames.map((f) => connectionAlphas(f.pose));

  // 新画法：60fps 时间轴上插值 + 指数平滑
  const smooth = [];
  let state = null;
  for (let t = start; t <= end; t += 1 / PAINT_FPS) {
    let lo = 0;
    let hi = frames.length - 1;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (frames[mid].t < t) lo = mid + 1;
      else hi = mid;
    }
    const entry = frames[lo];
    const next = frames[lo + 1];
    let target = entry.pose;
    if (next?.pose && next.t > entry.t) {
      target = lerpPose(entry.pose, next.pose, Math.min(1, Math.max(0, (t - entry.t) / (next.t - entry.t))));
    }
    state = state ? smoothPose(state, target, SMOOTH) : target.map((p) => [...p]);
    smooth.push(connectionAlphas(state));
  }

  return {
    file: file.split(/[\\/]/).slice(-2).join('/'),
    frames: frames.length,
    raw: measure(raw),
    smooth: measure(smooth),
  };
}

const files = process.argv.slice(2);
if (!files.length) {
  console.error('用法: node tools/flicker_check.mjs <poses.json> [...]');
  process.exit(1);
}
for (const file of files) {
  const result = run(file);
  if (!result) {
    console.log(`${file}: 帧数不足，跳过`);
    continue;
  }
  const gain = result.raw.delta > 0 ? (1 - result.smooth.delta / result.raw.delta) * 100 : 0;
  console.log(
    `${result.file}  帧 ${result.frames}  ` +
      `直画 变化 ${result.raw.delta} / 跳变 ${result.raw.flips}/帧  →  ` +
      `平滑 变化 ${result.smooth.delta} / 跳变 ${result.smooth.flips}/帧  （抖动 -${gain.toFixed(0)}%）`
  );
}
