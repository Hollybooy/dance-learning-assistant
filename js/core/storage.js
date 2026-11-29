/**
 * localStorage 的容错读写。
 *
 * 旧代码在每个 load* 里重复 try/catch + JSON.parse，写坏了就直接抛错把整页拖挂；
 * 收敛到这里后只有一个容错点：读不出来就给默认值，存不进去（隐私模式/满额）就静默。
 */

export function readJson(key, fallback = null) {
  try {
    const raw = localStorage.getItem(key);
    if (raw == null) return fallback;
    return JSON.parse(raw);
  } catch {
    return fallback;
  }
}

export function writeJson(key, value) {
  try {
    localStorage.setItem(key, JSON.stringify(value));
    return true;
  } catch {
    return false;
  }
}

export function readFlag(key, fallback = false) {
  try {
    const raw = localStorage.getItem(key);
    if (raw == null) return fallback;
    return raw === '1';
  } catch {
    return fallback;
  }
}

export function writeFlag(key, value) {
  try {
    localStorage.setItem(key, value ? '1' : '0');
    return true;
  } catch {
    return false;
  }
}
