/**
 * 骨架绘制与轮廓映射工具。
 *
 * 后端返回的关键点为归一化坐标 [x, y, z, visibility]（MediaPipe 33 点）。
 * 坐标映射统一在"显示像素空间"完成，自动适配 object-fit: contain 造成的留白。
 */

// 注意：0 号点是「鼻子」。MediaPipe 的 33 点模型没有脖子，
// 旧版直接把 0 连到双肩，画出来就是脸上一个鼻尖点 + 一个三角，
// 看着像"把鼻子当成了骨架关节"。这里改用双肩中点合成的脖子（见 drawPose）。
export const CONNECTIONS = [
  [11, 12],
  [11, 13], [13, 15], [15, 17], [15, 19], [15, 21], [17, 19],
  [12, 14], [14, 16], [16, 18], [16, 20], [16, 22], [18, 20],
  [11, 23], [12, 24], [23, 24],
  [23, 25], [25, 27], [27, 29], [27, 31], [29, 31],
  [24, 26], [26, 28], [28, 30], [28, 32], [30, 32],
];

// 只画关节圆点；0~10 是面部（鼻/眼/耳/嘴），默认只取几个做小点，
// 头心锚点仍由 headPoint 用鼻/耳合成
const KEY_JOINTS = [11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22,
  23, 24, 25, 26, 27, 28, 29, 30, 31, 32];
const FACE_JOINTS = [0, 2, 5, 7, 8, 9, 10];
// 可见度门槛：ONNX 版腿/手的 visibility 常年在 0.3~0.5 徘徊（实测膝盖 11%、脚踝
// 12% 的帧低于 0.3），照 0.3 硬截会把整条腿、整只手剪掉——看起来就是"识别不到骨骼"。
// 0.15 以下才真当不可见；0.15~0.3 之间的点淡画，骨架保持连贯。
const MIN_VISIBILITY = 0.15;
const WEAK_VISIBILITY = 0.05;
// 0.22 以上算"实"：0.05~0.22 之间线性过渡，权重连续变化而不是 0/0.5/1 三档跳变。
const STRONG_VISIBILITY = 0.22;
// visibility 的时间平滑系数。模型的可见度是逐帧独立的，同一关节会在阈值附近
// 来回抖（实测某会话每 2 帧就有一个关节闪烁一次），硬阈值画出来就是"骨架闪"。
// 0.35 大约相当于 3 帧的滑动平均：噪声被压平，真消失时仍然 3~4 帧内淡出。
const VISIBILITY_SMOOTH = 0.35;
// 腿/髋被画面裁掉时，模型仍会给出画面外的坐标（ONNX 版可见度恒为 1），
// 直接连线会甩出几条出画面的长线，看着像"识别坏了"。超出画面太多的点不画。
const FRAME_MARGIN = 0.02;

/** 点是否在画面内（与可见度无关）。 */
function inFrame(point) {
  if (!point) return false;
  return (
    point[0] > -FRAME_MARGIN &&
    point[0] < 1 + FRAME_MARGIN &&
    point[1] > -FRAME_MARGIN &&
    point[1] < 1 + FRAME_MARGIN
  );
}

/**
 * 连线强度：0~1 连续值。可见度越高越实，不再分成 0/0.5/1 三档——
 * 三档在阈值附近抖动时会让整条线段忽明忽暗，是"骨架闪"的主要来源。
 * 导出给 tools/flicker_check.mjs 做前后对比，业务代码请勿在外部依赖具体曲线。
 */
export function strength(point) {
  if (!point || !inFrame(point)) return 0;
  const v = point[3] ?? 1;
  if (v <= WEAK_VISIBILITY) return 0;
  const t = Math.min(1, (v - WEAK_VISIBILITY) / (STRONG_VISIBILITY - WEAK_VISIBILITY));
  return t * t * (3 - 2 * t);
}

function onScreen(point) {
  if (!point) return false;
  if ((point[3] ?? 1) < MIN_VISIBILITY) return false;
  return inFrame(point);
}

/** 双肩中点作为脖子：33 点模型里唯一可靠的躯干上端。 */
export function neckPoint(pose) {
  const left = pose[11];
  const right = pose[12];
  if (!onScreen(left) || !onScreen(right)) return null;
  return [
    (left[0] + right[0]) / 2,
    (left[1] + right[1]) / 2,
    (left[2] + right[2]) / 2,
    Math.min(left[3] ?? 1, right[3] ?? 1),
  ];
}

/**
 * 头部锚点：鼻子（0）与双耳（7/8）里可见点的平均。
 *
 * 直接用鼻子会在脸上落一个孤点（就是当初被误认为"鼻子当关节"的观感），
 * 和双耳平均后落在头部中间，画出来是"头"而不是"鼻子"。
 * 三个点都不可见（背对镜头/低头出画）时返回 null，不画头部。
 */
export function headPoint(pose) {
  const parts = [0, 7, 8].map((i) => pose[i]).filter(onScreen);
  if (!parts.length) return null;
  let sx = 0;
  let sy = 0;
  let sz = 0;
  let visibility = 1;
  for (const p of parts) {
    sx += p[0];
    sy += p[1];
    sz += p[2];
    visibility = Math.min(visibility, p[3] ?? 1);
  }
  return [sx / parts.length, sy / parts.length, sz / parts.length, visibility];
}

/** 计算 object-fit: contain 时媒体在容器内的实际显示区域。 */
export function fitRect(width, height, mediaWidth, mediaHeight) {
  return contentRect(width, height, mediaWidth, mediaHeight, 'contain');
}

/**
 * 计算媒体在容器内的实际显示区域。
 *
 * `object-fit: cover` 会等比放大后裁掉溢出部分，此时画面内容和「容器大小」
 * 不是一个东西——竖屏素材铺在横屏舞台里，显示范围比 fitRect 算出来的大得多。
 * 叠加层的骨架/阴影必须按真实的显示矩形来画，否则整个骨架会缩小、偏移
 * （用横屏素材时 cover 和 contain 恰好相等，所以一直没暴露）。
 */
export function contentRect(width, height, mediaWidth, mediaHeight, mode = 'contain') {
  if (!mediaWidth || !mediaHeight || !width || !height) {
    return { x: 0, y: 0, w: width, h: height };
  }
  const scaleX = width / mediaWidth;
  const scaleY = height / mediaHeight;
  const scale = mode === 'cover' ? Math.max(scaleX, scaleY) : Math.min(scaleX, scaleY);
  const w = mediaWidth * scale;
  const h = mediaHeight * scale;
  return { x: (width - w) / 2, y: (height - h) / 2, w, h };
}

/**
 * 骨架平滑：把「显示用骨架」朝最新一次推理结果做指数插值。
 *
 * 服务端大约 20~25fps 才回一次结果，直接画会一顿一顿；
 * 绘制循环是 60fps，每帧只挪一部分距离，人眼看到的就是连续运动。
 * 坐标按 factor 插值；visibility 走更慢的 VISIBILITY_SMOOTH——
 * 位置要跟手，可见度不能跟抖动（否则关节会一闪一闪）。
 */
export function smoothPose(previous, next, factor = 0.5) {
  if (!next) return null;
  if (!previous || previous.length !== next.length) {
    return next.map((point) => (point ? [...point] : point));
  }
  const blend = Math.min(0.95, Math.max(0.05, factor));
  const out = new Array(next.length);
  for (let i = 0; i < next.length; i += 1) {
    const from = previous[i];
    const to = next[i];
    if (!to) {
      out[i] = from ? [...from] : to;
    } else if (!from) {
      out[i] = [...to];
    } else {
      out[i] = [
        from[0] + (to[0] - from[0]) * blend,
        from[1] + (to[1] - from[1]) * blend,
        from[2] + (to[2] - from[2]) * blend,
        smoothVisibility(from[3], to[3]),
      ];
    }
  }
  return out;
}

/** visibility 的时间平滑：两端都缺失时返回 undefined，交由调用方兜底。 */
function smoothVisibility(from, to) {
  if (from === undefined || from === null) return to;
  if (to === undefined || to === null) return from;
  return from + (to - from) * VISIBILITY_SMOOTH;
}

// 人物锁定：一帧之内骨架整块换位置，几乎都是识别跟丢（框到了背景/第二个人），
// 不是人在动。正常跳舞相邻两帧的中心位移很少超过 0.5 个躯干（实测近景 p99 约 0.1，
// 大幅度转身也就 0.3~0.4），所以这里按躯干长度归一化后再判。
export const TELEPORT_JUMP_TORSO = 0.55;
export const TELEPORT_TORSO_RANGE = [0.7, 1.45];
const TORSO_JOINTS = [11, 12, 23, 24];

/** 取肩–髋中点当人体中心、肩中点到髋中点的距离当躯干长度；点不全就返回 null。 */
export function torsoMetrics(pose) {
  if (!pose || pose.length < 25) return null;
  const points = {};
  for (const index of TORSO_JOINTS) {
    const point = pose[index];
    if (!point || (point[3] ?? 1) < 0.3) return null;
    points[index] = point;
  }
  const shoulderX = (points[11][0] + points[12][0]) / 2;
  const shoulderY = (points[11][1] + points[12][1]) / 2;
  const hipX = (points[23][0] + points[24][0]) / 2;
  const hipY = (points[23][1] + points[24][1]) / 2;
  const torso = Math.hypot(shoulderX - hipX, shoulderY - hipY);
  if (!(torso > 0.01)) return null;
  return { cx: (shoulderX + hipX) / 2, cy: (shoulderY + hipY) / 2, torso };
}

/**
 * 这一帧的骨架是不是「瞬移」了：相对参考骨架中心位移超过 0.55 个躯干，
 * 或躯干长度突变到 0.7~1.45 倍之外。点不全时一律返回 false（宁可放过，不乱丢）。
 */
export function isTeleport(pose, reference) {
  const cur = torsoMetrics(pose);
  const ref = torsoMetrics(reference);
  if (!cur || !ref) return false;
  const jump = Math.hypot(cur.cx - ref.cx, cur.cy - ref.cy) / ref.torso;
  if (jump > TELEPORT_JUMP_TORSO) return true;
  const ratio = cur.torso / ref.torso;
  return ratio < TELEPORT_TORSO_RANGE[0] || ratio > TELEPORT_TORSO_RANGE[1];
}

export function drawPose(ctx, pose, rect, options = {}) {
  if (!pose) return;
  const {
    color = '#00e5a0',
    lineWidth = 3,
    alpha = 1,
    jointAlpha = 1,
    dashed = false,
    joints = true,
    shadow = false,
  } = options;

  ctx.save();
  ctx.globalAlpha = alpha;
  ctx.strokeStyle = color;
  ctx.fillStyle = color;
  ctx.lineWidth = lineWidth;
  ctx.lineCap = 'round';
  ctx.lineJoin = 'round';
  if (dashed) ctx.setLineDash([7, 6]);
  if (shadow) {
    ctx.shadowColor = color;
    ctx.shadowBlur = 8;
  }

  const toXY = (p) => [rect.x + p[0] * rect.w, rect.y + p[1] * rect.h];

  for (const [a, b] of CONNECTIONS) {
    const sa = strength(pose[a]);
    const sb = strength(pose[b]);
    // 一端可靠、另一端可见度偏低时仍然连上（淡一点），避免整条腿/手凭空断掉。
    // 权重取两端较小值：可见度连续变化时线段随之淡入淡出，而不是闪一下消失。
    if (!sa || !sb) continue;
    const [ax, ay] = toXY(pose[a]);
    const [bx, by] = toXY(pose[b]);
    ctx.globalAlpha = alpha * Math.min(sa, sb);
    ctx.beginPath();
    ctx.moveTo(ax, ay);
    ctx.lineTo(bx, by);
    ctx.stroke();
  }
  ctx.globalAlpha = alpha;

  // 脖子（双肩中点）连到两肩：替代原来"鼻尖连双肩"的三角
  const neck = neckPoint(pose);
  if (neck) {
    const [nx, ny] = toXY(neck);
    const neckAlpha = alpha * Math.min(strength(pose[11]), strength(pose[12]));
    for (const shoulder of [11, 12]) {
      const p = pose[shoulder];
      // 用 strength() 而不是 onScreen()：可见度在阈值附近抖动时，
      // 硬开关会让这根线整根消失再出现，看起来就是"骨头在闪"
      if (!p || strength(p) <= 0) continue;
      const [sx, sy] = toXY(p);
      ctx.globalAlpha = neckAlpha;
      ctx.beginPath();
      ctx.moveTo(nx, ny);
      ctx.lineTo(sx, sy);
      ctx.stroke();
    }
    ctx.globalAlpha = alpha;
  }

  // 头部：脖子连到头心，头顶不再空一块
  const head = headPoint(pose);
  if (head) {
    const [hx, hy] = toXY(head);
    if (neck) {
      const [nx, ny] = toXY(neck);
      ctx.globalAlpha = alpha * strength(head);
      ctx.beginPath();
      ctx.moveTo(nx, ny);
      ctx.lineTo(hx, hy);
      ctx.stroke();
      ctx.globalAlpha = alpha;
    }
  }

  if (joints) {
    ctx.setLineDash([]);
    // 关节点的可见度单独控制：阴影为主视觉时，点只做淡辅助
    ctx.globalAlpha = alpha * jointAlpha;
    for (const index of KEY_JOINTS) {
      const s = strength(pose[index]);
      if (!s) continue;
      const [x, y] = toXY(pose[index]);
      // 手腕/脚踝以外的末端小点（手指、脚跟、脚尖）画小一号，避免糊成一团
      const small = index >= 17 && index <= 22 || index >= 29;
      ctx.globalAlpha = alpha * jointAlpha * s;
      ctx.beginPath();
      ctx.arc(x, y, lineWidth * (small ? 0.85 : 1.1), 0, Math.PI * 2);
      ctx.fill();
    }
    // 面部只落几个小点：给"头在哪里"一个参照，不喧宾夺主
    for (const index of FACE_JOINTS) {
      const s = strength(pose[index]);
      if (!s) continue;
      const [x, y] = toXY(pose[index]);
      ctx.globalAlpha = alpha * jointAlpha * 0.55 * s;
      ctx.beginPath();
      ctx.arc(x, y, lineWidth * 0.5, 0, Math.PI * 2);
      ctx.fill();
    }
    ctx.globalAlpha = alpha * jointAlpha;
    if (head) {
      const [hx, hy] = toXY(head);
      ctx.beginPath();
      ctx.arc(hx, hy, lineWidth * 1.2, 0, Math.PI * 2);
      ctx.fill();
    }
    ctx.globalAlpha = alpha;
  }
  ctx.restore();
}

/** 人体尺度：髋部中心与肩髋躯干长度（像素）。 */
function metrics(pose, rect) {
  const vis = (p) => p && (p[3] ?? 1) >= MIN_VISIBILITY;
  const pt = (p) => ({ x: rect.x + p[0] * rect.w, y: rect.y + p[1] * rect.h });
  const mid = (a, b) => ({ x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 });

  const shL = pose[11];
  const shR = pose[12];
  const hipL = pose[23];
  const hipR = pose[24];

  if (vis(shL) && vis(shR) && vis(hipL) && vis(hipR)) {
    const hip = mid(pt(hipL), pt(hipR));
    const shoulder = mid(pt(shL), pt(shR));
    return { hip, shoulder, torso: Math.hypot(shoulder.x - hip.x, shoulder.y - hip.y) || 1 };
  }

  // 半身入镜（坐姿/镜头近）时髋部常不可见：降级用肩宽估算躯干长度，
  // 肩部中心作为锚点，保证对比轮廓不因取景而整体消失
  if (vis(shL) && vis(shR)) {
    const a = pt(shL);
    const b = pt(shR);
    const shoulder = mid(a, b);
    const torso = Math.hypot(a.x - b.x, a.y - b.y) * 1.4 || 1;
    return { hip: { x: shoulder.x, y: shoulder.y + torso }, shoulder, torso };
  }

  return null;
}

/**
 * 将 sourcePose 的轮廓映射到 targetPose 的人体尺度上（髋部对齐 + 躯干等比缩放）。
 * 用于把教学视频轮廓叠加到摄像头画面（或回放画面）上做对比。
 */
export function mapPose(sourcePose, sourceRect, targetPose, targetRect) {
  const source = metrics(sourcePose, sourceRect);
  const target = metrics(targetPose, targetRect);
  if (!source || !target) return null;
  const scale = target.torso / source.torso;

  return sourcePose.map((p) => {
    if (!p) return null;
    const px = sourceRect.x + p[0] * sourceRect.w;
    const py = sourceRect.y + p[1] * sourceRect.h;
    const mx = target.hip.x + (px - source.hip.x) * scale;
    const my = target.hip.y + (py - source.hip.y) * scale;
    return [
      (mx - targetRect.x) / targetRect.w,
      (my - targetRect.y) / targetRect.h,
      p[2],
      p[3],
    ];
  });
}

/** 水平翻转骨架（x → 1-x）。
 * 教学视频是正向视角、摄像头是镜像显示：跨视角映射骨架时必须先翻转，
 * 否则映射出的轮廓左右相反（镜像感）。
 */
export function flipX(pose) {
  if (!pose) return pose;
  return pose.map((p) => (p ? [1 - p[0], p[1], p[2], p[3]] : p));
}

/* ------------------------------------------------------------ 人物阴影 */

let shadowCanvasEl = null;

/** 把灰度掩码（0=背景 255=人物）着色并拉伸绘制到 rect。
 * @param maskImage 已解码的掩码 ImageBitmap
 * @param flipXMask 掩码需要水平翻转（教学掩码映射到镜像的摄像头画面时）
 */
export function drawShadow(ctx, maskImage, rect, color, alpha = 0.32, flipXMask = false) {
  if (!maskImage) return;
  const w = maskImage.width;
  const h = maskImage.height;
  if (!shadowCanvasEl) shadowCanvasEl = document.createElement('canvas');
  if (shadowCanvasEl.width !== w || shadowCanvasEl.height !== h) {
    shadowCanvasEl.width = w;
    shadowCanvasEl.height = h;
  }
  const c = shadowCanvasEl.getContext('2d');
  c.globalCompositeOperation = 'source-over';
  c.clearRect(0, 0, w, h);
  if (flipXMask) {
    c.save();
    c.translate(w, 0);
    c.scale(-1, 1);
    c.drawImage(maskImage, 0, 0);
    c.restore();
  } else {
    c.drawImage(maskImage, 0, 0);
  }
  // 剪影染色：保留掩码形状，把颜色"灌"进去
  c.globalCompositeOperation = 'source-in';
  c.fillStyle = color;
  c.fillRect(0, 0, w, h);

  ctx.save();
  ctx.globalAlpha = alpha;
  ctx.drawImage(shadowCanvasEl, rect.x, rect.y, rect.w, rect.h);
  ctx.restore();
}

/** 解码掩码 PNG 为 ImageBitmap。 */
export async function decodeMask(bytes) {
  if (!bytes) return null;
  return createImageBitmap(new Blob([bytes], { type: 'image/png' }));
}

/** 解析 masks.bin：每帧 [uint32 LE 长度][PNG 字节]，返回 Uint8Array|null 数组。 */
export function parseMaskBin(buffer) {
  const view = new DataView(buffer);
  const frames = [];
  let offset = 0;
  while (offset + 4 <= buffer.byteLength) {
    const len = view.getUint32(offset, true);
    offset += 4;
    frames.push(len ? new Uint8Array(buffer, offset, len) : null);
    offset += len;
  }
  return frames;
}

/** 掩码位图 LRU 缓存：教学视频几千帧，只保留最近用到的。
 * get() 同步返回已就绪的位图（未命中返回 null 并在后台预热），绘制循环无需 await。
 */
export function createMaskCache(limit = 180) {
  const bitmaps = new Map();
  const inflight = new Map();
  return {
    get(key, loader) {
      const hit = bitmaps.get(key);
      if (hit) return hit;
      if (!inflight.has(key)) {
        inflight.set(
          key,
          (async () => {
            try {
              const bitmap = await decodeMask(await loader());
              if (bitmap) {
                bitmaps.set(key, bitmap);
                if (bitmaps.size > limit) {
                  bitmaps.delete(bitmaps.keys().next().value);
                }
              }
              return bitmap;
            } catch {
              return null;
            } finally {
              inflight.delete(key);
            }
          })()
        );
      }
      return null;
    },
  };
}

/**
 * 教学掩码映射到对比画布的区域（与 mapPose 相同的髋部对齐 + 躯干等比缩放）。
 * 掩码覆盖源画面整帧，因此只需把整帧矩形做同样的仿射变换。
 */
export function mapShadowRect(sourcePose, sourceRect, targetPose, targetRect) {
  const source = metrics(sourcePose, sourceRect);
  const target = metrics(targetPose, targetRect);
  if (!source || !target) return null;
  const scale = target.torso / source.torso;
  return {
    x: target.hip.x + (sourceRect.x - source.hip.x) * scale,
    y: target.hip.y + (sourceRect.y - source.hip.y) * scale,
    w: sourceRect.w * scale,
    h: sourceRect.h * scale,
  };
}

/** 在按时间排序的骨架帧中取最接近 t 的一帧。 */
export function poseAt(frames, t) {
  if (!frames || !frames.length) return null;
  let lo = 0;
  let hi = frames.length - 1;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (frames[mid].t < t) lo = mid + 1;
    else hi = mid;
  }
  const current = frames[lo];
  const prev = lo > 0 ? frames[lo - 1] : null;
  if (prev && Math.abs(prev.t - t) < Math.abs(current.t - t)) return prev;
  return current;
}
