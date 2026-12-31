import { CATEGORIES, CATEGORY_COLORS, domainOf } from "./lib/classifier.js";
import {
  localISO, aggregateRange, getConfig, saveConfig, getRules, saveRules,
  setManualDomainCategory, hashPassword, verifyPassword,
  isAdminUnlocked, setAdminUnlocked, deleteDayData, clearAllData, syncNow,
  exportAllDataJSON, importAllDataJSON,
} from "./lib/storage.js";
import { DICT, getLang, setLang, fmtDurationLang, fmtShortLang } from "./lib/i18n.js";

const params = new URLSearchParams(location.search);
let startISO = params.get("start") || localISO();
let endISO = params.get("end") || localISO();
let activeCat = "all";
let activeView = "duration";
let tlNewestFirst = true;
let currentLang = "zh";
let lastSnap = null;
let cfg = null;

function tr() {
  return DICT[currentLang] || DICT.zh;
}

function esc(str) {
  return String(str || "").replace(/[&<>"']/g, s => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[s]));
}

function applyStaticLabels() {
  const t = tr();
  document.documentElement.lang = currentLang === "en" ? "en" : "zh-CN";
  document.title = `${t.brand} · ${t.fullReport}`;
  document.getElementById("lang-toggle").textContent = t.langToggle;
  document.getElementById("open-admin").textContent = t.adminSettings;

  const h1 = document.querySelector(".brand h1");
  const pill = document.getElementById("hdr-status");
  if (h1 && pill) {
    h1.childNodes[0].textContent = t.reportTitle + " ";
  }

  const qMap = { 1: t.today, yesterday: t.yesterday, 7: t.last7, 30: t.last30 };
  document.querySelectorAll(".quick-btn").forEach(b => {
    b.textContent = qMap[b.dataset.range] || b.textContent;
  });
  document.querySelector(".date-form span").textContent = t.to;
  document.getElementById("btn-apply-date").textContent = t.view;

  document.querySelector("#analytics-grid .card-title").textContent = t.catBreakdown;
  document.querySelector(".donut-center span").textContent = t.total;
  document.querySelector("#trend-card .card-title").textContent = t.dailyTrend;

  document.querySelector("#wrap-duration").closest(".card").querySelector(".card-title").textContent = t.pageDetails;
  document.getElementById("detail-sub").textContent = activeView === "time" ? t.detailSubTime : t.detailSubDur;
  document.querySelectorAll(".v-btn").forEach(b => {
    b.textContent = b.dataset.view === "time" ? t.byTimeOrder : t.byDuration;
  });
  document.getElementById("tl-order").textContent = tlNewestFirst ? t.newestFirst : t.oldestFirst;
  document.querySelectorAll(".pill").forEach(b => {
    b.textContent = b.dataset.f === "all" ? t.all : (t.catShort[b.dataset.f] || b.dataset.f);
  });
  document.getElementById("q").placeholder = t.searchPlaceholder;

  // Table headers
  const dThs = document.querySelectorAll("#wrap-duration th");
  if (dThs.length === 3) { dThs[0].textContent = t.colCategory; dThs[1].textContent = t.colPage; dThs[2].textContent = t.colDuration; }
  const tThs = document.querySelectorAll("#wrap-time th");
  if (tThs.length === 4) { tThs[0].textContent = t.colTimeRange; tThs[1].textContent = t.colCategory; tThs[2].textContent = t.colPage; tThs[3].textContent = t.colElapsed; }

  document.querySelector("#daily-card .card-title").textContent = t.dailyDetails;
  const dyThs = document.querySelectorAll("#daily-card th");
  if (dyThs.length === 9) {
    dyThs[0].textContent = t.colDate;
    dyThs[1].textContent = t.cat.study;
    dyThs[2].textContent = t.cat.work;
    dyThs[3].textContent = t.cat.game;
    dyThs[4].textContent = t.cat.video;
    dyThs[5].textContent = t.cat.social;
    dyThs[6].textContent = t.cat.system;
    dyThs[7].textContent = t.cat.other;
    dyThs[8].textContent = t.colTotal;
  }

  document.querySelector("#unknown-card .card-title").textContent = t.unknownTitle;
  document.querySelector("#unknown-card .card-sub").textContent = t.unknownSub;

  // Modal static labels
  document.getElementById("modal-title").textContent = t.modalTitle;
  const tabMap = { ctrl: t.tabCtrl, sync: t.tabSync, rules: t.tabRules, data: t.tabData };
  document.querySelectorAll(".m-tab").forEach(b => { b.textContent = tabMap[b.dataset.tab] || b.textContent; });
  document.getElementById("btn-logout").textContent = t.lockLogout;
  document.getElementById("btn-change-pw").textContent = t.changePwd;
  document.getElementById("btn-save-sync").textContent = t.saveSync;
  document.getElementById("btn-sync-now").textContent = t.syncNow;
  document.getElementById("btn-save-rules").textContent = t.saveRules;
  document.getElementById("lbl-backup").textContent = t.backupLabel;
  document.getElementById("btn-export-json").textContent = t.exportJsonBtn;
  document.getElementById("btn-export-csv").textContent = t.exportCsvBtn;
  document.getElementById("btn-import-json").textContent = t.importJsonBtn;
  document.getElementById("lbl-del-day").textContent = t.delDayLabel;
  document.getElementById("lbl-del-all-hint").textContent = t.delAllHint;
  document.getElementById("btn-del-day").textContent = t.delDayBtn;
  document.getElementById("btn-del-all").textContent = t.delAllBtn;
}

function updateHeaderStatus() {
  const t = tr();
  const el = document.getElementById("hdr-status");
  if (cfg.paused) {
    el.textContent = t.modePaused;
    el.className = "hdr-pill paused";
  } else if (cfg.sync?.enabled && cfg.sync?.endpoint_url) {
    el.textContent = t.modeSyncShort;
    el.className = "hdr-pill sync";
  } else {
    el.textContent = t.modeLocalShort;
    el.className = "hdr-pill running";
  }
  const cs = document.getElementById("ctrl-state");
  if (cs) cs.textContent = cfg.paused ? t.statePaused : t.stateRunning;
  const bp = document.getElementById("btn-toggle-pause");
  if (bp) bp.textContent = cfg.paused ? t.resumeBtn : t.pauseBtn;
}

function renderKPIs(snap) {
  const t = tr();
  const tot = snap.totals_seconds || {};
  const rawTotal = CATEGORIES.reduce((s, c) => s + (tot[c] || 0), 0);
  const denom = rawTotal || 1;
  let html = `<div class="kpi">
    <div class="kpi-label">${t.totalUsage}</div>
    <div class="kpi-val">${fmtDurationLang(rawTotal, currentLang)}</div>
    <div class="kpi-sub">${t.daysStats(snap.days.length, snap.pages.length)}</div>
  </div>`;
  for (const c of CATEGORIES) {
    const sec = tot[c] || 0;
    const pct = rawTotal ? Math.round((sec / denom) * 100) : 0;
    html += `<div class="kpi">
      <div class="kpi-label"><i class="dot dot-${c}"></i>${t.cat[c]}</div>
      <div class="kpi-val">${fmtDurationLang(sec, currentLang)}</div>
      <div class="kpi-sub">${t.share} ${pct}%</div>
      <div class="bar-track"><div class="bar-fill bar-${c}" style="width:${pct}%"></div></div>
    </div>`;
  }
  document.getElementById("kpi-grid").innerHTML = html;
}

function renderDonut(snap) {
  const t = tr();
  const tot = snap.totals_seconds || {};
  const rawTotal = CATEGORIES.reduce((s, c) => s + (tot[c] || 0), 0);
  document.getElementById("donut-total").textContent = rawTotal ? fmtShortLang(rawTotal, currentLang) : (currentLang === "en" ? "0s" : "0秒");
  const g = document.getElementById("donut-arcs");
  g.innerHTML = "";
  const r = 52;
  const circ = 2 * Math.PI * r;
  const nz = CATEGORIES.filter(c => (tot[c] || 0) > 0);
  const gap = nz.length > 1 ? 5 : 0;
  let offset = 0;
  for (const c of nz) {
    const len = ((tot[c] || 0) / rawTotal) * circ;
    const draw = Math.max(2, len - gap);
    const circle = document.createElementNS("http://www.w3.org/2000/svg", "circle");
    circle.setAttribute("cx", "70");
    circle.setAttribute("cy", "70");
    circle.setAttribute("r", String(r));
    circle.setAttribute("fill", "none");
    circle.setAttribute("stroke", CATEGORY_COLORS[c]);
    circle.setAttribute("stroke-width", "16");
    circle.setAttribute("stroke-linecap", nz.length > 1 ? "round" : "butt");
    circle.setAttribute("stroke-dasharray", `${draw} ${circ - draw}`);
    circle.setAttribute("stroke-dashoffset", String(-(offset + gap / 2)));
    g.appendChild(circle);
    offset += len;
  }
  const denom = rawTotal || 1;
  document.getElementById("donut-legend").innerHTML = CATEGORIES.map(c => {
    const sec = tot[c] || 0;
    const pct = rawTotal ? Math.round((sec / denom) * 100) : 0;
    return `<div>
      <div class="leg-top">
        <span class="leg-name"><i class="dot dot-${c}"></i>${t.cat[c]}</span>
        <span class="leg-val">${fmtDurationLang(sec, currentLang)} <em>${pct}%</em></span>
      </div>
      <div class="bar-track"><div class="bar-fill bar-${c}" style="width:${pct}%"></div></div>
    </div>`;
  }).join("");
}

function renderTrendAndDaily(snap) {
  const t = tr();
  const multi = snap.days.length > 1;
  document.getElementById("trend-card").hidden = !multi;
  document.getElementById("daily-card").hidden = !multi;
  document.getElementById("analytics-grid").className = multi ? "analytics-grid" : "analytics-grid single";
  if (!multi) return;

  const maxDay = Math.max(...snap.days.map(d => CATEGORIES.reduce((s, c) => s + (d.totals_seconds[c] || 0), 0)), 1);
  document.getElementById("trend-bars").innerHTML = snap.days.map(d => {
    const dt = d.totals_seconds;
    const sum = CATEGORIES.reduce((s, c) => s + (dt[c] || 0), 0);
    const tip = `${d.day} ${t.total} ${fmtDurationLang(sum, currentLang)} | ` + CATEGORIES.map(c => `${t.catShort[c]} ${fmtDurationLang(dt[c] || 0, currentLang)}`).join(" | ");
    return `<div class="col" title="${esc(tip)}">
      <div class="stack">
        ${["other", "system", "social", "video", "game", "work", "study"].map(c => `<div class="seg seg-${c}" style="height:${((dt[c] || 0) / maxDay * 100).toFixed(1)}%"></div>`).join("")}
      </div>
      <span class="col-label">${d.day.slice(5)}</span>
    </div>`;
  }).join("");

  document.getElementById("rows-daily").innerHTML = [...snap.days].reverse().map(d => {
    const dt = d.totals_seconds;
    const sum = CATEGORIES.reduce((s, c) => s + (dt[c] || 0), 0);
    return `<tr>
      <td class="mono">${d.day}</td>
      <td class="num study-txt">${fmtDurationLang(dt.study || 0, currentLang)}</td>
      <td class="num work-txt">${fmtDurationLang(dt.work || 0, currentLang)}</td>
      <td class="num game-txt">${fmtDurationLang(dt.game || 0, currentLang)}</td>
      <td class="num video-txt">${fmtDurationLang(dt.video || 0, currentLang)}</td>
      <td class="num social-txt">${fmtDurationLang(dt.social || 0, currentLang)}</td>
      <td class="num system-txt">${fmtDurationLang(dt.system || 0, currentLang)}</td>
      <td class="num other-txt">${fmtDurationLang(dt.other || 0, currentLang)}</td>
      <td class="num"><b>${fmtDurationLang(sum, currentLang)}</b></td>
    </tr>`;
  }).join("");
}

function renderTables(snap) {
  const t = tr();
  const kw = (document.getElementById("q").value || "").trim().toLowerCase();
  const pages = (snap.pages || []).filter(p =>
    (activeCat === "all" || p.category === activeCat) &&
    (!kw || `${p.title} ${p.domain}`.toLowerCase().includes(kw))
  );
  const maxSec = Math.max(...pages.map(p => p.seconds || 0), 1);

  document.getElementById("rows-duration").innerHTML = pages.length ? pages.map(p => {
    const isLink = (p.url || "").startsWith("http://") || (p.url || "").startsWith("https://");
    const titleHtml = isLink
      ? `<a class="item-link" href="${esc(p.url)}" target="_blank" rel="noopener">${esc(p.title || p.url)}</a>`
      : `<span class="item-title">${esc(p.title || p.domain)}</span>`;
    const opts = CATEGORIES.map(c => `<option value="${c}"${c === p.category ? " selected" : ""}>${t.catShort[c]}</option>`).join("");
    return `<tr>
      <td><select class="cat-select cat-sel-${p.category}" data-url="${esc(p.url)}" data-domain="${esc(p.domain)}" data-prev="${p.category}">${opts}</select></td>
      <td><div class="item-main">${titleHtml}<div class="item-domain">${esc(p.domain)}</div></div></td>
      <td class="num"><div class="dur-cell"><span>${fmtDurationLang(p.seconds, currentLang)}</span><div class="mini-track"><div class="mini-fill bar-${p.category}" style="width:${Math.max(4, Math.round(p.seconds / maxSec * 100))}%"></div></div></div></td>
    </tr>`;
  }).join("") : `<tr><td colspan="3" class="empty">${t.emptyRange}</td></tr>`;

  const multi = snap.days.length > 1;
  let tl = (snap.timeline || []).filter(s =>
    (activeCat === "all" || s.category === activeCat) &&
    (!kw || `${s.title} ${s.domain}`.toLowerCase().includes(kw))
  );
  tl.sort((a, b) => tlNewestFirst ? (b.start - a.start) : (a.start - b.start));
  document.getElementById("rows-time").innerHTML = tl.length ? tl.map(s => {
    const isLink = (s.url || "").startsWith("http://") || (s.url || "").startsWith("https://");
    const titleHtml = isLink
      ? `<a class="item-link" href="${esc(s.url)}" target="_blank" rel="noopener">${esc(s.title || s.url)}</a>`
      : `<span class="item-title">${esc(s.title || s.domain)}</span>`;
    const prefix = multi && s.day ? `${s.day.slice(5)} ` : "";
    const tlabel = `${prefix}${s.start_hm || ""}${s.end_hm && s.end_hm !== s.start_hm ? " – " + s.end_hm : ""}`;
    return `<tr>
      <td class="mono time-col">${esc(tlabel)}</td>
      <td><span class="badge badge-${s.category}"><i class="dot dot-${s.category}"></i>${t.catShort[s.category] || t.catShort.other}</span></td>
      <td><div class="item-main">${titleHtml}<div class="item-domain">${esc(s.domain)}</div></div></td>
      <td class="num"><b>${fmtDurationLang(s.seconds, currentLang)}</b></td>
    </tr>`;
  }).join("") : `<tr><td colspan="4" class="empty">${t.emptyTimeline}</td></tr>`;

  const unk = snap.unknown || [];
  document.getElementById("unknown-card").hidden = !unk.length;
  document.getElementById("rows-unknown").innerHTML = unk.map(u => {
    const dom = domainOf(u.url) || u.url;
    const btns = ["study", "work", "game", "video", "social", "system"].map(c =>
      `<button type="button" class="quick-cat qc-${c}" data-cat="${c}" data-url="${esc(u.url)}" data-domain="${esc(dom)}">${t.catShort[c]}</button>`
    ).join("");
    return `<tr>
      <td><div class="item-main"><span class="item-title">${esc(u.title || u.url)}</span><div class="item-domain">${esc(u.url)}</div></div></td>
      <td style="width:360px"><div class="qc-group">${btns}</div></td>
      <td class="num" style="width:92px">${fmtDurationLang(u.seconds, currentLang)}</td>
    </tr>`;
  }).join("");

  document.querySelectorAll(".cat-select").forEach(sel => {
    sel.addEventListener("change", () => handleManualClassify(sel.value, sel.dataset.url, sel.dataset.domain, sel));
  });
  document.querySelectorAll(".quick-cat").forEach(btn => {
    btn.addEventListener("click", () => handleManualClassify(btn.dataset.cat, btn.dataset.url, btn.dataset.domain, null));
  });
}

async function handleManualClassify(cat, url, domain, revertEl) {
  const unlocked = await isAdminUnlocked();
  if (!unlocked) {
    if (revertEl?.dataset.prev) revertEl.value = revertEl.dataset.prev;
    await openAdminModal();
    showMsg(currentLang === "en" ? "Please unlock with admin password first." : "请先输入管理员密码解锁，再手动修改分类", false);
    return;
  }
  try {
    await setManualDomainCategory(cat, url, domain);
    await reload();
  } catch (e) {
    if (revertEl?.dataset.prev) revertEl.value = revertEl.dataset.prev;
    alert(e.message);
  }
}

function renderAll() {
  if (!lastSnap || !cfg) return;
  const t = tr();
  applyStaticLabels();
  document.getElementById("date-heading").textContent =
    lastSnap.start === lastSnap.end ? lastSnap.start : `${lastSnap.start} ${t.to} ${lastSnap.end}`;
  updateHeaderStatus();
  renderKPIs(lastSnap);
  renderDonut(lastSnap);
  renderTrendAndDaily(lastSnap);
  renderTables(lastSnap);
}

async function reload() {
  cfg = await getConfig();
  lastSnap = await aggregateRange(startISO, endISO);
  document.getElementById("in-start").value = lastSnap.start;
  document.getElementById("in-end").value = lastSnap.end;
  document.getElementById("del-day").value = localISO();
  renderAll();
}

// Language switch
document.getElementById("lang-toggle").addEventListener("click", async () => {
  currentLang = await setLang(currentLang === "zh" ? "en" : "zh");
  renderAll();
});

// Date controls
document.querySelectorAll(".quick-btn").forEach(btn => btn.addEventListener("click", () => {
  document.querySelectorAll(".quick-btn").forEach(b => b.classList.toggle("active", b === btn));
  const now = new Date();
  const r = btn.dataset.range;
  if (r === "yesterday") {
    const y = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1);
    startISO = endISO = localISO(y);
  } else {
    const days = Number(r);
    const s = new Date(now.getFullYear(), now.getMonth(), now.getDate() - (days - 1));
    startISO = localISO(s);
    endISO = localISO(now);
  }
  reload();
}));

document.getElementById("btn-apply-date").addEventListener("click", () => {
  startISO = document.getElementById("in-start").value || localISO();
  endISO = document.getElementById("in-end").value || localISO();
  document.querySelectorAll(".quick-btn").forEach(b => b.classList.remove("active"));
  reload();
});

// View & filter controls
document.querySelectorAll(".v-btn").forEach(btn => btn.addEventListener("click", () => {
  const t = tr();
  activeView = btn.dataset.view;
  const isTime = activeView === "time";
  document.querySelectorAll(".v-btn").forEach(b => b.classList.toggle("active", b === btn));
  document.getElementById("wrap-duration").hidden = isTime;
  document.getElementById("wrap-time").hidden = !isTime;
  document.getElementById("tl-order").hidden = !isTime;
  document.getElementById("detail-sub").textContent = isTime ? t.detailSubTime : t.detailSubDur;
}));

document.getElementById("tl-order").addEventListener("click", () => {
  tlNewestFirst = !tlNewestFirst;
  document.getElementById("tl-order").textContent = tlNewestFirst ? tr().newestFirst : tr().oldestFirst;
  if (lastSnap) renderTables(lastSnap);
});

document.querySelectorAll(".pill").forEach(btn => btn.addEventListener("click", () => {
  activeCat = btn.dataset.f;
  document.querySelectorAll(".pill").forEach(p => p.classList.toggle("active", p === btn));
  if (lastSnap) renderTables(lastSnap);
}));

document.getElementById("q").addEventListener("input", () => {
  if (lastSnap) renderTables(lastSnap);
});

// Admin Modal
const backdrop = document.getElementById("admin-backdrop");
const authBox = document.getElementById("admin-auth");
const panelBox = document.getElementById("admin-panel");
const msgBox = document.getElementById("admin-msg");

function showMsg(text, ok) {
  msgBox.textContent = text;
  msgBox.className = "msg " + (ok ? "ok" : "err");
  msgBox.hidden = false;
}

async function openAdminModal() {
  const t = tr();
  backdrop.hidden = false;
  msgBox.hidden = true;
  cfg = await getConfig();
  updateHeaderStatus();
  const unlocked = await isAdminUnlocked();
  if (unlocked && cfg.admin_password) {
    authBox.hidden = true;
    panelBox.hidden = false;
    await fillAdminForms();
  } else {
    panelBox.hidden = true;
    authBox.hidden = false;
    document.getElementById("auth-pwd").value = "";
    document.getElementById("auth-pwd2").value = "";
    if (!cfg.admin_password) {
      document.getElementById("auth-hint").textContent = t.authSetupHint;
      document.getElementById("auth-pwd2-wrap").hidden = false;
      document.getElementById("auth-submit").textContent = t.setupUnlock;
    } else {
      document.getElementById("auth-hint").textContent = t.authLoginHint;
      document.getElementById("auth-pwd2-wrap").hidden = true;
      document.getElementById("auth-submit").textContent = t.unlock;
    }
  }
}

async function fillAdminForms() {
  const gl = cfg.game_limit || {};
  document.getElementById("gl-enabled").checked = Boolean(gl.enabled);
  document.getElementById("gl-minutes").value = gl.limit_minutes || 60;
  document.getElementById("gl-action").value = gl.action === "block" ? "block" : "close";
  const sc = cfg.sync || {};
  document.getElementById("sync-enabled").checked = Boolean(sc.enabled);
  document.getElementById("sync-url").value = sc.endpoint_url || "";
  document.getElementById("sync-dev-id").value = sc.device_id || "";
  document.getElementById("sync-dev-name").value = sc.device_name || "";
  document.getElementById("sync-token").value = sc.token || "";
  document.getElementById("sync-interval").value = sc.interval_minutes || 15;
  document.getElementById("sync-daily-time").value = sc.daily_sync_time || "23:55";
  const box = document.getElementById("sync-status-box");
  if (sc.last_sync_ts) {
    box.textContent = (currentLang === "en" ? "Last sync: " : "上次同步：") + sc.last_sync_ts + " · " + (sc.last_sync_status === "ok" ? (currentLang === "en" ? "OK" : "成功") : (sc.last_sync_error || "Error"));
  } else {
    box.textContent = currentLang === "en" ? "Local only. Enable sync to upload daily summaries to your server." : "当前为纯本地模式，开启后可定时同步到自建 admin_server.py 或云端接口。";
  }
  const rules = await getRules();
  document.getElementById("r-study-domains").value = (rules.study_domains || []).join("\n");
  document.getElementById("r-work-domains").value = (rules.work_domains || []).join("\n");
  document.getElementById("r-study-kw").value = (rules.study_title_keywords || []).join("\n");
  document.getElementById("r-work-kw").value = (rules.work_title_keywords || []).join("\n");
  document.getElementById("r-game-domains").value = (rules.game_domains || []).join("\n");
  document.getElementById("r-game-kw").value = (rules.game_title_keywords || []).join("\n");
  document.getElementById("r-video-domains").value = (rules.video_domains || []).join("\n");
  document.getElementById("r-video-kw").value = (rules.video_title_keywords || []).join("\n");
  document.getElementById("r-social-domains").value = (rules.social_domains || []).join("\n");
  document.getElementById("r-social-kw").value = (rules.social_title_keywords || []).join("\n");
  document.getElementById("r-system-domains").value = (rules.system_domains || []).join("\n");
}

document.getElementById("open-admin").addEventListener("click", openAdminModal);
document.getElementById("close-admin").addEventListener("click", () => { backdrop.hidden = true; });
backdrop.addEventListener("click", (e) => { if (e.target === backdrop) backdrop.hidden = true; });
document.querySelectorAll(".m-tab").forEach(btn => btn.addEventListener("click", () => {
  msgBox.hidden = true;
  document.querySelectorAll(".m-tab").forEach(b => b.classList.toggle("active", b === btn));
  document.querySelectorAll(".tab-pane").forEach(p => p.hidden = p.id !== "pane-" + btn.dataset.tab);
}));

document.getElementById("auth-submit").addEventListener("click", async () => {
  const pwd = document.getElementById("auth-pwd").value;
  if (!cfg.admin_password) {
    const pwd2 = document.getElementById("auth-pwd2").value;
    if (pwd.length < 4) return showMsg(currentLang === "en" ? "Password must be at least 4 characters." : "密码至少 4 位", false);
    if (pwd !== pwd2) return showMsg(currentLang === "en" ? "Passwords do not match." : "两次输入的密码不一致", false);
    cfg.admin_password = await hashPassword(pwd);
    await saveConfig(cfg);
    await setAdminUnlocked(true);
    await openAdminModal();
    showMsg(currentLang === "en" ? "Admin password set and unlocked." : "管理员密码已设置并解锁", true);
  } else {
    const ok = await verifyPassword(pwd, cfg.admin_password);
    if (!ok) return showMsg(currentLang === "en" ? "Incorrect password." : "管理员密码错误", false);
    await setAdminUnlocked(true);
    await openAdminModal();
  }
});

document.getElementById("btn-toggle-pause").addEventListener("click", async () => {
  cfg.paused = !cfg.paused;
  await saveConfig(cfg);
  updateHeaderStatus();
  showMsg(cfg.paused ? (currentLang === "en" ? "Tracking paused." : "已暂停统计") : (currentLang === "en" ? "Tracking resumed." : "已恢复统计"), true);
});

document.getElementById("btn-save-gl").addEventListener("click", async () => {
  cfg.game_limit = {
    enabled: document.getElementById("gl-enabled").checked,
    limit_minutes: Math.max(1, Math.min(720, Number(document.getElementById("gl-minutes").value) || 60)),
    action: document.getElementById("gl-action").value === "block" ? "block" : "close",
  };
  await saveConfig(cfg);
  showMsg(
    cfg.game_limit.enabled
      ? (currentLang === "en" ? `Game limit enabled: ${cfg.game_limit.limit_minutes} min/day.` : `已开启游戏限时：每天最多 ${cfg.game_limit.limit_minutes} 分钟`)
      : (currentLang === "en" ? "Game limit disabled." : "已关闭游戏限时"),
    true
  );
});

document.getElementById("btn-logout").addEventListener("click", async () => {
  await setAdminUnlocked(false);
  openAdminModal();
});

document.getElementById("btn-change-pw").addEventListener("click", async () => {
  const oldPw = document.getElementById("pw-old").value;
  const newPw = document.getElementById("pw-new").value;
  if (newPw.length < 4) return showMsg(currentLang === "en" ? "New password must be at least 4 chars." : "新密码至少 4 位", false);
  if (!(await verifyPassword(oldPw, cfg.admin_password))) return showMsg(currentLang === "en" ? "Current password is incorrect." : "原密码错误", false);
  cfg.admin_password = await hashPassword(newPw);
  await saveConfig(cfg);
  document.getElementById("pw-old").value = "";
  document.getElementById("pw-new").value = "";
  showMsg(currentLang === "en" ? "Password updated." : "管理员密码已更新", true);
});

async function ensureOriginPermission(urlStr) {
  try {
    const u = new URL(urlStr);
    const origin = `${u.protocol}//${u.host}/*`;
    const has = await chrome.permissions.contains({ origins: [origin] });
    if (has) return true;
    return await chrome.permissions.request({ origins: [origin] });
  } catch {
    return false;
  }
}

document.getElementById("btn-save-sync").addEventListener("click", async () => {
  const enabled = document.getElementById("sync-enabled").checked;
  const endpoint = document.getElementById("sync-url").value.trim();
  if (enabled && endpoint) {
    const granted = await ensureOriginPermission(endpoint);
    if (!granted) return showMsg(currentLang === "en" ? "Permission denied for that sync origin." : "未授予访问该同步服务器的权限", false);
  }
  cfg.sync = {
    ...cfg.sync,
    enabled,
    endpoint_url: endpoint,
    device_id: document.getElementById("sync-dev-id").value.trim() || cfg.sync.device_id,
    device_name: document.getElementById("sync-dev-name").value.trim() || cfg.sync.device_name,
    token: document.getElementById("sync-token").value.trim(),
    interval_minutes: Math.max(5, Number(document.getElementById("sync-interval").value) || 15),
    daily_sync_time: document.getElementById("sync-daily-time").value.trim() || "23:55",
  };
  await saveConfig(cfg);
  updateHeaderStatus();
  showMsg(currentLang === "en" ? "Sync settings saved." : "同步设置已保存", true);
});

document.getElementById("btn-sync-now").addEventListener("click", async () => {
  const endpoint = document.getElementById("sync-url").value.trim();
  if (endpoint) await ensureOriginPermission(endpoint);
  showMsg(currentLang === "en" ? "Syncing…" : "正在同步…", true);
  const res = await syncNow();
  cfg = await getConfig();
  await fillAdminForms();
  if (!res.ok) return showMsg((currentLang === "en" ? "Sync failed: " : "同步失败：") + (res.error || "Error"), false);
  showMsg((currentLang === "en" ? "Synced at " : "同步成功！时间：") + res.last_sync_ts, true);
});

const lines = id => document.getElementById(id).value.split(/\r?\n/).map(s => s.trim()).filter(Boolean);
document.getElementById("btn-save-rules").addEventListener("click", async () => {
  await saveRules({
    study_domains: lines("r-study-domains"),
    work_domains: lines("r-work-domains"),
    study_title_keywords: lines("r-study-kw"),
    work_title_keywords: lines("r-work-kw"),
    game_domains: lines("r-game-domains"),
    game_title_keywords: lines("r-game-kw"),
    video_domains: lines("r-video-domains"),
    video_title_keywords: lines("r-video-kw"),
    social_domains: lines("r-social-domains"),
    social_title_keywords: lines("r-social-kw"),
    system_domains: lines("r-system-domains"),
  });
  await reload();
  showMsg(currentLang === "en" ? "Rules saved and history reclassified." : "分类规则已保存并重算历史记录", true);
});

document.getElementById("btn-del-day").addEventListener("click", async () => {
  const day = document.getElementById("del-day").value;
  if (!day || !confirm(currentLang === "en" ? `Delete all records for ${day}?` : `确认删除 ${day} 的所有记录？`)) return;
  await deleteDayData(day);
  await reload();
  showMsg(currentLang === "en" ? `Deleted ${day}.` : `已删除 ${day} 的记录`, true);
});

document.getElementById("btn-del-all").addEventListener("click", async () => {
  if (!confirm(currentLang === "en" ? "Clear ALL local history? This cannot be undone." : "警告：确定清空全部本地历史数据吗？此操作无法撤销。")) return;
  await clearAllData();
  await reload();
  showMsg(currentLang === "en" ? "All history cleared." : "已清空全部历史数据", true);
});

function downloadBlob(content, filename, mime) {
  const blob = new Blob([content], { type: mime });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = filename;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

document.getElementById("btn-export-json").addEventListener("click", async () => {
  const data = await exportAllDataJSON();
  downloadBlob(
    JSON.stringify(data, null, 2),
    `chrome-time-backup-${localISO()}.json`,
    "application/json;charset=utf-8"
  );
  showMsg(currentLang === "en" ? "JSON backup exported." : "已导出 JSON 备份文件", true);
});

document.getElementById("btn-export-csv").addEventListener("click", () => {
  if (!lastSnap) return;
  const csvEsc = v => `"${String(v ?? "").replace(/"/g, '""')}"`;
  const rows = [["Category", "Title", "Domain", "URL", "Seconds", "Minutes"].join(",")];
  for (const p of lastSnap.pages || []) {
    rows.push([
      csvEsc(tr().cat[p.category] || p.category),
      csvEsc(p.title),
      csvEsc(p.domain),
      csvEsc(p.url),
      Math.round(p.seconds || 0),
      ((p.seconds || 0) / 60).toFixed(2),
    ].join(","));
  }
  downloadBlob(
    "\uFEFF" + rows.join("\n"),
    `chrome-time-${lastSnap.start}-to-${lastSnap.end}.csv`,
    "text/csv;charset=utf-8"
  );
  showMsg(currentLang === "en" ? "CSV report exported." : "已导出 CSV 报表", true);
});

document.getElementById("btn-import-json").addEventListener("click", () => {
  document.getElementById("in-import-file").click();
});

document.getElementById("in-import-file").addEventListener("change", async (e) => {
  const files = [...(e.target.files || [])];
  e.target.value = "";
  if (!files.length) return;
  try {
    let totalDays = 0;
    for (const file of files) {
      const parsed = JSON.parse(await file.text());
      const res = await importAllDataJSON(parsed);
      totalDays += res.dayCount || 0;
    }
    await reload();
    showMsg(
      currentLang === "en"
        ? `Imported ${files.length} file(s), ${totalDays} day(s) total.`
        : `已成功导入 ${files.length} 个文件，共 ${totalDays} 天的数据备份`,
      true
    );
  } catch (err) {
    showMsg((currentLang === "en" ? "Import failed: " : "导入失败：") + err.message, false);
  }
});

(async () => {
  currentLang = await getLang();
  applyStaticLabels();
  await reload();
})();
