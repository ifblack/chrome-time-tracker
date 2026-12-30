import { CATEGORY_COLORS, CATEGORIES } from "./lib/classifier.js";
import { localISO, aggregateRange, getConfig } from "./lib/storage.js";
import { DICT, getLang, setLang, fmtDurationLang, fmtShortLang } from "./lib/i18n.js";

let currentDays = 1;
let currentFilter = "all";
let currentSort = "duration";
let currentLang = "zh";
let lastSnap = null;
let lastCfg = null;

function tr() {
  return DICT[currentLang] || DICT.zh;
}

function applyStaticLabels() {
  const t = tr();
  document.documentElement.lang = currentLang === "en" ? "en" : "zh-CN";
  document.querySelector(".brand-title").textContent = t.brand;
  document.getElementById("lang-toggle").textContent = t.langToggle;
  document.getElementById("open-report-text").textContent = t.fullReport;
  document.querySelector(".donut-label").textContent = t.total;
  document.querySelector(".section-title").textContent = t.pageDetails;
  document.querySelector(".hint").textContent = t.hintAuto;

  const dayMap = { 1: t.today, 7: t.last7, 30: t.last30 };
  document.querySelectorAll(".seg-btn").forEach(btn => {
    btn.textContent = dayMap[btn.dataset.days] || btn.textContent;
  });

  document.querySelectorAll(".sort-btn").forEach(btn => {
    btn.textContent = btn.dataset.sort === "time" ? t.byTime : t.byDuration;
  });

  document.querySelectorAll(".pill").forEach(btn => {
    const f = btn.dataset.filter;
    btn.textContent = f === "all" ? t.all : (t.catShort[f] || f);
  });

  document.querySelectorAll(".cat-item").forEach(item => {
    const cat = item.dataset.cat;
    const nameEl = item.querySelector(".cat-name");
    if (nameEl) {
      nameEl.innerHTML = `<i class="dot dot-${cat}"></i>${t.cat[cat] || cat}`;
    }
  });
}

function renderDonut(totals, total) {
  const group = document.getElementById("donut-segments");
  group.innerHTML = "";
  document.getElementById("total-time").textContent = total ? fmtShortLang(total, currentLang) : (currentLang === "en" ? "0s" : "0秒");
  if (!total) return;

  const r = 46;
  const circ = 2 * Math.PI * r;
  const nonZeroCats = CATEGORIES.filter(c => (totals[c] || 0) > 0);
  const gap = nonZeroCats.length > 1 ? 4.5 : 0;
  let offset = 0;

  for (const cat of nonZeroCats) {
    const sec = totals[cat] || 0;
    const len = (sec / total) * circ;
    const drawLen = Math.max(2, len - gap);
    const circle = document.createElementNS("http://www.w3.org/2000/svg", "circle");
    circle.setAttribute("cx", "60");
    circle.setAttribute("cy", "60");
    circle.setAttribute("r", String(r));
    circle.setAttribute("fill", "none");
    circle.setAttribute("stroke", CATEGORY_COLORS[cat]);
    circle.setAttribute("stroke-width", "14");
    circle.setAttribute("stroke-linecap", nonZeroCats.length > 1 ? "round" : "butt");
    circle.setAttribute("stroke-dasharray", `${drawLen} ${circ - drawLen}`);
    circle.setAttribute("stroke-dashoffset", String(-(offset + gap / 2)));
    group.appendChild(circle);
    offset += len;
  }
}

function renderPages() {
  const t = tr();
  const box = document.getElementById("pages");
  box.innerHTML = "";
  if (!lastSnap) return;

  const isTimeline = currentSort === "time";
  const source = isTimeline ? [...(lastSnap.timeline || [])].reverse() : (lastSnap.pages || []);
  const filtered = currentFilter === "all"
    ? source
    : source.filter(p => p.category === currentFilter);

  if (!filtered.length) {
    const empty = document.createElement("div");
    empty.className = "empty-state";
    if (isTimeline) {
      empty.textContent = (lastSnap.timeline || []).length
        ? t.emptyCat(t.cat[currentFilter])
        : t.emptyTimeline;
    } else {
      empty.textContent = currentFilter === "all"
        ? (currentDays === 1 ? t.emptyToday : t.emptyRange)
        : t.emptyCat(t.cat[currentFilter]);
    }
    box.appendChild(empty);
    return;
  }

  const maxSec = Math.max(...filtered.map(p => p.seconds || 0), 1);

  for (const p of filtered.slice(0, 30)) {
    const isLink = typeof p.url === "string" && (p.url.startsWith("http://") || p.url.startsWith("https://"));
    const row = document.createElement(isLink ? "a" : "div");
    row.className = "page-row";
    if (isLink) {
      row.href = p.url;
      row.target = "_blank";
      row.rel = "noopener";
    }
    row.title = p.title || p.url || p.domain || "";

    const dot = document.createElement("span");
    dot.className = `cat-badge dot-${p.category}`;

    const meta = document.createElement("div");
    meta.className = "page-meta";

    const title = document.createElement("div");
    title.className = "page-title";
    title.textContent = p.title || p.domain || p.url || (currentLang === "en" ? "Untitled" : "未命名页面");

    const sub = document.createElement("div");
    sub.className = "page-sub";

    if (isTimeline && (p.start_hm || p.end_hm)) {
      const ttag = document.createElement("span");
      ttag.className = "time-tag";
      const prefix = currentDays > 1 && p.day ? `${p.day.slice(5)} ` : "";
      ttag.textContent = `${prefix}${p.start_hm || ""}${p.end_hm && p.end_hm !== p.start_hm ? "–" + p.end_hm : ""}`;
      sub.appendChild(ttag);
    }

    const tag = document.createElement("span");
    tag.className = `tag tag-${p.category}`;
    tag.textContent = t.catShort[p.category] || t.catShort.other;

    const domain = document.createElement("span");
    domain.className = "page-domain";
    domain.textContent = p.domain || "";

    sub.append(tag, domain);
    meta.append(title, sub);

    const right = document.createElement("div");
    right.className = "page-time";

    const dur = document.createElement("div");
    dur.className = "page-dur";
    dur.textContent = fmtDurationLang(p.seconds, currentLang);

    const mini = document.createElement("div");
    mini.className = "mini-bar";
    const fill = document.createElement("i");
    fill.style.width = `${Math.max(6, Math.round((p.seconds / maxSec) * 100))}%`;
    fill.style.background = CATEGORY_COLORS[p.category] || CATEGORY_COLORS.other;
    mini.appendChild(fill);

    right.append(dur, mini);
    row.append(dot, meta, right);
    box.appendChild(row);
  }
}

function setStatus(cls, text) {
  const dot = document.getElementById("status-dot");
  dot.className = "status-dot " + cls;
  document.getElementById("status-text").textContent = text;
}

function renderAll() {
  if (!lastSnap || !lastCfg) return;
  const t = tr();
  applyStaticLabels();

  const end = new Date();
  const start = new Date(end.getFullYear(), end.getMonth(), end.getDate() - (currentDays - 1));
  const startISO = localISO(start);
  const endISO = localISO(end);

  document.getElementById("date-range").textContent =
    currentDays === 1 ? `${endISO} · ${t.todayTag}` : `${startISO} ${t.to} ${endISO}`;

  if (lastCfg.paused) {
    setStatus("offline", t.modePaused);
  } else if (lastCfg.sync && lastCfg.sync.enabled && lastCfg.sync.endpoint_url) {
    setStatus("online", t.modeSync);
  } else {
    setStatus("online", t.modeLocal);
  }

  const totals = lastSnap.totals_seconds || {};
  const total = CATEGORIES.reduce((sum, c) => sum + (totals[c] || 0), 0);

  for (const cat of CATEGORIES) {
    const sec = totals[cat] || 0;
    const pct = total ? Math.round((sec / total) * 100) : 0;
    document.getElementById(`t-${cat}`).textContent = `${fmtDurationLang(sec, currentLang)} · ${pct}%`;
    document.getElementById(`p-${cat}`).textContent = `${pct}%`;
    document.getElementById(`b-${cat}`).style.width = `${pct}%`;
  }

  renderDonut(totals, total);
  renderPages();
}

async function load(days) {
  currentDays = days;
  const end = new Date();
  const start = new Date(end.getFullYear(), end.getMonth(), end.getDate() - (days - 1));
  const startISO = localISO(start);
  const endISO = localISO(end);

  document.getElementById("open-report").href = chrome.runtime.getURL(`dashboard.html?start=${startISO}&end=${endISO}`);
  document.querySelectorAll(".seg-btn").forEach(btn => {
    btn.classList.toggle("active", Number(btn.dataset.days) === days);
  });

  const [snap, cfg] = await Promise.all([aggregateRange(startISO, endISO), getConfig()]);
  lastSnap = snap;
  lastCfg = cfg;
  document.getElementById("content").hidden = false;
  document.getElementById("error-box").hidden = true;
  renderAll();
}

document.getElementById("lang-toggle").addEventListener("click", async () => {
  currentLang = await setLang(currentLang === "zh" ? "en" : "zh");
  renderAll();
});

document.querySelectorAll(".seg-btn").forEach(btn => {
  btn.addEventListener("click", () => load(Number(btn.dataset.days)));
});

document.querySelectorAll(".pill").forEach(btn => {
  btn.addEventListener("click", () => {
    currentFilter = btn.dataset.filter;
    document.querySelectorAll(".pill").forEach(p =>
      p.classList.toggle("active", p.dataset.filter === currentFilter));
    renderPages();
  });
});

document.querySelectorAll(".cat-item").forEach(item => {
  item.addEventListener("click", () => {
    const cat = item.dataset.cat;
    currentFilter = currentFilter === cat ? "all" : cat;
    document.querySelectorAll(".pill").forEach(p =>
      p.classList.toggle("active", p.dataset.filter === currentFilter));
    renderPages();
  });
});

document.querySelectorAll(".sort-btn").forEach(btn => {
  btn.addEventListener("click", () => {
    currentSort = btn.dataset.sort;
    document.querySelectorAll(".sort-btn").forEach(b =>
      b.classList.toggle("active", b.dataset.sort === currentSort));
    renderPages();
  });
});

(async () => {
  currentLang = await getLang();
  applyStaticLabels();
  await load(1);
})();
