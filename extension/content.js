// Heartbeat from the visible tab every 5 seconds.
// Idle = no mouse/keyboard for 3 minutes AND no video playing.
let lastInteraction = Date.now();
for (const ev of ["mousemove", "keydown", "click", "scroll", "touchstart"]) {
  window.addEventListener(ev, () => { lastInteraction = Date.now(); }, { passive: true });
}

function videoPlaying() {
  return [...document.querySelectorAll("video")].some(v => !v.paused && !v.ended);
}

let timer = null;

function stopHeartbeat() {
  if (timer !== null) {
    clearInterval(timer);
    timer = null;
  }
}

function heartbeat() {
  if (document.visibilityState !== "visible" || !document.hasFocus()) return;
  if (typeof chrome === "undefined" || !chrome.runtime || !chrome.runtime.id) {
    stopHeartbeat();
    return;
  }
  const idle = (Date.now() - lastInteraction > 180000) && !videoPlaying();
  try {
    const res = chrome.runtime.sendMessage({
      type: "heartbeat",
      url: location.href,
      title: document.title,
      idle: idle,
      ts: Date.now() / 1000
    });
    if (res && typeof res.catch === "function") {
      res.catch(() => {});
    }
  } catch {
    // Extension was reloaded or disabled while this tab stayed open.
    stopHeartbeat();
  }
}

window.addEventListener("focus", heartbeat, { passive: true });
heartbeat();
timer = setInterval(heartbeat, 5000);
