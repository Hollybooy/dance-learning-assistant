/**
 * 纠错回放播放器。
 *
 * 逐帧读取录制好的 JPEG + 骨架数据，播放时把教学视频对应时刻的轮廓
 * 按人体尺度映射到回放人物身上，形成"教学 vs 实际"的叠加对比。
 */

import {
  drawPose,
  drawShadow,
  mapPose,
  mapShadowRect,
  poseAt,
  smoothPose,
  flipX,
  parseMaskBin,
  createMaskCache,
} from './pose.js';
import { mediaUrl } from './config.js';

const PRELOAD_AHEAD = 36;

// 回放帧率（30fps）低于屏幕刷新率（60fps），直接按帧画就是"一顿一顿 + 关节跳"。
// 先按时间在相邻两帧之间插值，再做一次指数平滑；可见度的平滑更慢（见 smoothPose），
// 关节才不会在阈值附近一亮一灭。
const POSE_SMOOTH = 0.62;
const SNAP_THRESHOLD = 0.25;

// 「当前帧掩码还没解出来时沿用上一张」最多沿用几帧。之前是无条件沿用，录制里那一帧
// 没检测到人（masks.bin 里长度 0，单条回放最多连续 16 帧）时，阴影就冻在上一张轮廓上，
// 骨架却还在走 —— 观感就是「阴影卡一下，然后彻底不同步」。超过这个帧数宁可先不画阴影。
const MASK_MAX_LAG = 2;

// 回放帧图片的缓存上限。一条 111 秒的实拍有 3000 多张 480p 的 JPEG，不设上限的话
// 拖动几次进度条就把几百 MB 的解码位图全留在内存里，长回放会越播越卡。
const IMAGE_CACHE_LIMIT = 240;

/** 两帧骨架按 alpha 线性插值（visibility 一起插，避免中途出现无可见度的点） */
function lerpPose(from, to, alpha) {
  if (!from) return to;
  if (!to) return from;
  const out = new Array(to.length);
  for (let i = 0; i < to.length; i += 1) {
    const a = from[i];
    const b = to[i];
    if (!a) out[i] = b ? [...b] : b;
    else if (!b) out[i] = [...a];
    else {
      out[i] = [
        a[0] + (b[0] - a[0]) * alpha,
        a[1] + (b[1] - a[1]) * alpha,
        a[2] + (b[2] - a[2]) * alpha,
        (a[3] ?? 0) + ((b[3] ?? 0) - (a[3] ?? 0)) * alpha,
      ];
    }
  }
  return out;
}

function clonePose(pose) {
  return pose ? pose.map((point) => (point ? [...point] : point)) : null;
}

export class ReplayPlayer {
  constructor({ canvas, seekBar, timeLabel, playButton, getTeachFrames, getTeachMasks, onState }) {
    this.canvas = canvas;
    this.ctx = canvas.getContext('2d');
    this.seekBar = seekBar;
    this.timeLabel = timeLabel;
    this.playButton = playButton;
    this.getTeachFrames = getTeachFrames;
    this.getTeachMasks = getTeachMasks || null;
    // 播放状态变化时通知外部：播放按钮的图标由外部统一维护
    this.onState = onState || null;

    this.session = null;
    this.frames = [];
    this.teachFrames = [];
    this.duration = 0;
    this.playhead = 0;
    this.playing = false;
    this.showTeach = true;
    this.showShadow = true;
    this.images = new Map();
    // 录制帧的人物掩码（顺序与 poses.json 帧一致）与教学掩码缓存
    this.maskFrames = null;
    this.teachMaskFrames = null;
    // 缓存要覆盖整个预取窗口（否则顺序播放时每帧都是新 key，命中率为 0）
    this.maskCache = createMaskCache(600);
    // 上一帧已解码的轮廓：当前帧还没解出来时先沿用，避免阴影忽隐忽现
    this._selfMaskBmp = null;
    this._selfMaskIdx = -1;
    this._teachMaskBmp = null;
    this._teachMaskIdx = -1;
    this._redrawPending = false;

    if (!canvas.width || !canvas.height) {
      canvas.width = 640;
      canvas.height = 480;
    }

    this._lastTick = 0;
    this._tick = this._tick.bind(this);

    seekBar.addEventListener('input', () => {
      if (seekBar.dataset.mode === 'video' || !this.session) return;
      const ratio = Number(seekBar.value) / 1000;
      this.seek(ratio * this.duration);
    });
    // 播放按钮不在这里绑定：页面需要区分「真实录制」与「演示视频」两种回放，
    // 统一由 app.js 处理（这里再绑一次会导致一次点击 play→pause 互相抵消）
  }

  async load(session) {
    this.pause();
    this.session = session;
    this.frames = session.frames || [];
    this.duration = session.duration || this.frames.at(-1)?.t || 0;
    this.playhead = 0;
    this.images.clear();
    this.teachFrames = [];
    this.maskFrames = null;
    this.teachMaskFrames = null;
    this._selfMaskBmp = null;
    this._selfMaskIdx = -1;
    this._teachMaskBmp = null;
    this._teachMaskIdx = -1;
    // 换了回放：清掉上一条的平滑状态，否则首帧会从别人的姿势慢慢追过来
    this._smoothAt = null;
    this._smoothPose = null;
    this._teachSmoothAt = null;
    this._teachSmoothPose = null;

    if (session.video_id) {
      try {
        this.teachFrames = (await this.getTeachFrames(session.video_id)) || [];
      } catch {
        this.teachFrames = [];
      }
      if (this.getTeachMasks) {
        this.teachMaskFrames = await this.getTeachMasks(session.video_id).catch(() => null);
      }
    }

    // 录制侧掩码（可能不存在：老录制）
    if (session.masks_url) {
      try {
        const res = await fetch(mediaUrl(session.masks_url));
        if (!res.ok) throw new Error('no masks');
        this.maskFrames = parseMaskBin(await res.arrayBuffer());
      } catch {
        this.maskFrames = null;
      }
    }

    const first = this._image(this.frames[0]?.i ?? 1);
    await new Promise((resolve) => {
      if (first.complete) return resolve();
      first.onload = resolve;
      first.onerror = resolve;
    });

    if (first.naturalWidth) {
      this.canvas.width = first.naturalWidth;
      this.canvas.height = first.naturalHeight;
    }

    // 首帧就绪前先解码开头一段掩码，播放一开始阴影就是完整的
    this._warmMasks(0);
    this._draw();
    this._syncBar();
    return this.frames.length;
  }

  _image(index) {
    if (!index) return new Image();
    let image = this.images.get(index);
    if (!image) {
      image = new Image();
      image.decoding = 'async';
      image.src = mediaUrl(
        `/media/sessions/${this.session.id}/frames/${String(index).padStart(5, '0')}.jpg`
      );
      this.images.set(index, image);
      // 按下标先后淘汰最旧的：预取只往后 36 帧，被淘汰的不会再被立刻用到
      while (this.images.size > IMAGE_CACHE_LIMIT) {
        const oldest = this.images.keys().next().value;
        if (oldest === index) break;
        this.images.delete(oldest);
      }
    }
    return image;
  }

  _frameIndex(t) {
    const frames = this.frames;
    if (!frames.length) return -1;
    let lo = 0;
    let hi = frames.length - 1;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (frames[mid].t < t) lo = mid + 1;
      else hi = mid;
    }
    return lo;
  }

  /**
   * 回放骨架：相邻帧按时间插值 + 指数平滑。
   *
   * 录制是 30fps、屏幕是 60fps，直接按帧画就是"关节每两帧跳一次"；
   * 再叠上关键点本身的抖动和可见度的阈值效应，看起来就是骨头一直在闪。
   */
  _poseForDraw(t, index) {
    const frames = this.frames;
    const entry = frames[Math.max(0, index)];
    if (!entry?.pose) {
      this._smoothAt = null;
      this._smoothPose = null;
      return null;
    }
    const next = frames[index + 1];
    let target = entry.pose;
    if (next?.pose && next.t > entry.t) {
      const alpha = Math.min(1, Math.max(0, (t - entry.t) / (next.t - entry.t)));
      target = lerpPose(entry.pose, next.pose, alpha);
    }
    // 跳转（拖动进度条、循环回开头）时直接对齐，不要拖着上一段的姿势慢慢追
    const snap =
      this._smoothAt == null || Math.abs(t - this._smoothAt) > SNAP_THRESHOLD || t < this._smoothAt;
    this._smoothAt = t;
    this._smoothPose =
      snap || !this._smoothPose ? clonePose(target) : smoothPose(this._smoothPose, target, POSE_SMOOTH);
    return this._smoothPose;
  }

  /** 教学骨架同样做时间平滑，虚线轮廓才不会一跳一跳 */
  _teachPoseForDraw(t, pose) {
    const snap =
      this._teachSmoothAt == null ||
      Math.abs(t - this._teachSmoothAt) > SNAP_THRESHOLD ||
      t < this._teachSmoothAt;
    this._teachSmoothAt = t;
    this._teachSmoothPose =
      snap || !this._teachSmoothPose ? clonePose(pose) : smoothPose(this._teachSmoothPose, pose, POSE_SMOOTH);
    return this._teachSmoothPose;
  }

  _teachTime(t) {
    const s = this.session;
    const lastT = this.teachFrames.at(-1)?.t ?? 0;

    // 优先按录制瞬间的真实播放位置推进；录制时若用了倍速，则按同速推进
    if (s && s.teach_start != null) {
      const rate = s.teach_rate > 0 ? s.teach_rate : 1;
      const target = s.teach_start + t * rate;
      const limit = s.segment_end ?? lastT;
      return Math.min(target, limit);
    }

    const ratio = this.duration > 0 ? Math.min(1, Math.max(0, t / this.duration)) : 0;
    if (s && s.segment_start != null && s.segment_end != null) {
      return s.segment_start + ratio * (s.segment_end - s.segment_start);
    }
    return ratio * lastT;
  }

  _draw() {
    const { ctx, canvas } = this;
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    this.onFrame?.();
    ctx.fillStyle = '#070a0d';
    ctx.fillRect(0, 0, canvas.width, canvas.height);

    if (!this.session || !this.frames.length) return;

    const index = this._frameIndex(this.playhead);
    const entry = this.frames[Math.max(0, index)];
    if (!entry) return;

    const image = this._image(entry.i);
    if (image.complete && image.naturalWidth) {
      ctx.drawImage(image, 0, 0, canvas.width, canvas.height);
    }

    const pose = this._poseForDraw(this.playhead, Math.max(0, index));
    const rect = { x: 0, y: 0, w: canvas.width, h: canvas.height };
    if (pose) {
      // 自己的人物阴影（录制时保存的人物分割掩码）
      if (this.showShadow && this.maskFrames) {
        const maskData = this.maskFrames[entry.i - 1] ?? null;
        const bitmap = maskData
          ? this.maskCache.get(`rec:${entry.i}`, async () => maskData)
          : null;
        if (bitmap) {
          this._selfMaskBmp = bitmap;
          this._selfMaskIdx = entry.i;
        }
        // 解码没就绪时最多沿用 MASK_MAX_LAG 帧；当前帧本来就没有轮廓（没检测到人）时直接不画，
        // 否则几秒前的阴影会停在原地，看着就是「卡一下然后和骨骼错开」
        const lag = entry.i - this._selfMaskIdx;
        const activeMask =
          bitmap || (this._selfMaskIdx > 0 && lag >= 0 && lag <= MASK_MAX_LAG ? this._selfMaskBmp : null);
        if (activeMask) drawShadow(ctx, activeMask, rect, '#00e5a0', 0.35);
        else this._scheduleRedraw();
      }
      drawPose(ctx, pose, rect, {
        color: '#00e5a0',
        lineWidth: 3,
        alpha: 0.8,
        jointAlpha: 0.45,
        shadow: true,
      });
    }

    if (this.showTeach && pose && this.teachFrames.length) {
      const teachFrame = poseAt(this.teachFrames, this._teachTime(entry.t));
      if (teachFrame?.pose) {
        const flippedTeach = flipX(this._teachPoseForDraw(this._teachTime(entry.t), teachFrame.pose));
        // 教学骨架先翻转到镜像视角，再映射到录制画面上，左右方向与实际动作一致
        const mapped = mapPose(flippedTeach, rect, pose, rect);
        if (mapped) {
          // 教学人物阴影：同样翻转后按人体尺度映射
          if (this.showShadow && this.teachMaskFrames && teachFrame.i != null) {
            const teachMask = this.teachMaskFrames[teachFrame.i] ?? null;
            const bitmap = teachMask
              ? this.maskCache.get(`teach:${teachFrame.i}`, async () => teachMask)
              : null;
            if (bitmap) {
              this._teachMaskBmp = bitmap;
              this._teachMaskIdx = teachFrame.i;
            }
            // 教学帧率只有 15fps，同样只允许沿用两帧（约 0.13 秒）
            const teachLag = teachFrame.i - this._teachMaskIdx;
            const activeMask =
              bitmap ||
              (this._teachMaskIdx >= 0 && teachLag >= 0 && teachLag <= MASK_MAX_LAG
                ? this._teachMaskBmp
                : null);
            const shadowRect = mapShadowRect(flippedTeach, rect, pose, rect);
            if (activeMask && shadowRect) {
              drawShadow(ctx, activeMask, shadowRect, '#ff5c8a', 0.22, true);
            }
            this._warmTeachMasks(teachFrame.i);
          }
          drawPose(ctx, mapped, rect, {
            color: '#ff5c8a',
            lineWidth: 2.5,
            dashed: true,
            alpha: 0.6,
            jointAlpha: 0.45,
          });
        }
      }
    }

    // 预加载后续帧（画面 + 掩码），保证播放顺滑且阴影不闪
    for (let i = index; i < Math.min(this.frames.length, index + PRELOAD_AHEAD); i += 1) {
      this._image(this.frames[i].i);
    }
    this._warmMasks(index);
  }

  /** 预解码后续录制帧掩码：把"每帧现解"改成"提前解码"，播放时直接命中缓存。 */
  _warmMasks(index) {
    if (!this.maskFrames) return;
    const end = Math.min(this.frames.length, index + PRELOAD_AHEAD);
    for (let i = Math.max(0, index); i < end; i += 1) {
      const frameIndex = this.frames[i]?.i;
      if (!frameIndex) continue;
      const data = this.maskFrames[frameIndex - 1];
      if (data) this.maskCache.get(`rec:${frameIndex}`, async () => data);
    }
  }

  /** 预解码后续教学帧掩码（教学帧率低于回放帧率，预热窗口足够覆盖）。 */
  _warmTeachMasks(startIndex) {
    if (!this.teachMaskFrames || startIndex == null) return;
    const end = Math.min(this.teachMaskFrames.length, startIndex + PRELOAD_AHEAD);
    for (let i = Math.max(0, startIndex); i < end; i += 1) {
      const data = this.teachMaskFrames[i];
      if (data) this.maskCache.get(`teach:${i}`, async () => data);
    }
  }

  /** 暂停状态下首帧掩码还在解码：稍后补画一帧，避免暂停时看不到阴影。 */
  _scheduleRedraw() {
    if (this.playing || this._redrawPending) return;
    this._redrawPending = true;
    setTimeout(() => {
      this._redrawPending = false;
      if (!this.playing && this.session) this._draw();
    }, 120);
  }

  _syncBar() {
    const ratio = this.duration > 0 ? this.playhead / this.duration : 0;
    this.seekBar.value = String(Math.round(ratio * 1000));
    this.timeLabel.textContent = `${formatTime(this.playhead)} / ${formatTime(this.duration)}`;
  }

  play() {
    if (!this.session || !this.frames.length || this.playing) return;
    if (this.playhead >= this.duration) this.playhead = 0;
    this.playing = true;
    this._lastTick = performance.now();
    this._syncBar();
    this.onState?.(true);
    requestAnimationFrame(this._tick);
  }

  pause() {
    this.playing = false;
    if (this.session) this._syncBar();
    this.onState?.(false);
  }

  toggle() {
    if (this.playing) this.pause();
    else this.play();
  }

  seek(t) {
    this.playhead = Math.min(this.duration, Math.max(0, t));
    // 跳转后旧轮廓不再对应当前画面，清掉并预热新位置，等解码完成再补画
    this._selfMaskBmp = null;
    this._selfMaskIdx = -1;
    this._teachMaskBmp = null;
    this._teachMaskIdx = -1;
    this._warmMasks(Math.max(0, this._frameIndex(this.playhead)));
    this._draw();
    this._syncBar();
  }

  _tick(now) {
    if (!this.playing) return;
    const dt = Math.min(0.1, (now - this._lastTick) / 1000);
    this._lastTick = now;
    this.playhead = Math.min(this.duration, this.playhead + dt);
    this._draw();
    this._syncBar();

    if (this.playhead >= this.duration) {
      this.playing = false;
      this._syncBar();
      this.onState?.(false); // 播完把外部播放图标切回「播放」
      return;
    }
    requestAnimationFrame(this._tick);
  }
}

function formatTime(seconds) {
  const total = Math.max(0, Math.floor(seconds || 0));
  const m = String(Math.floor(total / 60)).padStart(2, '0');
  const s = String(total % 60).padStart(2, '0');
  return `${m}:${s}`;
}
