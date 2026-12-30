// Pure-JS 7-category classifier shared by background worker, popup, and dashboard.
// Categories: study (学习) / work (工作) / game (游戏) / video (视频) / social (社交) / system (系统工具) / other (其他)

export const CATEGORY_LABELS = {
  study: "学习",
  work: "工作",
  game: "游戏",
  video: "视频",
  social: "社交",
  system: "系统工具",
  other: "其他",
};

export const SHORT_LABELS = {
  study: "学习",
  work: "工作",
  game: "游戏",
  video: "视频",
  social: "社交",
  system: "系统工具",
  other: "其他",
};

export const CATEGORY_COLORS = {
  study: "#10B981",
  work: "#0EA5E9",
  game: "#F43F5E",
  video: "#F59E0B",
  social: "#D946EF",
  system: "#6366F1",
  other: "#94A3B8",
};

export const CATEGORIES = ["study", "work", "game", "video", "social", "system", "other"];

export const ALL_RULE_KEYS = [
  "study_domains",
  "study_title_keywords",
  "work_domains",
  "work_title_keywords",
  "game_domains",
  "game_title_keywords",
  "video_domains",
  "video_title_keywords",
  "social_domains",
  "social_title_keywords",
  "system_domains",
];

export const DEFAULT_RULES = {
  study_domains: [
    "khanacademy.org", "coursera.org", "edx.org", "duolingo.com", "quizlet.com",
    "wolframalpha.com", "desmos.com", "geogebra.org", "wikipedia.org", "britannica.com",
    "mit.edu", "ocw.mit.edu", "cnki.net", "xuexi.cn",
  ],
  study_title_keywords: [
    "biology", "chemistry", "physics", "algebra", "geometry", "calculus",
    "lecture", "lesson", "usabo", "olympiad", "homework", "science class",
    "math class", "english grammar", "vocabulary", "khan academy", "course",
    "exam prep", "textbook", "tutorial",
    "生物", "化学", "物理", "数学", "课程", "讲座", "习题", "奥林匹克", "英语课",
    "语文", "历史课", "地理", "科学课", "学习", "课堂", "复习", "考试", "知识点", "教学",
  ],
  work_domains: [
    "github.com", "gitlab.com", "stackoverflow.com", "developer.apple.com",
    "developer.mozilla.org", "docs.python.org", "mp.weixin.qq.com", "developers.weixin.qq.com",
    "gemini.google.com", "chatgpt.com", "chat.openai.com", "claude.ai", "perplexity.ai",
    "muse.ai", "notion.so", "figma.com", "canva.com", "docs.google.com", "drive.google.com",
    "feishu.cn", "yuque.com", "juejin.cn", "csdn.net", "localhost",
  ],
  work_title_keywords: [
    "documentation", "programming", "design", "workspace", "studio",
    "设计", "开发", "文档", "代码", "编程", "分镜", "小程序", "工作台",
  ],
  game_domains: [
    "game.bilibili.com", "roblox.com", "poki.com", "crazygames.com",
    "4399.com", "7k7k.com", "miniclip.com", "kongregate.com",
    "armorgames.com", "store.steampowered.com", "epicgames.com",
    "minecraft.net", "fortnite.com", "yuanshen.com", "mihoyo.com",
    "hoyoverse.com", "taptap.cn", "4399.cn", "twitch.tv", "douyu.com", "huya.com",
  ],
  game_title_keywords: [
    "gameplay", "walkthrough", "let's play", "gaming", "roblox", "minecraft",
    "fortnite", "genshin", "valorant", "league of legends", "steam",
    "原神", "王者荣耀", "和平精英", "游戏实况", "游戏直播", "通关", "开黑",
    "电竞", "游戏攻略", "抽卡", "boss战", "黑神话", "我的世界", "绝地求生", "英雄联盟",
  ],
  video_domains: [
    "youtube.com", "bilibili.com", "douyin.com", "tiktok.com",
    "netflix.com", "iqiyi.com", "youku.com", "v.qq.com",
    "music.163.com", "y.qq.com",
  ],
  video_title_keywords: [
    "shorts", "vlog", "music video", "podcast",
    "综艺", "电影", "电视剧", "动漫", "搞笑", "鬼畜", "混剪", "短视频",
  ],
  social_domains: [
    "xiaohongshu.com", "weibo.com", "twitter.com", "x.com",
    "instagram.com", "facebook.com", "reddit.com", "discord.com",
    "zhihu.com", "t.me", "telegram.org", "web.wechat.com", "web.whatsapp.com",
  ],
  social_title_keywords: [
    "论坛", "贴吧", "热搜", "朋友圈",
  ],
  system_domains: [
    "127.0.0.1", "icloud.com", "apple.com",
  ],
};

const APP_MAP = {
  study: ["Anki", "Books"],
  work: [
    "Microsoft Word", "Microsoft Excel", "Microsoft PowerPoint", "Pages", "Numbers", "Keynote",
    "Notion", "Obsidian", "Xcode", "Visual Studio Code", "Code", "Cursor", "Antigravity",
    "Electron", "ChatGPT", "Claude", "Terminal", "iTerm2", "Figma", "Sketch", "Blender",
    "Adobe Photoshop", "Adobe Illustrator", "Adobe Premiere Pro", "Final Cut Pro", "wechatwebdevtools",
  ],
  game: ["Roblox", "Minecraft", "Steam", "Epic Games Launcher", "Battle.net", "League of Legends", "Genshin Impact", "WeGame"],
  video: ["TV", "IINA", "VLC", "QuickTime Player", "Music", "Spotify"],
  social: ["WeChat", "QQ", "Discord", "Telegram"],
  system: [
    "Finder", "Installer", "System Settings", "System Preferences", "Activity Monitor",
    "Screen Sharing", "Archive Utility", "Disk Utility", "App Store", "Keychain Access",
    "Preview", "TextEdit", "Notes", "Reminders", "Calendar", "Mail", "Messages", "Photos",
    "1Password", "Bitwarden", "Clash", "Tailscale", "Surge",
  ],
};

export function domainOf(url) {
  if (!url) return "";
  try {
    const u = new URL(url);
    if (u.protocol === "chrome:" || u.protocol === "chrome-extension:") {
      return u.protocol.replace(":", "");
    }
    return (u.hostname || "").toLowerCase().replace(/^www\./, "");
  } catch {
    return "";
  }
}

function domainMatch(domain, listed) {
  const l = (listed || "").toLowerCase().replace(/^www\./, "");
  return Boolean(l && (domain === l || domain.endsWith("." + l)));
}

export function classify(url = "", title = "", rules = DEFAULT_RULES) {
  const r = rules || DEFAULT_RULES;
  const titleL = (title || "").toLowerCase();

  // Internal browser / extension pages count as system tool
  if (url.startsWith("chrome://") || url.startsWith("chrome-extension://") || url.startsWith("edge://")) {
    return { category: "system", reason: "browser-internal", confidence: "high" };
  }

  // Legacy desktop app entries (imported from agent.py summary JSON where url is app name)
  if (url && !url.startsWith("http://") && !url.startsWith("https://")) {
    for (const [cat, apps] of Object.entries(APP_MAP)) {
      if (apps.includes(url)) {
        return { category: cat, reason: `app:${url}`, confidence: "high" };
      }
    }
  }

  const domain = domainOf(url);
  for (const d of r.system_domains || []) {
    if (domainMatch(domain, d)) return { category: "system", reason: `domain:${d}`, confidence: "high" };
  }
  for (const d of r.game_domains || []) {
    if (domainMatch(domain, d)) return { category: "game", reason: `domain:${d}`, confidence: "high" };
  }
  for (const d of r.study_domains || []) {
    if (domainMatch(domain, d)) return { category: "study", reason: `domain:${d}`, confidence: "high" };
  }
  for (const d of r.work_domains || []) {
    if (domainMatch(domain, d)) return { category: "work", reason: `domain:${d}`, confidence: "high" };
  }

  let path = "";
  try { path = new URL(url).pathname.toLowerCase(); } catch {}
  if (path.includes("/shorts")) {
    return { category: "video", reason: "short-video", confidence: "high" };
  }

  // Split mixed-content sites (YouTube / Bilibili) by title keywords BEFORE fallback video/social domain
  const studyHits = (r.study_title_keywords || []).filter(k => titleL.includes(k.toLowerCase()));
  const workHits = (r.work_title_keywords || []).filter(k => titleL.includes(k.toLowerCase()));
  const gameHits = (r.game_title_keywords || []).filter(k => titleL.includes(k.toLowerCase()));
  const scores = [
    ["study", studyHits],
    ["work", workHits],
    ["game", gameHits],
  ].filter(([, hits]) => hits.length > 0).sort((a, b) => b[1].length - a[1].length);
  if (scores.length > 0) {
    const [bestCat, bestHits] = scores[0];
    if (scores.length === 1 || bestHits.length > scores[1][1].length) {
      return { category: bestCat, reason: "title:" + bestHits.join(","), confidence: "medium" };
    }
  }

  const videoHits = (r.video_title_keywords || []).filter(k => titleL.includes(k.toLowerCase()));
  if (videoHits.length > 0) {
    return { category: "video", reason: "title:" + videoHits.join(","), confidence: "medium" };
  }

  const socialHits = (r.social_title_keywords || []).filter(k => titleL.includes(k.toLowerCase()));
  if (socialHits.length > 0) {
    return { category: "social", reason: "title:" + socialHits.join(","), confidence: "medium" };
  }

  for (const d of r.social_domains || []) {
    if (domainMatch(domain, d)) return { category: "social", reason: `domain:${d}`, confidence: "medium" };
  }
  for (const d of r.video_domains || []) {
    if (domainMatch(domain, d)) return { category: "video", reason: `domain:${d}`, confidence: "medium" };
  }

  return { category: "other", reason: "no-rule-matched", confidence: "low" };
}

export function normalizeRules(input = {}) {
  const out = {};
  for (const key of ALL_RULE_KEYS) {
    const raw = Array.isArray(input[key]) ? input[key] : (DEFAULT_RULES[key] || []);
    const seen = new Set();
    const list = [];
    for (const item of raw) {
      const s = String(item || "").trim();
      if (s && !seen.has(s.toLowerCase())) {
        seen.add(s.toLowerCase());
        list.push(s);
      }
    }
    out[key] = list;
  }
  return out;
}

export function applyManualDomainRule(rules, category, url = "", domain = "") {
  const target = domainOf(url) || (domain || "").toLowerCase().replace(/^www\./, "");
  if (!target) throw new Error("无法识别域名");
  const next = normalizeRules(rules);
  const keyMap = {
    study: "study_domains",
    work: "work_domains",
    game: "game_domains",
    video: "video_domains",
    social: "social_domains",
    system: "system_domains",
  };
  for (const k of Object.values(keyMap)) {
    next[k] = next[k].filter(x => x.toLowerCase() !== target.toLowerCase());
  }
  if (category !== "other" && keyMap[category]) {
    next[keyMap[category]].push(target);
  }
  return { rules: next, target };
}
