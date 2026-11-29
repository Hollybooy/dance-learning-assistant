/** 轻提示与全屏加载遮罩。两者都只碰 DOM，不依赖业务状态。 */

import { $ } from './dom.js';

const TOAST_LIVE_MS = 3600;

export function toast(message, type = 'info') {
  const stack = $('toast-stack');
  if (!stack) return;
  const item = document.createElement('div');
  item.className = `toast${type === 'error' ? ' is-error' : ''}`;
  item.textContent = message;
  stack.appendChild(item);
  setTimeout(() => item.remove(), TOAST_LIVE_MS);
}

export function showLoader(text, percent = 0) {
  $('loader-text').textContent = text;
  $('loader-fill').style.width = `${Math.max(0, Math.min(100, percent))}%`;
  $('loader').hidden = false;
}

export function setLoaderText(text, percent) {
  $('loader-text').textContent = text;
  if (percent != null) $('loader-fill').style.width = `${Math.max(0, Math.min(100, percent))}%`;
}

export function hideLoader() {
  $('loader').hidden = true;
}
