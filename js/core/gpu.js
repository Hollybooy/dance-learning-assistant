/**
 * 渲染档位：判断浏览器是不是在软件光栅化，并据此降级。
 *
 * 实测背景：显卡加速被关掉时（Edge 落到 ANGLE + "Microsoft Basic Render Driver"），
 * 练习页 9 层 backdrop-filter 盖在播放中的视频上，每帧都要在 CPU 上重做全区域高斯模糊，
 * rAF 从 60fps 掉到 12fps，连摄像头抓帧的编码都被拖到 1 秒。检测到软件渲染就：
 *   - 给 <html> 加 .is-lowgpu，CSS 里关掉所有 backdrop-filter
 *   - 设 window.__dmLowGpu，供 live.js 把上传图降到 384 长边、抓帧上限降到 30fps
 */

const SOFTWARE_RENDERER = /swiftshader|basic render driver|llvmpipe|software (rasterizer|adapter)|microsoft basic/i;

/** @returns {boolean} true 表示在用软件光栅化（或拿不到 WebGL）。 */
export function isSoftwareRenderer() {
  try {
    const probe = document.createElement('canvas');
    const gl = probe.getContext('webgl2') || probe.getContext('webgl');
    if (!gl) return true;
    const ext = gl.getExtension('WEBGL_debug_renderer_info');
    const name = String(ext ? gl.getParameter(ext.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER));
    // 探测完就把上下文丢掉，别多占一个 GL context（上限只有十几个）
    gl.getExtension('WEBGL_lose_context')?.loseContext();
    return SOFTWARE_RENDERER.test(name);
  } catch {
    return false;
  }
}

export const LOW_GPU = isSoftwareRenderer();

export function applyRenderTier() {
  if (!LOW_GPU) return;
  document.documentElement.classList.add('is-lowgpu');
  window.__dmLowGpu = true;
}
