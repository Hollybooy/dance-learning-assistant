/**
 * DOM 与通用小工具。
 *
 * 从这里开始，前端按「core / voice / 业务视图」分层：
 *   core/dom.js       —— 取节点、等待、转义（零依赖）
 *   core/format.js    —— 时间/日期格式化
 *   core/storage.js   —— localStorage 的容错读写
 *   core/toast.js     —— 轻提示与加载遮罩
 *   core/gpu.js       —— 渲染档位探测
 *   core/perf-hud.js  —— 性能面板埋点
 *   voice/coach-voice.js —— 小教练播报（TTS + 提示气泡）
 * 业务视图（首页/大厅/跟练/回放/个人页）仍集中在 app.js，等它们之间的
 * 相互依赖理清后再拆，避免为了「看起来模块化」把状态搅乱。
 */

export const $ = (id) => document.getElementById(id);

export const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];

export const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

const HTML_ESCAPES = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };

export function escapeHtml(value) {
  return String(value ?? '').replace(/[&<>"']/g, (ch) => HTML_ESCAPES[ch]);
}
