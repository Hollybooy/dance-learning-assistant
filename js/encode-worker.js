/**
 * 帧编码 Worker。
 *
 * 主线程 `drawImage(video)` 之后把画布用 `transferToImageBitmap()` 零拷贝转移过来，
 * 这里再 `OffscreenCanvas.convertToBlob()` 编成 JPEG。
 *
 * 为什么要搬：`toBlob` 在主线程是 10~25ms 的同步开销（软件渲染时实测能到 1 秒），
 * 正好卡住 rAF 与视频解码——骨架"慢半拍"很大一部分来自这里。搬走之后主线程每帧
 * 只剩一次 drawImage（1~3ms），编码和网络往返可以并行。
 */

const state = { canvas: null, ctx: null, type: 'image/jpeg' };

function ensureCanvas(width, height) {
  if (!state.canvas || state.canvas.width !== width || state.canvas.height !== height) {
    state.canvas = new OffscreenCanvas(width, height);
    state.ctx = state.canvas.getContext('2d', { alpha: false });
  }
  return state.ctx;
}

self.onmessage = async (event) => {
  const { id, bitmap, quality, type } = event.data || {};
  if (!bitmap) {
    self.postMessage({ id, error: 'no bitmap' });
    return;
  }
  const started = performance.now();
  try {
    const ctx = ensureCanvas(bitmap.width, bitmap.height);
    if (!ctx) throw new Error('OffscreenCanvas 2d 不可用');
    ctx.drawImage(bitmap, 0, 0);
    bitmap.close();
    const blob = await state.canvas.convertToBlob({
      type: type || state.type,
      quality: quality ?? 0.55,
    });
    self.postMessage({ id, blob, ms: performance.now() - started });
  } catch (error) {
    try {
      bitmap.close();
    } catch {
      /* 已经关掉了 */
    }
    self.postMessage({ id, error: String((error && error.message) || error) });
  }
};
