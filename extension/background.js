// Standalone MV3 Service Worker: tracks usage locally in chrome.storage.local.
// Zero Python required. Optional cloud sync runs ONLY when explicitly enabled by admin.
import { getConfig, recordHeartbeat, syncNow, localISO } from "./lib/storage.js";

const SYNC_ALARM = "chrome-time-sync";
let lastIntervalCheckMs = 0;

function ensureAlarms() {
  chrome.alarms.create(SYNC_ALARM, { periodInMinutes: 1 });
}

chrome.runtime.onInstalled.addListener(() => {
  ensureAlarms();
});

chrome.runtime.onStartup.addListener(() => {
  ensureAlarms();
});

ensureAlarms();

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (!msg || typeof msg !== "object") return;
  if (msg.type === "heartbeat") {
    recordHeartbeat(msg)
      .then(async (res) => {
        if (res && res.limit_hit && sender.tab && typeof sender.tab.id === "number") {
          const tabId = sender.tab.id;
          if (res.limit_action === "block") {
            const url = chrome.runtime.getURL("blocked.html");
            chrome.tabs.update(tabId, { url }).catch(() => {});
          } else {
            chrome.tabs.remove(tabId).catch(() => {});
          }
        }
        sendResponse({ ok: true, ...res });
      })
      .catch(() => sendResponse({ ok: false }));
    return true;
  }
  if (msg.type === "sync-now") {
    syncNow()
      .then(res => sendResponse(res))
      .catch(err => sendResponse({ ok: false, error: String(err) }));
    return true;
  }
});

chrome.alarms.onAlarm.addListener(async (alarm) => {
  if (alarm.name !== SYNC_ALARM) return;
  const cfg = await getConfig();
  const sc = cfg.sync || {};
  if (!sc.enabled || !(sc.endpoint_url || "").trim()) return;

  const now = new Date();
  const nowMs = now.getTime();
  const intervalMs = Math.max(5, Number(sc.interval_minutes || 15)) * 60 * 1000;
  const dailyTime = String(sc.daily_sync_time || "").trim();
  const hhmm = `${String(now.getHours()).padStart(2, "0")}:${String(now.getMinutes()).padStart(2, "0")}`;
  const today = localISO(now);

  const dueDaily = Boolean(dailyTime) && sc.last_sync_day !== today && hhmm >= dailyTime;
  const dueInterval = (nowMs - lastIntervalCheckMs) >= intervalMs;

  if (dueDaily || dueInterval) {
    lastIntervalCheckMs = nowMs;
    await syncNow();
  }
});
