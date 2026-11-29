/**
 * 小教练的「说」：提示气泡 + 播报。
 *
 * 播报优先走后端 Kokoro（固定普通话音色，与系统语音包无关），失败再退回浏览器
 * speechSynthesis。合成结果按「语速|文本」缓存成 Blob URL，重复提示不再合成。
 *
 * 依赖通过 configureCoachVoice 注入，模块本身不 import 业务状态：
 *   synthesize(text, rate) -> Promise<Blob>   后端 TTS
 *   getRate() -> number                       当前语速
 *   isTipsEnabled() -> boolean                设置里的「语音提示」开关
 */

import { $ } from '../core/dom.js';

const TIP_SHOW_MS = 3400;
const TTS_CACHE_MAX = 40;
const TTS_BLOCK_MS = 30000;

const COACH_VOICE_HINTS = [
  [/natural|online/i, 6],
  [/xiaoxiao/i, 5],
  [/xiaoyi/i, 4.6],
  [/yunxi|yunyang|yunjian|xiaomo/i, 4.2],
  [/ting-?ting/i, 4],
  [/mei-?jia|meijia/i, 3.6],
  [/google/i, 3.2],
  [/yaoyao/i, 2.6],
  [/huihui|kangkang/i, 0.6],
];

let deps = {
  synthesize: null,
  getRate: () => 1,
  isTipsEnabled: () => true,
};
let coachVoices = [];
let coachVoice = null;
let tipHideTimer = 0;
const ttsCache = new Map();
let audio = null;
let speakSeq = 0;
let ttsBlockedUntil = 0;

export function configureCoachVoice(options) {
  deps = { ...deps, ...options };
}

/* ----------------------------------------------------------- 音色选择 */

const voiceLang = (voice) => (voice.lang || '').toLowerCase().replace(/_/g, '-');

/**
 * 只要普通话音色。
 * 旧判断 /^zh([-_](cn|hans|sg))?/ 里分组是可选的，等于「以 zh 开头就算」，
 * 于是 zh-HK（Tracy/Sinji 等粤语音）也会被选进来，播报听起来就是粤语。
 */
export function isMandarinVoice(voice) {
  const lang = voiceLang(voice);
  const name = voice.name || '';
  if (/(^|-)yue\b|zh-(hk|mo)\b/.test(lang)) return false;
  if (/cantonese|粤语|粵語|广东话|廣東話|hong\s*kong|香港/i.test(name)) return false;
  if (lang.startsWith('zh')) return true;
  return /chinese|中文|普通话|國語|国语/i.test(name);
}

/** 普通话优先：zh-CN/zh-Hans/zh-SG 最高，zh-TW/zh-Hant（台湾国语）次之。 */
function mandarinBonus(voice) {
  const lang = voiceLang(voice);
  if (lang === 'zh' || /^zh-?(cn|hans|sg)\b/.test(lang)) return 2;
  if (/^zh-?(tw|hant)\b/.test(lang)) return 1;
  return 0;
}

function coachVoiceScore(voice) {
  const name = voice.name || '';
  let score = 1;
  COACH_VOICE_HINTS.forEach(([pattern, weight]) => {
    if (pattern.test(name)) score = weight;
  });
  if (voice.localService === false) score += 0.2; // 在线音通常更自然
  return score + mandarinBonus(voice);
}

export function loadCoachVoices() {
  if (!('speechSynthesis' in window)) return [];
  coachVoices = window.speechSynthesis
    .getVoices()
    .filter(isMandarinVoice)
    .sort((a, b) => coachVoiceScore(b) - coachVoiceScore(a));
  return coachVoices;
}

export function resolveCoachVoice() {
  if (!('speechSynthesis' in window)) return null;
  const voices = coachVoices.length ? coachVoices : loadCoachVoices();
  // 固定用评分最高的那一个普通话音色，不再读设置里的历史选择
  return voices[0] || null;
}

if ('speechSynthesis' in window && window.speechSynthesis.addEventListener) {
  window.speechSynthesis.addEventListener('voiceschanged', () => {
    coachVoices = [];
    coachVoice = resolveCoachVoice();
  });
}

/* --------------------------------------------------------------- 播报 */

function speakLocal(text, rate) {
  if (!('speechSynthesis' in window) || !('SpeechSynthesisUtterance' in window)) return;
  const synth = window.speechSynthesis;
  try {
    synth.cancel(); // 新提示打断上一条，避免多条叠加
    const utterance = new SpeechSynthesisUtterance(text);
    utterance.lang = 'zh-CN';
    utterance.rate = rate;
    utterance.pitch = 1.05;
    utterance.volume = 1;
    const voice = coachVoice || resolveCoachVoice();
    if (voice) utterance.voice = voice;
    synth.speak(utterance);
  } catch {
    // 浏览器不支持或尚未获得播放权限时，保留文字提示即可
  }
}

async function ttsUrl(text, rate) {
  const key = `${rate.toFixed(2)}|${text}`;
  const cached = ttsCache.get(key);
  if (cached) return cached;
  if (performance.now() < ttsBlockedUntil) throw new Error('tts cooldown');
  let blob;
  try {
    if (!deps.synthesize) throw new Error('tts unavailable');
    blob = await deps.synthesize(text, rate);
  } catch (error) {
    ttsBlockedUntil = performance.now() + TTS_BLOCK_MS;
    throw error;
  }
  const url = URL.createObjectURL(blob);
  ttsCache.set(key, url);
  if (ttsCache.size > TTS_CACHE_MAX) {
    const [oldKey, oldUrl] = ttsCache.entries().next().value;
    ttsCache.delete(oldKey);
    URL.revokeObjectURL(oldUrl);
  }
  return url;
}

export async function speakText(text, { interrupt = true } = {}) {
  if (!text) return;
  const rate = Math.min(2, Math.max(0.5, Number(deps.getRate()) || 1));
  if (interrupt) stopCoachVoice();
  const seq = (speakSeq += 1);
  try {
    const url = await ttsUrl(text, rate);
    if (seq !== speakSeq) return; // 已被更新的提示打断
    const player = new Audio(url);
    audio = player;
    player.onended = () => {
      if (audio === player) audio = null;
    };
    await player.play();
  } catch {
    if (seq !== speakSeq) return;
    speakLocal(text, rate);
  }
}

export function stopCoachVoice() {
  speakSeq += 1; // 让在途的合成请求作废
  if (audio) {
    audio.pause();
    audio.currentTime = 0;
    audio = null;
  }
  if ('speechSynthesis' in window) window.speechSynthesis.cancel();
}

/** 只有「语音提示」开着才播；气泡本身不受影响。 */
export function speakCoachTip(text) {
  if (!deps.isTipsEnabled()) return;
  speakText(text);
}

/* --------------------------------------------------------------- 气泡 */

export function showCoachTip(text) {
  const tip = $('coach-tip');
  if (!tip) return;
  tip.textContent = text;
  tip.hidden = false;
  // 强制回流，保证 hidden 移除后过渡动画生效
  void tip.offsetWidth;
  tip.classList.add('is-show');
  speakCoachTip(text);
  clearTimeout(tipHideTimer);
  tipHideTimer = setTimeout(() => {
    tip.classList.remove('is-show');
    setTimeout(() => {
      if (!tip.classList.contains('is-show')) tip.hidden = true;
    }, 260);
  }, TIP_SHOW_MS);
}

export function hideCoachTip() {
  const tip = $('coach-tip');
  if (!tip) return;
  clearTimeout(tipHideTimer);
  tip.classList.remove('is-show');
  tip.hidden = true;
  stopCoachVoice();
}
