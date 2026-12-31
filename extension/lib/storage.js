// Local storage, PBKDF2 admin password crypto, timeline aggregation, and optional cloud sync.
import { DEFAULT_RULES, classify, domainOf, normalizeRules, applyManualDomainRule } from "./classifier.js";

const DAY_PREFIX = "day:";
const KEY_RULES = "rules";
const KEY_CONFIG = "config";
const KEY_PREV = "last_heartbeat";
const KEY_ADMIN_SESSION = "admin_session_until";
const MAX_TIMELINE = 300;
const SESSION_TTL_MS = 30 * 60 * 1000;

export function localISO(d = new Date()) {
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}

export function fmtHM(tsMs) {
  const d = new Date(tsMs);
  return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
}

function defaultConfig() {
  return {
    admin_password: null,
    paused: false,
    game_limit: {
      enabled: false,
      limit_minutes: 60,
      action: "close", // "close" | "block"
    },
    sync: {
      enabled: false,
      endpoint_url: "",
      token: "",
      device_id: "chrome-" + Math.random().toString(36).slice(2, 8),
      device_name: "我的 Chrome",
      interval_minutes: 15,
      daily_sync_time: "23:55",
      last_sync_ts: null,
      last_sync_day: null,
      last_sync_status: "",
      last_sync_error: "",
    },
  };
}

function hex(bytes) {
  return [...bytes].map(b => b.toString(16).padStart(2, "0")).join("");
}

function unhex(str) {
  const arr = new Uint8Array(str.length / 2);
  for (let i = 0; i < arr.length; i++) {
    arr[i] = parseInt(str.slice(i * 2, i * 2 + 2), 16);
  }
  return arr;
}

export async function hashPassword(password, saltHex = null) {
  const salt = saltHex ? unhex(saltHex) : crypto.getRandomValues(new Uint8Array(16));
  const iterations = 120000;
  const keyMat = await crypto.subtle.importKey(
    "raw",
    new TextEncoder().encode(password),
    "PBKDF2",
    false,
    ["deriveBits"]
  );
  const bits = await crypto.subtle.deriveBits(
    { name: "PBKDF2", salt, iterations, hash: "SHA-256" },
    keyMat,
    256
  );
  return { algo: "pbkdf2_sha256", iterations, salt: hex(salt), hash: hex(new Uint8Array(bits)) };
}

export async function verifyPassword(password, record) {
  if (!password || !record || !record.salt || !record.hash) return false;
  const derived = await hashPassword(password, record.salt);
  return derived.hash === record.hash;
}

export async function getConfig() {
  const got = await chrome.storage.local.get(KEY_CONFIG);
  const def = defaultConfig();
  const raw = got[KEY_CONFIG] || {};
  return {
    admin_password: raw.admin_password || null,
    paused: Boolean(raw.paused),
    game_limit: { ...def.game_limit, ...(raw.game_limit || {}) },
    sync: { ...def.sync, ...(raw.sync || {}) },
  };
}

export async function saveConfig(cfg) {
  await chrome.storage.local.set({ [KEY_CONFIG]: cfg });
  return cfg;
}

export async function isAdminUnlocked() {
  const got = await chrome.storage.session.get(KEY_ADMIN_SESSION);
  const until = Number(got[KEY_ADMIN_SESSION] || 0);
  if (until > Date.now()) {
    return true;
  }
  return false;
}

export async function setAdminUnlocked(unlocked) {
  if (unlocked) {
    await chrome.storage.session.set({ [KEY_ADMIN_SESSION]: Date.now() + SESSION_TTL_MS });
  } else {
    await chrome.storage.session.remove(KEY_ADMIN_SESSION);
  }
}

export async function getRules() {
  const got = await chrome.storage.local.get(KEY_RULES);
  return got[KEY_RULES] ? normalizeRules(got[KEY_RULES]) : normalizeRules(DEFAULT_RULES);
}

export async function saveRules(rules) {
  const normalized = normalizeRules(rules);
  await chrome.storage.local.set({ [KEY_RULES]: normalized });
  await reclassifyAllData(normalized);
  return normalized;
}

export async function setManualDomainCategory(category, url = "", domain = "") {
  const cur = await getRules();
  const { rules: updated, target } = applyManualDomainRule(cur, category, url, domain);
  await saveRules(updated);
  return { target, category };
}

function emptyDay(iso) {
  return {
    day: iso,
    totals_seconds: {},
    pages: [],
    timeline: [],
    unknown: [],
  };
}

export async function getDaySnap(iso) {
  const key = DAY_PREFIX + iso;
  const got = await chrome.storage.local.get(key);
  return got[key] || emptyDay(iso);
}

export async function saveDaySnap(snap) {
  await chrome.storage.local.set({ [DAY_PREFIX + snap.day]: snap });
}

export async function recordHeartbeat(msg) {
  const cfg = await getConfig();
  if (cfg.paused) {
    await chrome.storage.local.remove(KEY_PREV);
    return { category: "paused" };
  }

  const rules = await getRules();
  const nowSec = Number(msg.ts || Date.now() / 1000);
  const today = localISO(new Date(nowSec * 1000));
  const got = await chrome.storage.local.get(KEY_PREV);
  const prev = got[KEY_PREV] || null;

  if (prev && !prev.idle && prev.day === today) {
    const dt = Math.min(Math.max(nowSec - prev.ts, 0), 15);
    if (dt > 0) {
      const snap = await getDaySnap(today);
      const titleShort = (prev.title || "").slice(0, 80);
      const cat = prev.category || "other";

      snap.totals_seconds = snap.totals_seconds || {};
      snap.totals_seconds[cat] = Math.round(((snap.totals_seconds[cat] || 0) + dt) * 10) / 10;

      // Update aggregated pages
      const pages = snap.pages || [];
      const idx = pages.findIndex(
        p => p.category === cat && p.url === prev.url && p.title === titleShort
      );
      if (idx >= 0) {
        pages[idx].seconds = Math.round((Number(pages[idx].seconds || 0) + dt) * 10) / 10;
      } else {
        pages.push({ category: cat, url: prev.url, domain: prev.domain, title: titleShort, seconds: Math.round(dt * 10) / 10 });
      }
      pages.sort((a, b) => (b.seconds || 0) - (a.seconds || 0));
      snap.pages = pages.slice(0, 80);

      // Update unknown list if low confidence
      if (prev.confidence === "low") {
        const unk = snap.unknown || [];
        const ui = unk.findIndex(u => u.url === prev.url && u.title === titleShort);
        if (ui >= 0) {
          unk[ui].seconds = Math.round((Number(unk[ui].seconds || 0) + dt) * 10) / 10;
        } else {
          unk.push({ url: prev.url, title: titleShort, seconds: Math.round(dt * 10) / 10 });
        }
        unk.sort((a, b) => (b.seconds || 0) - (a.seconds || 0));
        snap.unknown = unk.slice(0, 30);
      }

      // Append or merge chronological timeline
      const tl = snap.timeline || [];
      const last = tl[tl.length - 1];
      const segEnd = prev.ts + dt;
      if (
        last &&
        last.category === cat &&
        last.url === prev.url &&
        last.title === titleShort &&
        (prev.ts - Number(last.end || 0)) <= 60
      ) {
        last.end = Math.round(segEnd * 10) / 10;
        last.end_hm = fmtHM(segEnd * 1000);
        last.seconds = Math.round((Number(last.seconds || 0) + dt) * 10) / 10;
      } else {
        tl.push({
          start: Math.round(prev.ts * 10) / 10,
          end: Math.round(segEnd * 10) / 10,
          start_hm: fmtHM(prev.ts * 1000),
          end_hm: fmtHM(segEnd * 1000),
          category: cat,
          url: prev.url,
          domain: prev.domain,
          title: titleShort,
          seconds: Math.round(dt * 10) / 10,
        });
        if (tl.length > MAX_TIMELINE) {
          tl.splice(0, tl.length - MAX_TIMELINE);
        }
      }
      snap.timeline = tl;
      await saveDaySnap(snap);
    }
  }

  const url = String(msg.url || "");
  const title = String(msg.title || "");
  const res = classify(url, title, rules);
  const nextPrev = {
    ts: nowSec,
    day: today,
    idle: Boolean(msg.idle),
    url,
    domain: domainOf(url),
    title,
    category: res.category,
    confidence: res.confidence,
  };
  await chrome.storage.local.set({ [KEY_PREV]: nextPrev });
  let limit_hit = false;
  if (res.category === "game" && cfg.game_limit?.enabled) {
    const limitSec = Math.max(1, Number(cfg.game_limit.limit_minutes || 60)) * 60;
    const snap = await getDaySnap(today);
    const usedSec = Number((snap.totals_seconds || {}).game || 0);
    if (usedSec >= limitSec) {
      limit_hit = true;
    }
  }
  return { ...res, limit_hit, limit_action: cfg.game_limit?.action || "close" };
}

export async function reclassifyAllData(rulesInput = null) {
  const rules = rulesInput || await getRules();
  const all = await chrome.storage.local.get(null);
  const updates = {};
  let count = 0;

  for (const [k, snap] of Object.entries(all)) {
    if (!k.startsWith(DAY_PREFIX) || !snap || typeof snap !== "object") continue;
    const totals = {};
    const pageMap = new Map();
    const unkMap = new Map();

    for (const pg of snap.pages || []) {
      const url = pg.url || "";
      const title = pg.title || "";
      const domain = pg.domain || domainOf(url);
      const sec = Number(pg.seconds || 0);
      const res = classify(url, title, rules);
      totals[res.category] = (totals[res.category] || 0) + sec;

      const pkey = `${res.category}\t${url}\t${domain}\t${title}`;
      pageMap.set(pkey, (pageMap.get(pkey) || 0) + sec);

      if (res.confidence === "low") {
        const ukey = `${url}\t${title}`;
        unkMap.set(ukey, (unkMap.get(ukey) || 0) + sec);
      }
    }

    const pages = [...pageMap.entries()].map(([pkey, sec]) => {
      const [category, url, domain, title] = pkey.split("\t");
      return { category, url, domain, title, seconds: Math.round(sec) };
    }).sort((a, b) => b.seconds - a.seconds).slice(0, 80);

    const unknown = [...unkMap.entries()].map(([ukey, sec]) => {
      const [url, title] = ukey.split("\t");
      return { url, title, seconds: Math.round(sec) };
    }).sort((a, b) => b.seconds - a.seconds).slice(0, 30);

    const timeline = (snap.timeline || []).map(seg => {
      const res = classify(seg.url || "", seg.title || "", rules);
      return { ...seg, category: res.category };
    });

    const totalsRounded = {};
    for (const [c, v] of Object.entries(totals)) totalsRounded[c] = Math.round(v);

    updates[k] = {
      day: snap.day || k.slice(DAY_PREFIX.length),
      totals_seconds: totalsRounded,
      pages,
      timeline: timeline.slice(-MAX_TIMELINE),
      unknown,
    };
    count++;
  }

  if (Object.keys(updates).length) {
    await chrome.storage.local.set(updates);
  }
  return count;
}

export async function aggregateRange(startISO, endISO) {
  let s = new Date(startISO + "T00:00:00");
  let e = new Date(endISO + "T00:00:00");
  if (s > e) [s, e] = [e, s];

  const dayKeys = [];
  const dayISOs = [];
  const cur = new Date(s);
  let guard = 0;
  while (cur <= e && guard < 366) {
    const iso = localISO(cur);
    dayISOs.push(iso);
    dayKeys.push(DAY_PREFIX + iso);
    cur.setDate(cur.getDate() + 1);
    guard++;
  }

  const raw = await chrome.storage.local.get(dayKeys);
  const totalsR = {};
  const pageMap = new Map();
  const unkMap = new Map();
  const timelineR = [];
  const days = [];

  for (const iso of dayISOs) {
    const snap = raw[DAY_PREFIX + iso];
    const dayTotals = {};
    if (snap) {
      for (const [c, sec] of Object.entries(snap.totals_seconds || {})) {
        const val = Number(sec || 0);
        totalsR[c] = (totalsR[c] || 0) + val;
        dayTotals[c] = Math.round(val);
      }
      for (const pg of snap.pages || []) {
        const pkey = `${pg.category}\t${pg.url || ""}\t${pg.domain || ""}\t${pg.title || ""}`;
        pageMap.set(pkey, (pageMap.get(pkey) || 0) + Number(pg.seconds || 0));
      }
      for (const u of snap.unknown || []) {
        const ukey = `${u.url || ""}\t${u.title || ""}`;
        unkMap.set(ukey, (unkMap.get(ukey) || 0) + Number(u.seconds || 0));
      }
      for (const seg of snap.timeline || []) {
        timelineR.push({ ...seg, day: iso });
      }
    }
    days.push({ day: iso, totals_seconds: dayTotals });
  }

  timelineR.sort((a, b) => Number(a.start || 0) - Number(b.start || 0));

  const totalsRounded = {};
  for (const [c, v] of Object.entries(totalsR)) totalsRounded[c] = Math.round(v);

  return {
    start: dayISOs[0],
    end: dayISOs[dayISOs.length - 1],
    days,
    totals_seconds: totalsRounded,
    pages: [...pageMap.entries()].map(([pkey, sec]) => {
      const [category, url, domain, title] = pkey.split("\t");
      return { category, url, domain, title, seconds: Math.round(sec) };
    }).sort((a, b) => b.seconds - a.seconds).slice(0, 80),
    timeline: timelineR.slice(-MAX_TIMELINE),
    unknown: [...unkMap.entries()].map(([ukey, sec]) => {
      const [url, title] = ukey.split("\t");
      return { url, title, seconds: Math.round(sec) };
    }).sort((a, b) => b.seconds - a.seconds).slice(0, 30),
  };
}

export async function deleteDayData(dayISO) {
  await chrome.storage.local.remove(DAY_PREFIX + dayISO);
  if (dayISO === localISO()) {
    await chrome.storage.local.remove(KEY_PREV);
  }
}

export async function clearAllData() {
  const all = await chrome.storage.local.get(null);
  const toRemove = Object.keys(all).filter(k => k.startsWith(DAY_PREFIX));
  toRemove.push(KEY_PREV);
  await chrome.storage.local.remove(toRemove);
  return toRemove.length;
}

export async function exportAllDataJSON() {
  const all = await chrome.storage.local.get(null);
  const days = {};
  for (const [k, v] of Object.entries(all)) {
    if (k.startsWith(DAY_PREFIX)) days[k] = v;
  }
  return {
    version: "1.0.0",
    exported_at: new Date().toISOString(),
    rules: all[KEY_RULES] || DEFAULT_RULES,
    days,
  };
}

export async function importAllDataJSON(payload) {
  if (!payload || typeof payload !== "object") {
    throw new Error("备份文件格式无效");
  }
  const updates = {};
  let dayCount = 0;

  // Support importing a single legacy daily file (summary-YYYY-MM-DD.json) directly
  if (typeof payload.day === "string" && /^\d{4}-\d{2}-\d{2}$/.test(payload.day) && (payload.pages || payload.totals_seconds)) {
    updates[DAY_PREFIX + payload.day] = payload;
    dayCount = 1;
  } else if (payload.days && typeof payload.days === "object") {
    for (const [k, v] of Object.entries(payload.days)) {
      if (k.startsWith(DAY_PREFIX) && v && typeof v === "object") {
        updates[k] = v;
        dayCount++;
      }
    }
  } else {
    throw new Error("备份文件格式无效");
  }

  if (payload.rules && typeof payload.rules === "object") {
    updates[KEY_RULES] = normalizeRules(payload.rules);
  }
  if (!dayCount && !updates[KEY_RULES]) {
    throw new Error("备份文件中没有可导入的数据");
  }
  await chrome.storage.local.set(updates);
  return { dayCount };
}

export async function syncNow() {
  const cfg = await getConfig();
  const sc = cfg.sync || {};
  const endpoint = (sc.endpoint_url || "").trim();
  if (!endpoint) return { ok: false, error: "未配置同步服务器地址" };
  if (!endpoint.startsWith("http://") && !endpoint.startsWith("https://")) {
    return { ok: false, error: "同步地址必须以 http:// 或 https:// 开头" };
  }

  const today = localISO();
  const snap = await getDaySnap(today);
  const payload = {
    device_id: sc.device_id || "chrome-1",
    device_name: sc.device_name || sc.device_id || "我的 Chrome",
    day: today,
    synced_at: new Date().toISOString().slice(0, 19),
    paused: Boolean(cfg.paused),
    summary: snap,
  };
  const headers = { "Content-Type": "application/json; charset=utf-8" };
  if ((sc.token || "").trim()) {
    headers["Authorization"] = `Bearer ${sc.token.trim()}`;
  }

  let ok = false;
  let error = "";
  try {
    const res = await fetch(endpoint, { method: "POST", headers, body: JSON.stringify(payload) });
    if (res.ok) ok = true;
    else error = `HTTP ${res.status}`;
  } catch (e) {
    error = String(e && e.message ? e.message : e).slice(0, 120);
  }

  const ts = new Date().toLocaleString("zh-CN", { hour12: false });
  cfg.sync.last_sync_ts = ts;
  cfg.sync.last_sync_status = ok ? "ok" : "error";
  cfg.sync.last_sync_error = ok ? "" : error;
  if (ok) cfg.sync.last_sync_day = today;
  await saveConfig(cfg);
  return { ok, error, last_sync_ts: ts };
}
