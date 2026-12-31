"""Local agent: receives Chrome heartbeats, classifies, totals, dashboard.

Run: python3 agent.py [--apps]   (dashboard at http://127.0.0.1:8766/)
--apps also polls the frontmost Mac app (macOS only) for non-Chrome time.
Stdlib only, no dependencies.
"""
import argparse
import getpass
import html
import json
import os
import platform
import socket
import subprocess
import threading
import time
from collections import defaultdict
from datetime import date, datetime, timedelta
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import math
from urllib import request as urlrequest, error as urlerror
from urllib.parse import urlparse, parse_qs

import classifier
import security
from classifier import classify

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(os.path.dirname(HERE), "data")
CONFIG_PATH = os.path.join(DATA_DIR, "config.json")
os.makedirs(DATA_DIR, exist_ok=True)

cfg = security.load_config(CONFIG_PATH, hostname=socket.gethostname().split(".")[0])
server_ref = None
last_daily_sync_day = None

lock = threading.Lock()
prev = None  # last event dict with ts/category/domain/title
totals = defaultdict(float)       # category -> seconds (today)
by_item = defaultdict(float)      # (category, page-url-or-app, domain, title) -> seconds
unknown = defaultdict(float)      # low-confidence items, for parent labeling
timeline = []                     # chronological session segments for today
current_day = date.today().isoformat()
MAX_TIMELINE = 300


def _load_today():
    path = os.path.join(DATA_DIR, f"summary-{current_day}.json")
    if not os.path.exists(path):
        return
    try:
        snap = json.load(open(path, encoding="utf-8"))
    except Exception:
        return
    for cat, sec in snap.get("totals_seconds", {}).items():
        totals[cat] = float(sec)
    for pg in snap.get("pages", []):
        by_item[(pg["category"], pg["url"], pg["domain"], pg["title"])] = float(pg["seconds"])
    for u in snap.get("unknown", []):
        unknown[(u["url"], u["title"])] = float(u["seconds"])
    timeline.clear()
    for seg in snap.get("timeline", []):
        if isinstance(seg, dict):
            timeline.append(seg)


_load_today()


def _reset_if_new_day():
    global current_day, totals, by_item, unknown, timeline, prev
    today = date.today().isoformat()
    if today != current_day:
        current_day = today
        totals, by_item, unknown, timeline, prev = defaultdict(float), defaultdict(float), defaultdict(float), [], None


def record(ev):
    """Attribute elapsed time since the previous heartbeat to that page."""
    global prev
    with lock:
        _reset_if_new_day()
        if cfg.get("paused"):
            prev = None
            return {"category": "paused", "reason": "admin-paused", "confidence": "high"}
        now = ev.get("ts") or time.time()
        if prev is not None and not prev.get("idle"):
            dt = min(max(now - prev["ts"], 0), 15)  # cap gaps (sleep/closed lid)
            if dt > 0:
                title_short = prev["title"][:80]
                totals[prev["category"]] += dt
                by_item[(prev["category"], prev["item"], prev["domain"],
                         title_short)] += dt
                if prev["confidence"] == "low":
                    unknown[(prev["item"], title_short)] += dt
                # Append or merge into chronological timeline
                seg_start = prev["ts"]
                seg_end = prev["ts"] + dt
                if (
                    timeline
                    and timeline[-1].get("category") == prev["category"]
                    and timeline[-1].get("url") == prev["item"]
                    and timeline[-1].get("title") == title_short
                    and (seg_start - float(timeline[-1].get("end", 0))) <= 60
                ):
                    timeline[-1]["end"] = round(seg_end, 1)
                    timeline[-1]["end_hm"] = datetime.fromtimestamp(seg_end).strftime("%H:%M")
                    timeline[-1]["seconds"] = round(float(timeline[-1].get("seconds", 0)) + dt, 1)
                else:
                    timeline.append({
                        "start": round(seg_start, 1),
                        "end": round(seg_end, 1),
                        "start_hm": datetime.fromtimestamp(seg_start).strftime("%H:%M"),
                        "end_hm": datetime.fromtimestamp(seg_end).strftime("%H:%M"),
                        "category": prev["category"],
                        "url": prev["item"],
                        "domain": prev["domain"],
                        "title": title_short,
                        "seconds": round(dt, 1),
                    })
                    if len(timeline) > MAX_TIMELINE:
                        del timeline[:-MAX_TIMELINE]
        result = classify(ev.get("url", ""), ev.get("title", ""), ev.get("app", ""))
        domain = urlparse(ev.get("url", "")).hostname or ev.get("app", "")
        # Per-webpage key: full URL, so two videos/pages on one site count apart.
        item = ev.get("url") or ev.get("app", "")
        prev = {"ts": now, "idle": bool(ev.get("idle")), "title": ev.get("title", ""),
                "item": item, "domain": domain, **result}
        _save()
        # Enforce daily game time limit for desktop game apps on macOS
        gl = cfg.get("game_limit") or {}
        if (
            gl.get("enabled")
            and result.get("category") == "game"
            and totals.get("game", 0) >= max(1, int(gl.get("limit_minutes") or 60)) * 60
        ):
            app_name = ev.get("app") or ""
            if app_name and app_name != "Google Chrome" and platform.system() == "Darwin":
                safe_app = app_name.replace('"', '\\"')
                threading.Thread(
                    target=lambda n=safe_app: subprocess.run(
                        ["osascript", "-e", f'tell application "{n}" to quit'],
                        capture_output=True, timeout=5
                    ),
                    daemon=True,
                ).start()
                result["limit_hit"] = True
        return result


def _save():
    snap = {"day": current_day, "totals_seconds": dict(totals),
            "pages": [{"category": c, "url": i, "domain": d, "title": t,
                       "seconds": round(s)}
                      for (c, i, d, t), s in sorted(by_item.items(), key=lambda x: -x[1])[:50]],
            "timeline": [{**seg, "seconds": round(float(seg.get("seconds", 0)))}
                         for seg in timeline[-MAX_TIMELINE:]],
            "unknown": [{"url": i, "title": t, "seconds": round(s)}
                        for (i, t), s in sorted(unknown.items(), key=lambda x: -x[1])[:20]]}
    with open(os.path.join(DATA_DIR, f"summary-{current_day}.json"), "w", encoding="utf-8") as f:
        json.dump(snap, f, ensure_ascii=False, indent=1)
    return snap


def _reclassify_snapshot(snap: dict) -> dict:
    """Re-apply current rules.json to a day's snapshot, merging duplicate items."""
    new_totals = defaultdict(float)
    new_by_item = defaultdict(float)
    new_unknown = defaultdict(float)

    for pg in snap.get("pages", []):
        url = pg.get("url", "")
        title = pg.get("title", "")
        domain = pg.get("domain", "")
        sec = float(pg.get("seconds", 0))
        app = "" if url.startswith(("http://", "https://")) else (domain or url)
        res = classify(url if not app else "", title, app)
        cat = res["category"]
        new_totals[cat] += sec
        new_by_item[(cat, url, domain, title)] += sec
        if res["confidence"] == "low":
            new_unknown[(url, title)] += sec

    new_timeline = []
    for seg in snap.get("timeline", []):
        if not isinstance(seg, dict):
            continue
        url = seg.get("url", "")
        title = seg.get("title", "")
        domain = seg.get("domain", "")
        app = "" if url.startswith(("http://", "https://")) else (domain or url)
        res = classify(url if not app else "", title, app)
        new_timeline.append({**seg, "category": res["category"]})

    return {
        "day": snap.get("day", current_day),
        "totals_seconds": {c: round(v) for c, v in new_totals.items()},
        "pages": [
            {"category": c, "url": i, "domain": d, "title": t, "seconds": round(s)}
            for (c, i, d, t), s in sorted(new_by_item.items(), key=lambda x: -x[1])[:50]
        ],
        "timeline": new_timeline[-MAX_TIMELINE:],
        "unknown": [
            {"url": i, "title": t, "seconds": round(s)}
            for (i, t), s in sorted(new_unknown.items(), key=lambda x: -x[1])[:20]
        ],
    }


def reclassify_all_data():
    """Re-classify today's in-memory state and all saved summary-*.json files."""
    with lock:
        # 1. Re-classify today in memory
        cur_snap = {
            "day": current_day,
            "pages": [
                {"category": c, "url": i, "domain": d, "title": t, "seconds": s}
                for (c, i, d, t), s in by_item.items()
            ],
            "timeline": list(timeline),
        }
        re_cur = _reclassify_snapshot(cur_snap)
        totals.clear()
        for c, s in re_cur["totals_seconds"].items():
            totals[c] = float(s)
        by_item.clear()
        for pg in re_cur["pages"]:
            by_item[(pg["category"], pg["url"], pg["domain"], pg["title"])] = float(pg["seconds"])
        unknown.clear()
        for u in re_cur["unknown"]:
            unknown[(u["url"], u["title"])] = float(u["seconds"])
        timeline.clear()
        timeline.extend(re_cur["timeline"])
        _save()

        # 2. Re-classify historical daily files
        updated_files = 1
        if os.path.isdir(DATA_DIR):
            for fname in os.listdir(DATA_DIR):
                if not (fname.startswith("summary-") and fname.endswith(".json")):
                    continue
                if fname == f"summary-{current_day}.json":
                    continue
                fpath = os.path.join(DATA_DIR, fname)
                try:
                    snap = json.load(open(fpath, encoding="utf-8"))
                    re_snap = _reclassify_snapshot(snap)
                    with open(fpath, "w", encoding="utf-8") as f:
                        json.dump(re_snap, f, ensure_ascii=False, indent=1)
                    updated_files += 1
                except Exception:
                    continue
    return updated_files


def aggregate_range(start, end):
    """Sum daily summaries between start/end dates (inclusive)."""
    if start > end:
        start, end = end, start
    if (end - start).days > 365:
        start = end - timedelta(days=365)
    totals_r, pages_r, unknown_r, timeline_r, days = defaultdict(float), defaultdict(float), defaultdict(float), [], []
    day = start
    while day <= end:
        iso = day.isoformat()
        if iso == current_day:
            with lock:
                snap = _save()
        else:
            path = os.path.join(DATA_DIR, f"summary-{iso}.json")
            snap = None
            if os.path.exists(path):
                try:
                    snap = json.load(open(path, encoding="utf-8"))
                except Exception:
                    snap = None
        day_totals = {}
        if snap:
            for cat, sec in snap.get("totals_seconds", {}).items():
                totals_r[cat] += float(sec)
                day_totals[cat] = round(float(sec))
            for pg in snap.get("pages", []):
                pages_r[(pg["category"], pg["url"], pg["domain"], pg["title"])] += float(pg["seconds"])
            for seg in snap.get("timeline", []):
                if isinstance(seg, dict):
                    timeline_r.append({**seg, "day": iso})
            for u in snap.get("unknown", []):
                unknown_r[(u["url"], u["title"])] += float(u["seconds"])
        days.append({"day": iso, "totals_seconds": day_totals})
        day += timedelta(days=1)
    timeline_r.sort(key=lambda s: float(s.get("start", 0)))
    return {"start": start.isoformat(), "end": end.isoformat(), "days": days,
            "totals_seconds": {c: round(v) for c, v in totals_r.items()},
            "pages": [{"category": c, "url": u, "domain": d, "title": t,
                       "seconds": round(v)}
                      for (c, u, d, t), v in sorted(pages_r.items(), key=lambda x: -x[1])[:50]],
            "timeline": timeline_r[-MAX_TIMELINE:],
            "unknown": [{"url": u, "title": t, "seconds": round(v)}
                        for (u, t), v in sorted(unknown_r.items(), key=lambda x: -x[1])[:20]]}


def delete_data(day_iso=None, clear_all=False):
    """Admin-only: delete a single day's summary or clear all history."""
    global prev
    removed = 0
    with lock:
        if clear_all:
            totals.clear()
            by_item.clear()
            unknown.clear()
            timeline.clear()
            prev = None
            for fname in os.listdir(DATA_DIR):
                if fname.startswith("summary-") and fname.endswith(".json"):
                    try:
                        os.remove(os.path.join(DATA_DIR, fname))
                        removed += 1
                    except OSError:
                        pass
            _save()
            return {"ok": True, "removed": removed, "cleared_all": True}
        if day_iso:
            # Validate ISO date format strictly to prevent path traversal
            date.fromisoformat(day_iso)
            if day_iso == current_day:
                totals.clear()
                by_item.clear()
                unknown.clear()
                timeline.clear()
                prev = None
                _save()
                return {"ok": True, "removed": 1, "day": day_iso}
            target = os.path.join(DATA_DIR, f"summary-{day_iso}.json")
            if os.path.exists(target):
                os.remove(target)
                removed = 1
            return {"ok": True, "removed": removed, "day": day_iso}
    raise ValueError("Specify day or all=true")


def sync_once():
    """Upload today's summary JSON to the configured admin server/cloud endpoint."""
    with lock:
        sc = dict(cfg.get("sync", {}))
        snap = _save()
    endpoint = (sc.get("endpoint_url") or "").strip()
    if not endpoint:
        return {"ok": False, "error": "未配置同步服务器地址"}
    if not endpoint.startswith(("http://", "https://")):
        return {"ok": False, "error": "同步地址必须以 http:// 或 https:// 开头"}

    payload = {
        "device_id": sc.get("device_id") or "device-1",
        "device_name": sc.get("device_name") or sc.get("device_id") or "默认设备",
        "day": snap.get("day"),
        "synced_at": datetime.now().isoformat(timespec="seconds"),
        "paused": bool(cfg.get("paused")),
        "summary": snap,
    }
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json; charset=utf-8"}
    token = (sc.get("token") or "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"

    req = urlrequest.Request(endpoint, data=data, headers=headers, method="POST")
    err_msg = ""
    ok = False
    try:
        with urlrequest.urlopen(req, timeout=12) as resp:
            if 200 <= resp.status < 300:
                ok = True
            else:
                err_msg = f"HTTP {resp.status}"
    except urlerror.HTTPError as e:
        err_msg = f"HTTP {e.code}"
    except Exception as e:
        err_msg = str(e)[:120]

    with lock:
        cfg["sync"]["last_sync_ts"] = datetime.now().isoformat(timespec="seconds")
        cfg["sync"]["last_sync_status"] = "ok" if ok else "error"
        cfg["sync"]["last_sync_error"] = "" if ok else err_msg
        security.save_config(CONFIG_PATH, cfg)
    return {"ok": ok, "error": err_msg, "last_sync_ts": cfg["sync"]["last_sync_ts"]}


def sync_worker():
    """Background sync loop: periodic interval + daily scheduled sync time."""
    global last_daily_sync_day
    last_interval_run = 0.0
    while True:
        time.sleep(30)
        try:
            with lock:
                sc = dict(cfg.get("sync", {}))
            if not sc.get("enabled") or not (sc.get("endpoint_url") or "").strip():
                continue
            now_dt = datetime.now()
            now_ts = time.time()
            interval_sec = max(5, int(sc.get("interval_minutes") or 15)) * 60
            daily_time = (sc.get("daily_sync_time") or "").strip()
            today_iso = now_dt.date().isoformat()
            due_daily = (
                bool(daily_time)
                and last_daily_sync_day != today_iso
                and now_dt.strftime("%H:%M") >= daily_time
            )
            due_interval = (now_ts - last_interval_run) >= interval_sec
            if due_daily or due_interval:
                last_interval_run = now_ts
                res = sync_once()
                if due_daily and res.get("ok"):
                    last_daily_sync_day = today_iso
        except Exception:
            pass


def _fmt_duration(sec):
    sec = max(0, round(sec or 0))
    if sec < 60:
        return f"{sec} 秒"
    h = sec // 3600
    m = (sec % 3600) // 60
    if h > 0:
        return f"{h} 小时 {m} 分钟" if m > 0 else f"{h} 小时"
    if sec < 600:
        return f"{sec / 60:.1f} 分钟"
    return f"{m} 分钟"


def _fmt_short(sec):
    sec = max(0, round(sec or 0))
    if sec < 60:
        return f"{sec}秒"
    h = sec // 3600
    m = (sec % 3600) // 60
    if h > 0:
        return f"{h}h{m}m" if m > 0 else f"{h}h"
    return f"{m}分"


BRAND_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128" width="32" height="32">
  <defs>
    <linearGradient id="brandBg" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="#1E293B"/>
      <stop offset="100%" stop-color="#0F172A"/>
    </linearGradient>
  </defs>
  <rect x="4" y="4" width="120" height="120" rx="28" fill="url(#brandBg)"/>
  <circle cx="64" cy="64" r="38" fill="none" stroke="#FFFFFF" stroke-opacity="0.08" stroke-width="13.5"/>
  <path d="M 74.5 27.5 A 38 38 0 0 1 73.2 100.9" fill="none" stroke="#10B981" stroke-width="13.5" stroke-linecap="round"/>
  <path d="M 52.8 100.3 A 38 38 0 0 1 26.6 57.4" fill="none" stroke="#F43F5E" stroke-width="13.5" stroke-linecap="round"/>
  <path d="M 32.1 43.3 A 38 38 0 0 1 53.5 27.5" fill="none" stroke="#94A3B8" stroke-width="13.5" stroke-linecap="round"/>
  <line x1="64" y1="64" x2="49.6" y2="55" stroke="#F8FAFC" stroke-width="5.5" stroke-linecap="round"/>
  <line x1="64" y1="64" x2="84" y2="51.5" stroke="#F8FAFC" stroke-width="4.5" stroke-linecap="round"/>
  <circle cx="64" cy="64" r="5" fill="#F8FAFC"/>
  <circle cx="64" cy="64" r="2.2" fill="#10B981"/>
</svg>"""


def dashboard(start=None, end=None):
    today = date.today()
    start = start or today
    end = end or today
    snap = aggregate_range(start, end)
    labels = {"study": "学习工作", "game": "游戏娱乐", "video": "视频社交", "system": "系统工具", "other": "其他"}
    short_labels = {"study": "学习工作", "game": "游戏", "video": "视频社交", "system": "系统工具", "other": "其他"}
    colors = {"study": "#10B981", "game": "#F43F5E", "video": "#F59E0B", "system": "#6366F1", "other": "#94A3B8"}
    cats = ("study", "game", "video", "system", "other")

    totals_map = snap["totals_seconds"]
    raw_total = sum(totals_map.get(c, 0) for c in cats)
    denom = raw_total or 1

    # SVG Donut Chart
    r = 56
    circ = 2 * math.pi * r
    nz_cats = [c for c in cats if totals_map.get(c, 0) > 0]
    gap = 6.0 if len(nz_cats) > 1 else 0.0
    offset = 0.0
    donut_arcs = []
    for cat in nz_cats:
        sec = totals_map.get(cat, 0)
        seg_len = (sec / denom) * circ
        draw_len = max(2.0, seg_len - gap)
        donut_arcs.append(
            f"<circle cx='76' cy='76' r='{r}' fill='none' stroke='{colors[cat]}' "
            f"stroke-width='18' stroke-linecap='{'round' if len(nz_cats) > 1 else 'butt'}' "
            f"stroke-dasharray='{draw_len:.2f} {circ - draw_len:.2f}' "
            f"stroke-dashoffset='{-(offset + gap / 2):.2f}'/>"
        )
        offset += seg_len

    # KPI Cards
    kpi_cards = (
        f"<div class='kpi'>"
        f"<div class='kpi-label'>总使用时长</div>"
        f"<div class='kpi-val'>{_fmt_duration(raw_total)}</div>"
        f"<div class='kpi-sub'>{len(snap['days'])} 天统计 · {len(snap['pages'])} 个网页/App</div>"
        f"</div>"
    )
    for cat in cats:
        sec = totals_map.get(cat, 0)
        pct = round(sec / denom * 100) if raw_total else 0
        kpi_cards += (
            f"<div class='kpi kpi-{cat}'>"
            f"<div class='kpi-label'><i class='dot dot-{cat}'></i>{labels[cat]}</div>"
            f"<div class='kpi-val'>{_fmt_duration(sec)}</div>"
            f"<div class='kpi-sub-row'><span>占比 {pct}%</span></div>"
            f"<div class='bar-track'><div class='bar-fill bar-{cat}' style='width:{pct}%'></div></div>"
            f"</div>"
        )

    # Legend rows beside donut
    legend_rows = ""
    for cat in cats:
        sec = totals_map.get(cat, 0)
        pct = round(sec / denom * 100) if raw_total else 0
        legend_rows += (
            f"<div class='leg-item'>"
            f"<div class='leg-top'><span class='leg-name'><i class='dot dot-{cat}'></i>{labels[cat]}</span>"
            f"<span class='leg-val'>{_fmt_duration(sec)} <em>{pct}%</em></span></div>"
            f"<div class='bar-track'><div class='bar-fill bar-{cat}' style='width:{pct}%'></div></div>"
            f"</div>"
        )

    # Daily Stacked Bar Chart (for multi-day range)
    trend_card = ""
    daily_table_card = ""
    if len(snap["days"]) > 1:
        max_day = max((sum(d["totals_seconds"].values()) for d in snap["days"]), default=0) or 1
        bars_html = []
        for d in snap["days"]:
            dt = d["totals_seconds"]
            s_sec = dt.get("study", 0)
            g_sec = dt.get("game", 0)
            v_sec = dt.get("video", 0)
            sy_sec = dt.get("system", 0)
            o_sec = dt.get("other", 0)
            d_sum = s_sec + g_sec + v_sec + sy_sec + o_sec
            h_study = s_sec / max_day * 100
            h_game = g_sec / max_day * 100
            h_video = v_sec / max_day * 100
            h_sys = sy_sec / max_day * 100
            h_other = o_sec / max_day * 100
            tip = (f"{d['day']}  总计 {_fmt_duration(d_sum)} | "
                   f"学习工作 {_fmt_duration(s_sec)} | 游戏 {_fmt_duration(g_sec)} | "
                   f"视频社交 {_fmt_duration(v_sec)} | 系统 {_fmt_duration(sy_sec)} | 其他 {_fmt_duration(o_sec)}")
            day_short = d["day"][5:]  # MM-DD
            bars_html.append(
                f"<div class='col' title='{html.escape(tip, quote=True)}'>"
                f"<div class='stack'>"
                f"<div class='seg seg-other' style='height:{h_other:.1f}%'></div>"
                f"<div class='seg seg-system' style='height:{h_sys:.1f}%'></div>"
                f"<div class='seg seg-video' style='height:{h_video:.1f}%'></div>"
                f"<div class='seg seg-game' style='height:{h_game:.1f}%'></div>"
                f"<div class='seg seg-study' style='height:{h_study:.1f}%'></div>"
                f"</div>"
                f"<span class='col-label'>{day_short}</span>"
                f"</div>"
            )
        trend_card = (
            f"<div class='card trend-card'>"
            f"<div class='card-title'>每日时长分布</div>"
            f"<div class='chart-bars'>{''.join(bars_html)}</div>"
            f"</div>"
        )
        drows = "".join(
            f"<tr><td class='mono'>{d['day']}</td>"
            f"<td class='num study-txt'>{_fmt_duration(d['totals_seconds'].get('study', 0))}</td>"
            f"<td class='num game-txt'>{_fmt_duration(d['totals_seconds'].get('game', 0))}</td>"
            f"<td class='num video-txt'>{_fmt_duration(d['totals_seconds'].get('video', 0))}</td>"
            f"<td class='num system-txt'>{_fmt_duration(d['totals_seconds'].get('system', 0))}</td>"
            f"<td class='num other-txt'>{_fmt_duration(d['totals_seconds'].get('other', 0))}</td>"
            f"<td class='num strong'>{_fmt_duration(sum(d['totals_seconds'].values()))}</td></tr>"
            for d in reversed(snap["days"])
        )
        daily_table_card = (
            f"<section class='card'>"
            f"<div class='card-head'><h2 class='card-title'>每日明细</h2></div>"
            f"<div class='table-wrap'><table><thead><tr><th>日期</th><th class='num'>学习工作</th>"
            f"<th class='num'>游戏娱乐</th><th class='num'>视频社交</th><th class='num'>系统工具</th>"
            f"<th class='num'>其他</th><th class='num'>合计</th></tr></thead>"
            f"<tbody>{drows}</tbody></table></div></section>"
        )

    # Pages table rows
    max_page_sec = max((p["seconds"] for p in snap["pages"]), default=1) or 1
    page_rows = []
    for p in snap["pages"]:
        cat = p["category"] if p["category"] in labels else "other"
        raw_title = p["title"] or p["url"] or p["domain"]
        title_esc = html.escape(raw_title)
        if p["url"].startswith(("http://", "https://")):
            title_html = f"<a class='item-link' href='{html.escape(p['url'], quote=True)}' target='_blank' rel='noopener'>{title_esc}</a>"
        else:
            title_html = f"<span class='item-title'>{title_esc}</span>"
        bar_w = max(4, round(p["seconds"] / max_page_sec * 100))
        search_key = html.escape((raw_title + " " + p["domain"]).lower(), quote=True)
        opts_html = "".join(
            f"<option value='{c}'{' selected' if c == cat else ''}>{short_labels[c]}</option>"
            for c in cats
        )
        cat_select = (
            f"<select class='cat-select cat-sel-{cat}' title='手动修改分类（立即生效并重算历史）' "
            f"data-url='{html.escape(p['url'], quote=True)}' data-domain='{html.escape(p['domain'], quote=True)}' "
            f"data-prev='{cat}'>{opts_html}</select>"
        )
        page_rows.append(
            f"<tr class='page-item' data-cat='{cat}' data-search='{search_key}'>"
            f"<td style='width:112px'>{cat_select}</td>"
            f"<td><div class='item-main'>{title_html}<div class='item-domain'>{html.escape(p['domain'])}</div></div></td>"
            f"<td class='num' style='width:150px'><div class='dur-cell'><span>{_fmt_duration(p['seconds'])}</span>"
            f"<div class='mini-track'><div class='mini-fill bar-{cat}' style='width:{bar_w}%'></div></div></div></td>"
            f"</tr>"
        )
    if not page_rows:
        pages_body = "<tr><td colspan='3' class='empty'>当前时间范围内还没有网页使用记录。</td></tr>"
    else:
        pages_body = "".join(page_rows)

    # Timeline rows (chronological order, rendered newest-first by default)
    timeline_list = snap.get("timeline") or []
    timeline_rows = []
    multi_day = len(snap["days"]) > 1
    for seg in reversed(timeline_list):
        cat = seg.get("category", "other")
        if cat not in labels:
            cat = "other"
        raw_title = seg.get("title") or seg.get("url") or seg.get("domain") or "未命名页面"
        title_esc = html.escape(raw_title)
        url_val = seg.get("url") or ""
        if url_val.startswith(("http://", "https://")):
            title_html = f"<a class='item-link' href='{html.escape(url_val, quote=True)}' target='_blank' rel='noopener'>{title_esc}</a>"
        else:
            title_html = f"<span class='item-title'>{title_esc}</span>"
        t_start = seg.get("start_hm") or ""
        t_end = seg.get("end_hm") or ""
        day_prefix = f"{seg.get('day', '')[5:]} " if multi_day and seg.get("day") else ""
        time_label = f"{day_prefix}{t_start}" + (f" – {t_end}" if t_end and t_end != t_start else "")
        dom = seg.get("domain") or ""
        search_key = html.escape((raw_title + " " + dom).lower(), quote=True)
        ts_val = float(seg.get("start", 0))
        timeline_rows.append(
            f"<tr class='tl-item' data-cat='{cat}' data-search='{search_key}' data-ts='{ts_val:.1f}'>"
            f"<td class='mono time-col' style='width:146px'>{html.escape(time_label)}</td>"
            f"<td style='width:96px'><span class='badge badge-{cat}'><i class='dot dot-{cat}'></i>{short_labels[cat]}</span></td>"
            f"<td><div class='item-main'>{title_html}<div class='item-domain'>{html.escape(dom)}</div></div></td>"
            f"<td class='num' style='width:110px'><b>{_fmt_duration(seg.get('seconds', 0))}</b></td>"
            f"</tr>"
        )
    if not timeline_rows:
        timeline_body = "<tr><td colspan='4' class='empty'>暂无按时间顺序的记录（新版后台运行后自动按时间段记录）。</td></tr>"
    else:
        timeline_body = "".join(timeline_rows)

    # Unknown section with one-click manual classification buttons
    unknown_card = ""
    if snap.get("unknown"):
        urows = ""
        for u in snap["unknown"]:
            u_url = u.get("url", "")
            u_title = u.get("title") or u_url
            u_dom = urlparse(u_url).hostname or u_url
            btns = "".join(
                f"<button type='button' class='quick-cat qc-{c}' data-cat='{c}' "
                f"data-url='{html.escape(u_url, quote=True)}' data-domain='{html.escape(u_dom, quote=True)}'>{short_labels[c]}</button>"
                for c in ("study", "game", "video", "system")
            )
            urows += (
                f"<tr><td><div class='item-main'><span class='item-title'>{html.escape(u_title)}</span>"
                f"<div class='item-domain'>{html.escape(u_url)}</div></div></td>"
                f"<td style='width:290px'><div class='qc-group'>{btns}</div></td>"
                f"<td class='num' style='width:92px'>{_fmt_duration(u['seconds'])}</td></tr>"
            )
        unknown_card = (
            f"<section class='card'>"
            f"<div class='card-head'><div><h2 class='card-title'>待分类网页（点一下即可手动归类）</h2>"
            f"<div class='card-sub'>以下页面未命中明确规则，点击右侧分类按钮后自动加入规则并重算历史记录。</div></div></div>"
            f"<div class='table-wrap'><table><tbody>{urows}</tbody></table></div></section>"
        )

    def q(a, b):
        return f"/?start={a.isoformat()}&end={b.isoformat()}"

    def active_cls(a, b):
        return "quick-btn active" if (snap["start"] == a.isoformat() and snap["end"] == b.isoformat()) else "quick-btn"

    quick_links = (
        f"<a class='{active_cls(today, today)}' href='{q(today, today)}'>今天</a>"
        f"<a class='{active_cls(today - timedelta(days=1), today - timedelta(days=1))}' href='{q(today - timedelta(days=1), today - timedelta(days=1))}'>昨天</a>"
        f"<a class='{active_cls(today - timedelta(days=6), today)}' href='{q(today - timedelta(days=6), today)}'>近 7 天</a>"
        f"<a class='{active_cls(today - timedelta(days=29), today)}' href='{q(today - timedelta(days=29), today)}'>近 30 天</a>"
    )

    date_heading = snap["start"] if snap["start"] == snap["end"] else f"{snap['start']} 至 {snap['end']}"
    grid_cls = "analytics-grid" if trend_card else "analytics-grid single"
    is_paused = bool(cfg.get("paused"))
    status_pill = (
        "<span class='hdr-pill paused' id='hdr-status'>已暂停统计</span>"
        if is_paused
        else "<span class='hdr-pill running' id='hdr-status'>记录中</span>"
    )

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Chrome 时间统计 · {date_heading}</title>
<style>
:root {{
  --bg: #f4f6f9;
  --surface: #ffffff;
  --border: #e5e9f0;
  --text: #0f172a;
  --text-2: #475569;
  --muted: #94a3b8;
  --study: #10b981;
  --study-soft: #ecfdf5;
  --study-txt: #047857;
  --game: #f43f5e;
  --game-soft: #fff1f2;
  --game-txt: #be123c;
  --video: #f59e0b;
  --video-soft: #fffbeb;
  --video-txt: #b45309;
  --system: #6366f1;
  --system-soft: #eef2ff;
  --system-txt: #4338ca;
  --other: #94a3b8;
  --other-soft: #f1f5f9;
  --other-txt: #475569;
}}
* {{ box-sizing: border-box; }}
body {{
  margin: 0;
  font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif;
  color: var(--text);
  background: var(--bg);
  -webkit-font-smoothing: antialiased;
}}
.container {{ max-width: 1040px; margin: 0 auto; padding: 28px 20px 48px; }}
.topbar {{
  display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
  gap: 16px; margin-bottom: 20px;
}}
.brand {{ display: flex; align-items: center; gap: 12px; }}
.brand h1 {{ margin: 0; font-size: 20px; font-weight: 700; letter-spacing: -0.02em; }}
.brand p {{ margin: 2px 0 0; font-size: 13px; color: var(--muted); font-variant-numeric: tabular-nums; }}
.controls {{ display: flex; flex-wrap: wrap; align-items: center; gap: 10px; }}
.quick-group {{
  display: inline-flex; background: #e9edf3; padding: 3px; border-radius: 10px; gap: 2px;
}}
.quick-btn {{
  padding: 6px 12px; font-size: 12.5px; font-weight: 600; color: var(--text-2);
  text-decoration: none; border-radius: 8px; transition: all 0.15s ease;
}}
.quick-btn:hover {{ color: var(--text); }}
.quick-btn.active {{
  background: var(--surface); color: var(--text);
  box-shadow: 0 1px 3px rgba(15, 23, 42, 0.08);
}}
.date-form {{ display: inline-flex; align-items: center; gap: 6px; font-size: 12.5px; color: var(--text-2); }}
.date-form input[type=date] {{
  border: 1px solid var(--border); background: var(--surface); border-radius: 8px;
  padding: 6px 8px; font-size: 12.5px; color: var(--text); font-family: inherit;
}}
.date-form button {{
  border: 0; background: var(--text); color: #fff; font-size: 12.5px; font-weight: 600;
  padding: 7px 14px; border-radius: 8px; cursor: pointer;
}}
.date-form button:hover {{ background: #1e293b; }}

.kpi-grid {{
  display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 12px; margin-bottom: 14px;
}}
.kpi {{
  background: var(--surface); border: 1px solid var(--border); border-radius: 14px;
  padding: 16px 18px; box-shadow: 0 1px 2px rgba(15, 23, 42, 0.03);
}}
.kpi-label {{
  display: flex; align-items: center; gap: 7px; font-size: 12.5px; font-weight: 600;
  color: var(--text-2); margin-bottom: 8px;
}}
.kpi-val {{
  font-size: 22px; font-weight: 700; letter-spacing: -0.02em; font-variant-numeric: tabular-nums;
  margin-bottom: 6px;
}}
.kpi-sub, .kpi-sub-row {{ font-size: 12px; color: var(--muted); margin-bottom: 8px; }}
.kpi-sub-row {{ display: flex; justify-content: space-between; }}

.dot {{ width: 8px; height: 8px; border-radius: 50%; display: inline-block; flex-shrink: 0; }}
.dot-study {{ background: var(--study); }}
.dot-game {{ background: var(--game); }}
.dot-video {{ background: var(--video); }}
.dot-system {{ background: var(--system); }}
.dot-other {{ background: var(--other); }}
.bar-track {{ height: 6px; background: #f1f5f9; border-radius: 999px; overflow: hidden; }}
.bar-fill {{ height: 100%; border-radius: 999px; }}
.bar-study {{ background: var(--study); }}
.bar-game {{ background: var(--game); }}
.bar-video {{ background: var(--video); }}
.bar-system {{ background: var(--system); }}
.bar-other {{ background: var(--other); }}

.analytics-grid {{
  display: grid; grid-template-columns: 440px 1fr; gap: 12px; margin-bottom: 14px;
}}
.analytics-grid.single {{ grid-template-columns: 1fr; }}
.card {{
  background: var(--surface); border: 1px solid var(--border); border-radius: 14px;
  padding: 18px 20px; margin-bottom: 14px; box-shadow: 0 1px 2px rgba(15, 23, 42, 0.03);
}}
.analytics-grid .card {{ margin-bottom: 0; }}
.card-head {{
  display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
  gap: 12px; margin-bottom: 14px;
}}
.card-title {{ margin: 0; font-size: 15px; font-weight: 700; }}
.card-sub {{ font-size: 12px; color: var(--muted); margin-top: 3px; }}

.donut-row {{ display: flex; align-items: center; gap: 20px; margin-top: 12px; }}
.donut-wrap {{ position: relative; width: 140px; height: 140px; flex-shrink: 0; }}
.donut-wrap svg {{ width: 140px; height: 140px; transform: rotate(-90deg); display: block; }}
.donut-center {{
  position: absolute; inset: 0; display: flex; flex-direction: column;
  align-items: center; justify-content: center; text-align: center;
}}
.donut-center span {{ font-size: 11px; color: var(--muted); }}
.donut-center b {{ font-size: 18px; font-weight: 700; font-variant-numeric: tabular-nums; margin-top: 2px; }}
.legend {{ flex: 1; display: flex; flex-direction: column; gap: 12px; min-width: 0; }}
.leg-top {{ display: flex; justify-content: space-between; align-items: baseline; gap: 8px; margin-bottom: 5px; font-size: 12.5px; }}
.leg-name {{ display: inline-flex; align-items: center; gap: 6px; font-weight: 600; color: var(--text-2); white-space: nowrap; flex-shrink: 0; }}
.leg-val {{ font-weight: 700; font-variant-numeric: tabular-nums; white-space: nowrap; }}
.leg-val em {{ font-style: normal; color: var(--muted); font-weight: 500; margin-left: 3px; }}

.chart-bars {{
  display: flex; align-items: flex-end; gap: 8px; height: 164px; margin-top: 16px;
  padding-top: 8px; overflow-x: auto;
}}
.col {{
  flex: 1; min-width: 24px; height: 100%; display: flex; flex-direction: column;
  align-items: center; justify-content: flex-end; gap: 6px;
}}
.stack {{
  width: 100%; max-width: 34px; flex: 1; display: flex; flex-direction: column;
  justify-content: flex-end; background: #f8fafc; border-radius: 6px; overflow: hidden;
}}
.seg {{ width: 100%; transition: opacity 0.15s ease; }}
.seg-study {{ background: var(--study); }}
.seg-game {{ background: var(--game); }}
.seg-video {{ background: var(--video); }}
.seg-system {{ background: var(--system); }}
.seg-other {{ background: var(--other); }}
.col:hover .seg {{ opacity: 0.82; }}
.col-label {{ font-size: 10.5px; color: var(--muted); font-variant-numeric: tabular-nums; white-space: nowrap; }}

.tools {{ display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }}
.pills {{ display: inline-flex; gap: 4px; }}
.pill {{
  border: 1px solid transparent; background: #f1f5f9; color: var(--text-2);
  font-size: 12px; font-weight: 600; padding: 5px 10px; border-radius: 999px; cursor: pointer;
}}
.pill.active {{ background: var(--text); color: #fff; }}
.pill.active[data-f=study] {{ background: var(--study-soft); color: var(--study-txt); border-color: #a7f3d0; }}
.pill.active[data-f=game] {{ background: var(--game-soft); color: var(--game-txt); border-color: #fecdd3; }}
.pill.active[data-f=video] {{ background: var(--video-soft); color: var(--video-txt); border-color: #fde68a; }}
.pill.active[data-f=system] {{ background: var(--system-soft); color: var(--system-txt); border-color: #c7d2fe; }}
.pill.active[data-f=other] {{ background: var(--other-soft); color: var(--other-txt); border-color: #cbd5e1; }}
.search {{
  border: 1px solid var(--border); border-radius: 8px; padding: 5px 10px;
  font-size: 12.5px; width: 190px; font-family: inherit;
}}
.search:focus {{ outline: none; border-color: #94a3b8; }}
.view-toggle {{
  display: inline-flex; background: #e9edf3; padding: 3px; border-radius: 9px; gap: 2px;
}}
.v-btn {{
  border: 0; background: transparent; color: var(--text-2); font-size: 12px; font-weight: 600;
  padding: 4px 10px; border-radius: 7px; cursor: pointer; white-space: nowrap;
}}
.v-btn.active {{ background: var(--surface); color: var(--text); box-shadow: 0 1px 2px rgba(15,23,42,.08); }}
.order-btn {{
  border: 1px solid var(--border); background: #fff; color: var(--text-2); font-size: 12px; font-weight: 600;
  padding: 4px 9px; border-radius: 7px; cursor: pointer; white-space: nowrap;
}}
.order-btn:hover {{ background: #f8fafc; color: var(--text); }}
.time-col {{ color: var(--text-2); font-weight: 600; font-size: 12.5px; }}

.table-wrap {{ width: 100%; overflow-x: auto; }}
table {{ width: 100%; border-collapse: collapse; font-size: 13.5px; table-layout: fixed; }}
th {{
  text-align: left; font-size: 11.5px; font-weight: 600; color: var(--muted);
  padding: 8px 10px; border-bottom: 1px solid var(--border); white-space: nowrap;
}}
td {{ padding: 11px 10px; border-bottom: 1px solid #f1f5f9; vertical-align: middle; overflow: hidden; }}
tr:last-child td {{ border-bottom: 0; }}
tr:hover td {{ background: #f8fafc; }}
.num {{ text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }}
.mono {{ font-variant-numeric: tabular-nums; white-space: nowrap; }}
.strong {{ font-weight: 700; }}
.study-txt {{ color: var(--study-txt); font-weight: 600; }}
.game-txt {{ color: var(--game-txt); font-weight: 600; }}
.video-txt {{ color: var(--video-txt); font-weight: 600; }}
.system-txt {{ color: var(--system-txt); font-weight: 600; }}
.other-txt {{ color: var(--other-txt); }}
.badge {{
  display: inline-flex; align-items: center; gap: 5px; font-size: 11.5px; font-weight: 600;
  padding: 3px 9px; border-radius: 999px; white-space: nowrap;
}}
.badge-study {{ background: var(--study-soft); color: var(--study-txt); }}
.badge-game {{ background: var(--game-soft); color: var(--game-txt); }}
.badge-video {{ background: var(--video-soft); color: var(--video-txt); }}
.badge-system {{ background: var(--system-soft); color: var(--system-txt); }}
.badge-other {{ background: var(--other-soft); color: var(--other-txt); }}
.cat-select {{
  border: 1px solid transparent; border-radius: 999px; padding: 3px 8px;
  font-size: 11.5px; font-weight: 600; font-family: inherit; cursor: pointer; outline: none;
}}
.cat-sel-study {{ background: var(--study-soft); color: var(--study-txt); }}
.cat-sel-game {{ background: var(--game-soft); color: var(--game-txt); }}
.cat-sel-video {{ background: var(--video-soft); color: var(--video-txt); }}
.cat-sel-system {{ background: var(--system-soft); color: var(--system-txt); }}
.cat-sel-other {{ background: var(--other-soft); color: var(--other-txt); }}
.qc-group {{ display: flex; flex-wrap: nowrap; gap: 4px; justify-content: flex-end; }}
.quick-cat {{
  border: 1px solid var(--border); background: #fff; font-size: 11px; font-weight: 600;
  padding: 3px 8px; border-radius: 999px; cursor: pointer; white-space: nowrap;
}}
.qc-study:hover {{ background: var(--study-soft); color: var(--study-txt); border-color: #a7f3d0; }}
.qc-game:hover {{ background: var(--game-soft); color: var(--game-txt); border-color: #fecdd3; }}
.qc-video:hover {{ background: var(--video-soft); color: var(--video-txt); border-color: #fde68a; }}
.qc-system:hover {{ background: var(--system-soft); color: var(--system-txt); border-color: #c7d2fe; }}
.item-main {{ min-width: 0; max-width: 580px; }}
.item-link, .item-title {{
  color: var(--text); font-weight: 500; text-decoration: none;
  display: block; white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
}}
.item-link:hover {{ color: #2563eb; text-decoration: underline; }}
.item-domain {{ font-size: 11.5px; color: var(--muted); margin-top: 2px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }}
.dur-cell {{ display: flex; flex-direction: column; align-items: flex-end; gap: 5px; font-weight: 600; }}
.mini-track {{ width: 96px; height: 4px; background: #f1f5f9; border-radius: 999px; overflow: hidden; }}
.mini-fill {{ height: 100%; border-radius: 999px; }}
.empty {{ text-align: center; padding: 36px 12px; color: var(--muted); }}

.hdr-pill {{
  font-size: 11px; font-weight: 600; padding: 2px 8px; border-radius: 999px; margin-left: 8px;
  vertical-align: middle;
}}
.hdr-pill.running {{ background: var(--study-soft); color: var(--study-txt); }}
.hdr-pill.paused {{ background: var(--game-soft); color: var(--game-txt); }}
.admin-btn {{
  display: inline-flex; align-items: center; gap: 5px;
  border: 1px solid var(--border); background: var(--surface); color: var(--text-2);
  font-size: 12.5px; font-weight: 600; padding: 6px 12px; border-radius: 8px; cursor: pointer;
}}
.admin-btn:hover {{ color: var(--text); border-color: #cbd5e1; background: #f8fafc; }}

/* Modal */
.modal-backdrop {{
  position: fixed; inset: 0; background: rgba(15, 23, 42, 0.45); backdrop-filter: blur(2px);
  display: flex; align-items: center; justify-content: center; padding: 16px; z-index: 100;
}}
.modal-backdrop[hidden] {{ display: none; }}
.modal {{
  width: 100%; max-width: 580px; max-height: 88vh; overflow-y: auto;
  background: var(--surface); border-radius: 16px; box-shadow: 0 24px 60px rgba(15, 23, 42, 0.25);
  border: 1px solid var(--border);
}}
.modal-head {{
  display: flex; align-items: center; justify-content: space-between;
  padding: 16px 20px; border-bottom: 1px solid var(--border);
}}
.modal-head h3 {{ margin: 0; font-size: 16px; font-weight: 700; }}
.modal-close {{
  border: 0; background: transparent; font-size: 20px; color: var(--muted); cursor: pointer;
  line-height: 1; padding: 2px 6px; border-radius: 6px;
}}
.modal-close:hover {{ background: #f1f5f9; color: var(--text); }}
.modal-body {{ padding: 18px 20px; }}
.m-tabs {{ display: flex; gap: 4px; background: #f1f5f9; padding: 3px; border-radius: 10px; margin-bottom: 16px; }}
.m-tab {{
  flex: 1; border: 0; background: transparent; padding: 7px 6px; font-size: 12.5px; font-weight: 600;
  color: var(--text-2); border-radius: 8px; cursor: pointer;
}}
.m-tab.active {{ background: var(--surface); color: var(--text); box-shadow: 0 1px 2px rgba(15,23,42,.08); }}
.field {{ margin-bottom: 12px; }}
.field label {{ display: block; font-size: 12px; font-weight: 600; color: var(--text-2); margin-bottom: 5px; }}
.field input[type=text], .field input[type=password], .field input[type=url],
.field input[type=number], .field input[type=time], .field input[type=date], .field textarea {{
  width: 100%; border: 1px solid var(--border); border-radius: 8px; padding: 8px 10px;
  font-size: 13px; font-family: inherit; color: var(--text); background: #fff;
}}
.field textarea {{ min-height: 68px; resize: vertical; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px; }}
.field-row {{ display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }}
.chk-row {{ display: flex; align-items: center; gap: 8px; font-size: 13px; font-weight: 600; margin-bottom: 12px; }}
.btn-primary {{
  border: 0; background: var(--text); color: #fff; font-size: 13px; font-weight: 600;
  padding: 8px 16px; border-radius: 8px; cursor: pointer;
}}
.btn-primary:hover {{ background: #1e293b; }}
.btn-danger {{
  border: 1px solid #fecdd3; background: var(--game-soft); color: var(--game-txt);
  font-size: 13px; font-weight: 600; padding: 8px 14px; border-radius: 8px; cursor: pointer;
}}
.btn-danger:hover {{ background: #ffe4e6; }}
.btn-soft {{
  border: 1px solid var(--border); background: #f8fafc; color: var(--text);
  font-size: 13px; font-weight: 600; padding: 8px 14px; border-radius: 8px; cursor: pointer;
}}
.btn-row {{ display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin-top: 8px; }}
.msg {{ font-size: 12.5px; margin-top: 10px; padding: 8px 10px; border-radius: 8px; }}
.msg.ok {{ background: var(--study-soft); color: var(--study-txt); }}
.msg.err {{ background: var(--game-soft); color: var(--game-txt); }}
.msg[hidden] {{ display: none; }}
.info-box {{
  background: #f8fafc; border: 1px solid var(--border); border-radius: 10px;
  padding: 12px 14px; font-size: 12.5px; color: var(--text-2); margin-bottom: 14px; line-height: 1.5;
}}
.divider {{ border: 0; border-top: 1px solid var(--border); margin: 16px 0; }}

@media (max-width: 860px) {{
  .kpi-grid {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }}
  .analytics-grid {{ grid-template-columns: 1fr; }}
}}
</style>
</head>
<body>
<div class="container">
  <header class="topbar">
    <div class="brand">
      {BRAND_SVG}
      <div>
        <h1>Chrome 时间统计报表{status_pill}</h1>
        <p>{date_heading}</p>
      </div>
    </div>
    <div class="controls">
      <div class="quick-group">{quick_links}</div>
      <form class="date-form" method="get">
        <input type="date" name="start" value="{snap['start']}">
        <span>至</span>
        <input type="date" name="end" value="{snap['end']}">
        <button type="submit">查看</button>
      </form>
      <button type="button" class="admin-btn" id="open-admin">🔒 管理设置</button>
    </div>
  </header>

  <section class="kpi-grid">{kpi_cards}</section>

  <section class="{grid_cls}">
    <div class="card">
      <div class="card-title">分类时间占比</div>
      <div class="donut-row">
        <div class="donut-wrap">
          <svg viewBox="0 0 152 152" width="152" height="152">
            <circle cx="76" cy="76" r="{r}" fill="none" stroke="#F1F5F9" stroke-width="18"/>
            {''.join(donut_arcs)}
          </svg>
          <div class="donut-center">
            <span>总计</span>
            <b>{_fmt_short(raw_total)}</b>
          </div>
        </div>
        <div class="legend">{legend_rows}</div>
      </div>
    </div>
    {trend_card}
  </section>

  <section class="card">
    <div class="card-head">
      <div>
        <h2 class="card-title">网页 / App 使用明细</h2>
        <div class="card-sub" id="detail-sub">按累计使用时长从高到低排序，点击标题可直接打开网页</div>
      </div>
      <div class="tools">
        <div class="view-toggle" role="group" aria-label="视图切换">
          <button type="button" class="v-btn active" data-view="duration">按时长</button>
          <button type="button" class="v-btn" data-view="time">按时间顺序</button>
        </div>
        <button type="button" class="order-btn" id="tl-order" hidden>↓ 最新在前</button>
        <div class="pills">
          <button type="button" class="pill active" data-f="all">全部</button>
          <button type="button" class="pill" data-f="study">学习工作</button>
          <button type="button" class="pill" data-f="game">游戏</button>
          <button type="button" class="pill" data-f="video">视频社交</button>
          <button type="button" class="pill" data-f="system">系统工具</button>
          <button type="button" class="pill" data-f="other">其他</button>
        </div>
        <input id="q" class="search" type="search" placeholder="搜索网页标题或域名…">
      </div>
    </div>
    <div class="table-wrap" id="wrap-duration">
      <table>
        <thead><tr><th style="width:96px">分类</th><th>网页 / 应用</th><th class="num" style="width:150px">使用时长</th></tr></thead>
        <tbody id="rows">{pages_body}</tbody>
      </table>
    </div>
    <div class="table-wrap" id="wrap-time" hidden>
      <table>
        <thead><tr><th style="width:146px">时间段</th><th style="width:96px">分类</th><th>网页 / 应用</th><th class="num" style="width:110px">持续时长</th></tr></thead>
        <tbody id="tl-rows">{timeline_body}</tbody>
      </table>
    </div>
  </section>

  {daily_table_card}
  {unknown_card}
</div>

<div id="admin-backdrop" class="modal-backdrop" hidden>
  <div class="modal" role="dialog" aria-modal="true" aria-labelledby="modal-title">
    <div class="modal-head">
      <h3 id="modal-title">管理设置</h3>
      <button type="button" class="modal-close" id="close-admin" aria-label="关闭">×</button>
    </div>
    <div class="modal-body">
      <!-- Auth Gate -->
      <div id="admin-auth" hidden>
        <div class="info-box" id="auth-hint"></div>
        <div class="field">
          <label for="auth-pwd">管理员密码</label>
          <input type="password" id="auth-pwd" placeholder="请输入管理员密码（至少 4 位）" autocomplete="current-password">
        </div>
        <div class="field" id="auth-pwd2-wrap" hidden>
          <label for="auth-pwd2">确认管理员密码</label>
          <input type="password" id="auth-pwd2" placeholder="再次输入密码" autocomplete="new-password">
        </div>
        <div class="btn-row">
          <button type="button" class="btn-primary" id="auth-submit">解锁</button>
        </div>
      </div>

      <!-- Unlocked Panel -->
      <div id="admin-panel" hidden>
        <div class="m-tabs">
          <button type="button" class="m-tab active" data-tab="ctrl">状态与控制</button>
          <button type="button" class="m-tab" data-tab="sync">云端同步</button>
          <button type="button" class="m-tab" data-tab="rules">分类规则</button>
          <button type="button" class="m-tab" data-tab="data">数据管理</button>
        </div>

        <div class="tab-pane" id="pane-ctrl">
          <div class="info-box">
            当前统计状态：<b id="ctrl-state">-</b><br>
            只有输入管理员密码解锁后，才能暂停/关闭统计、修改分类规则、删除数据或修改同步配置。
          </div>
          <div class="btn-row">
            <button type="button" class="btn-primary" id="btn-toggle-pause">暂停统计</button>
            <button type="button" class="btn-danger" id="btn-shutdown">关闭后台服务</button>
            <button type="button" class="btn-soft" id="btn-logout">锁定退出</button>
          </div>
          <hr class="divider">
          <div class="field-row">
            <div class="field"><label>原密码</label><input type="password" id="pw-old"></div>
            <div class="field"><label>新密码（至少 4 位）</label><input type="password" id="pw-new"></div>
          </div>
          <button type="button" class="btn-soft" id="btn-change-pw">修改管理员密码</button>
        </div>

        <div class="tab-pane" id="pane-sync" hidden>
          <div class="info-box" id="sync-status-box">尚未配置跨设备同步。</div>
          <label class="chk-row"><input type="checkbox" id="sync-enabled"> 启用自动同步到管理员服务器 / 云端</label>
          <div class="field">
            <label>同步接收地址（POST JSON）</label>
            <input type="url" id="sync-url" placeholder="https://你的服务器/api/sync">
          </div>
          <div class="field-row">
            <div class="field"><label>设备 ID（英文/数字）</label><input type="text" id="sync-dev-id" placeholder="eric-mac"></div>
            <div class="field"><label>设备名称（显示给管理员）</label><input type="text" id="sync-dev-name" placeholder="Eric 的 Mac"></div>
          </div>
          <div class="field">
            <label>访问 Token（Bearer，可留空）</label>
            <input type="text" id="sync-token" placeholder="与管理员服务器一致的密钥">
          </div>
          <div class="field-row">
            <div class="field"><label>定时同步间隔（分钟）</label><input type="number" id="sync-interval" min="5" max="1440" value="15"></div>
            <div class="field"><label>每日固定同步时间</label><input type="time" id="sync-daily-time" value="23:55"></div>
          </div>
          <div class="btn-row">
            <button type="button" class="btn-primary" id="btn-save-sync">保存同步设置</button>
            <button type="button" class="btn-soft" id="btn-sync-now">立即同步一次</button>
          </div>
        </div>

        <div class="tab-pane" id="pane-rules" hidden>
          <div class="info-box">每行填写一个域名、关键词或应用名，保存后立即生效（无需重启）。</div>
          <div class="field-row">
            <div class="field"><label>学习工作域名</label><textarea id="r-study-domains"></textarea></div>
            <div class="field"><label>游戏域名</label><textarea id="r-game-domains"></textarea></div>
          </div>
          <div class="field-row">
            <div class="field"><label>学习工作标题关键词</label><textarea id="r-study-kw"></textarea></div>
            <div class="field"><label>游戏标题关键词</label><textarea id="r-game-kw"></textarea></div>
          </div>
          <div class="field-row">
            <div class="field"><label>学习工作 App（macOS）</label><textarea id="r-study-apps"></textarea></div>
            <div class="field"><label>游戏 App（macOS）</label><textarea id="r-game-apps"></textarea></div>
          </div>
          <div class="field-row">
            <div class="field"><label>视频社交域名</label><textarea id="r-video-domains"></textarea></div>
            <div class="field"><label>系统工具域名</label><textarea id="r-system-domains"></textarea></div>
          </div>
          <div class="field-row">
            <div class="field"><label>视频社交 App（macOS）</label><textarea id="r-video-apps"></textarea></div>
            <div class="field"><label>系统工具 App（macOS）</label><textarea id="r-system-apps"></textarea></div>
          </div>
          <button type="button" class="btn-primary" id="btn-save-rules">保存分类规则</button>
        </div>

        <div class="tab-pane" id="pane-data" hidden>
          <div class="field">
            <label>删除指定日期的记录</label>
            <div class="btn-row">
              <input type="date" id="del-day" value="{today.isoformat()}" style="width:auto">
              <button type="button" class="btn-danger" id="btn-del-day">删除该日记录</button>
            </div>
          </div>
          <hr class="divider">
          <div class="info-box">清空全部历史数据后无法恢复，建议先同步或备份。</div>
          <button type="button" class="btn-danger" id="btn-del-all">清空全部历史数据</button>
        </div>
      </div>

      <div id="admin-msg" class="msg" hidden></div>
    </div>
  </div>
</div>

<script>
const pills = document.querySelectorAll('.pill');
const search = document.getElementById('q');
const items = document.querySelectorAll('.page-item');
const tlItems = document.querySelectorAll('.tl-item');
const vBtns = document.querySelectorAll('.v-btn');
const wrapDuration = document.getElementById('wrap-duration');
const wrapTime = document.getElementById('wrap-time');
const tlOrderBtn = document.getElementById('tl-order');
const tlBody = document.getElementById('tl-rows');
const detailSub = document.getElementById('detail-sub');
let activeCat = 'all';
let tlNewestFirst = true;
function applyFilter() {{
  const kw = (search.value || '').trim().toLowerCase();
  for (const tr of [...items, ...tlItems]) {{
    const okCat = activeCat === 'all' || tr.dataset.cat === activeCat;
    const okKw = !kw || (tr.dataset.search || '').includes(kw);
    tr.style.display = (okCat && okKw) ? '' : 'none';
  }}
}}
function sortTimeline() {{
  const rows = [...tlBody.querySelectorAll('.tl-item')];
  if (!rows.length) return;
  rows.sort((a, b) => {{
    const da = Number(a.dataset.ts || 0), db = Number(b.dataset.ts || 0);
    return tlNewestFirst ? (db - da) : (da - db);
  }});
  rows.forEach(r => tlBody.appendChild(r));
  tlOrderBtn.textContent = tlNewestFirst ? '↓ 最新在前' : '↑ 最早在前';
}}
vBtns.forEach(btn => btn.addEventListener('click', () => {{
  const isTime = btn.dataset.view === 'time';
  vBtns.forEach(x => x.classList.toggle('active', x === btn));
  wrapDuration.hidden = isTime;
  wrapTime.hidden = !isTime;
  tlOrderBtn.hidden = !isTime;
  detailSub.textContent = isTime
    ? '按实际使用时间段顺序展示，连续停留会自动合并'
    : '按累计使用时长从高到低排序，点击标题可直接打开网页';
}}));
tlOrderBtn.addEventListener('click', () => {{
  tlNewestFirst = !tlNewestFirst;
  sortTimeline();
}});
pills.forEach(p => p.addEventListener('click', () => {{
  activeCat = p.dataset.f;
  pills.forEach(x => x.classList.toggle('active', x === p));
  applyFilter();
}}));
search.addEventListener('input', applyFilter);

// Admin Settings Modal
const backdrop = document.getElementById('admin-backdrop');
const authBox = document.getElementById('admin-auth');
const panelBox = document.getElementById('admin-panel');
const msgBox = document.getElementById('admin-msg');
let adminState = {{ password_set: false, authenticated: false, paused: false }};

function showMsg(text, ok) {{
  msgBox.textContent = text;
  msgBox.className = 'msg ' + (ok ? 'ok' : 'err');
  msgBox.hidden = false;
}}
function clearMsg() {{ msgBox.hidden = true; }}

async function api(url, method='GET', body=null) {{
  const opts = {{ method, headers: {{}}, credentials: 'same-origin' }};
  if (body !== null) {{
    opts.headers['Content-Type'] = 'application/json';
    opts.body = JSON.stringify(body);
  }}
  const res = await fetch(url, opts);
  const data = await res.json().catch(() => ({{}}));
  return {{ ok: res.ok, status: res.status, data }};
}}

function updateHeaderStatus(paused) {{
  const el = document.getElementById('hdr-status');
  if (el) {{
    el.textContent = paused ? '已暂停统计' : '记录中';
    el.className = 'hdr-pill ' + (paused ? 'paused' : 'running');
  }}
  const cs = document.getElementById('ctrl-state');
  if (cs) cs.textContent = paused ? '已暂停（不记录新时长）' : '运行中（正常统计）';
  const bp = document.getElementById('btn-toggle-pause');
  if (bp) bp.textContent = paused ? '恢复统计' : '暂停统计';
}}

async function refreshModal() {{
  clearMsg();
  const r = await api('/api/status');
  if (!r.ok) return showMsg('无法读取状态', false);
  adminState = r.data;
  updateHeaderStatus(adminState.paused);
  if (adminState.authenticated) {{
    authBox.hidden = true;
    panelBox.hidden = false;
    loadSyncAndRules();
  }} else {{
    panelBox.hidden = true;
    authBox.hidden = false;
    document.getElementById('auth-pwd').value = '';
    document.getElementById('auth-pwd2').value = '';
    if (!adminState.password_set) {{
      document.getElementById('auth-hint').textContent = '首次使用，请先设置管理员密码。设置后，暂停/关闭服务、改规则、删数据与同步配置均需验证该密码。';
      document.getElementById('auth-pwd2-wrap').hidden = false;
      document.getElementById('auth-submit').textContent = '设置密码并解锁';
    }} else {{
      document.getElementById('auth-hint').textContent = '请输入管理员密码以解锁管理操作。';
      document.getElementById('auth-pwd2-wrap').hidden = true;
      document.getElementById('auth-submit').textContent = '解锁';
    }}
  }}
}}

async function loadSyncAndRules() {{
  const [rs, rr] = await Promise.all([api('/api/admin/sync/config'), api('/api/admin/rules')]);
  if (rs.ok) {{
    const sc = rs.data;
    document.getElementById('sync-enabled').checked = !!sc.enabled;
    document.getElementById('sync-url').value = sc.endpoint_url || '';
    document.getElementById('sync-dev-id').value = sc.device_id || '';
    document.getElementById('sync-dev-name').value = sc.device_name || '';
    document.getElementById('sync-token').value = sc.token || '';
    document.getElementById('sync-interval').value = sc.interval_minutes || 15;
    document.getElementById('sync-daily-time').value = sc.daily_sync_time || '23:55';
    const box = document.getElementById('sync-status-box');
    if (sc.last_sync_ts) {{
      box.textContent = '上次同步：' + sc.last_sync_ts + ' · ' + (sc.last_sync_status === 'ok' ? '成功' : ('失败（' + (sc.last_sync_error || '未知错误') + '）'));
    }} else {{
      box.textContent = '尚未执行过同步。可填写管理员服务器地址（如 http://服务器IP:8767/api/sync）。';
    }}
  }}
  if (rr.ok) {{
    const rules = rr.data;
    document.getElementById('r-study-domains').value = (rules.study_domains || []).join('\\n');
    document.getElementById('r-game-domains').value = (rules.game_domains || []).join('\\n');
    document.getElementById('r-study-kw').value = (rules.study_title_keywords || []).join('\\n');
    document.getElementById('r-game-kw').value = (rules.game_title_keywords || []).join('\\n');
    document.getElementById('r-study-apps').value = (rules.study_apps || []).join('\\n');
    document.getElementById('r-game-apps').value = (rules.game_apps || []).join('\\n');
    document.getElementById('r-video-domains').value = (rules.video_domains || []).join('\\n');
    document.getElementById('r-system-domains').value = (rules.system_domains || []).join('\\n');
    document.getElementById('r-video-apps').value = (rules.video_apps || []).join('\\n');
    document.getElementById('r-system-apps').value = (rules.system_apps || []).join('\\n');
  }}
}}

document.getElementById('open-admin').addEventListener('click', () => {{
  backdrop.hidden = false;
  refreshModal();
}});
document.getElementById('close-admin').addEventListener('click', () => backdrop.hidden = true);
backdrop.addEventListener('click', (e) => {{ if (e.target === backdrop) backdrop.hidden = true; }});

document.querySelectorAll('.m-tab').forEach(btn => btn.addEventListener('click', () => {{
  clearMsg();
  document.querySelectorAll('.m-tab').forEach(b => b.classList.toggle('active', b === btn));
  document.querySelectorAll('.tab-pane').forEach(p => p.hidden = p.id !== 'pane-' + btn.dataset.tab);
}}));

document.getElementById('auth-submit').addEventListener('click', async () => {{
  const pwd = document.getElementById('auth-pwd').value;
  if (!adminState.password_set) {{
    const pwd2 = document.getElementById('auth-pwd2').value;
    if (pwd.length < 4) return showMsg('密码至少 4 位', false);
    if (pwd !== pwd2) return showMsg('两次输入的密码不一致', false);
    const r = await api('/api/admin/setup', 'POST', {{ password: pwd }});
    if (!r.ok) return showMsg(r.data.error || '设置失败', false);
    await refreshModal();
    showMsg('管理员密码已设置并解锁', true);
  }} else {{
    const r = await api('/api/admin/login', 'POST', {{ password: pwd }});
    if (!r.ok) return showMsg(r.data.error || '密码错误', false);
    await refreshModal();
  }}
}});

document.getElementById('btn-toggle-pause').addEventListener('click', async () => {{
  const r = await api('/api/admin/pause', 'POST', {{ paused: !adminState.paused }});
  if (!r.ok) return showMsg(r.data.error || '操作失败', false);
  adminState.paused = r.data.paused;
  updateHeaderStatus(adminState.paused);
  showMsg(adminState.paused ? '已暂停统计' : '已恢复正常统计', true);
}});

document.getElementById('btn-shutdown').addEventListener('click', async () => {{
  if (!confirm('确认关闭本机统计服务？关闭后将停止记录网页时间。')) return;
  const r = await api('/api/admin/shutdown', 'POST', {{}});
  if (!r.ok) return showMsg(r.data.error || '操作失败', false);
  showMsg('后台服务正在关闭…', true);
}});

document.getElementById('btn-logout').addEventListener('click', async () => {{
  await api('/api/admin/logout', 'POST', {{}});
  refreshModal();
}});

document.getElementById('btn-change-pw').addEventListener('click', async () => {{
  const old_password = document.getElementById('pw-old').value;
  const new_password = document.getElementById('pw-new').value;
  const r = await api('/api/admin/password', 'POST', {{ old_password, new_password }});
  if (!r.ok) return showMsg(r.data.error || '修改失败', false);
  document.getElementById('pw-old').value = '';
  document.getElementById('pw-new').value = '';
  showMsg('管理员密码已更新', true);
}});

document.getElementById('btn-save-sync').addEventListener('click', async () => {{
  const payload = {{
    enabled: document.getElementById('sync-enabled').checked,
    endpoint_url: document.getElementById('sync-url').value.trim(),
    device_id: document.getElementById('sync-dev-id').value.trim(),
    device_name: document.getElementById('sync-dev-name').value.trim(),
    token: document.getElementById('sync-token').value.trim(),
    interval_minutes: Number(document.getElementById('sync-interval').value) || 15,
    daily_sync_time: document.getElementById('sync-daily-time').value.trim() || '23:55',
  }};
  const r = await api('/api/admin/sync/config', 'POST', payload);
  if (!r.ok) return showMsg(r.data.error || '保存失败', false);
  showMsg('同步配置已保存', true);
}});

document.getElementById('btn-sync-now').addEventListener('click', async () => {{
  showMsg('正在同步…', true);
  const r = await api('/api/admin/sync/now', 'POST', {{}});
  await loadSyncAndRules();
  if (!r.ok || !r.data.ok) return showMsg('同步失败：' + (r.data.error || '请检查地址和密钥'), false);
  showMsg('同步成功！时间：' + r.data.last_sync_ts, true);
}});

const lines = id => document.getElementById(id).value.split(/\\r?\\n/).map(s => s.trim()).filter(Boolean);
document.getElementById('btn-save-rules').addEventListener('click', async () => {{
  const r = await api('/api/admin/rules', 'POST', {{
    study_domains: lines('r-study-domains'),
    game_domains: lines('r-game-domains'),
    study_title_keywords: lines('r-study-kw'),
    game_title_keywords: lines('r-game-kw'),
    study_apps: lines('r-study-apps'),
    game_apps: lines('r-game-apps'),
    video_domains: lines('r-video-domains'),
    system_domains: lines('r-system-domains'),
    video_apps: lines('r-video-apps'),
    system_apps: lines('r-system-apps'),
  }});
  if (!r.ok) return showMsg(r.data.error || '保存失败', false);
  showMsg('分类规则已保存并立即生效', true);
}});

document.getElementById('btn-del-day').addEventListener('click', async () => {{
  const day = document.getElementById('del-day').value;
  if (!day || !confirm('确认删除 ' + day + ' 的所有记录？')) return;
  const r = await api('/api/admin/data/delete', 'POST', {{ day }});
  if (!r.ok) return showMsg(r.data.error || '删除失败', false);
  showMsg('已删除 ' + day + ' 记录，刷新页面可查看最新统计', true);
}});

document.getElementById('btn-del-all').addEventListener('click', async () => {{
  if (!confirm('警告：确定要清空全部历史数据吗？此操作无法撤销。')) return;
  const r = await api('/api/admin/data/delete', 'POST', {{ all: true }});
  if (!r.ok) return showMsg(r.data.error || '清空失败', false);
  showMsg('已清空全部历史数据，刷新页面生效', true);
}});

// One-click manual classification (inline dropdown & unknown quick buttons)
async function manualClassify(cat, url, domain, revertEl) {{
  const r = await api('/api/admin/classify', 'POST', {{ category: cat, url, domain }});
  if (r.status === 401) {{
    if (revertEl && revertEl.dataset.prev) revertEl.value = revertEl.dataset.prev;
    backdrop.hidden = false;
    await refreshModal();
    showMsg('请先输入管理员密码解锁，再手动修改分类', false);
    return;
  }}
  if (!r.ok) {{
    if (revertEl && revertEl.dataset.prev) revertEl.value = revertEl.dataset.prev;
    alert('分类失败：' + (r.data.error || '未知错误'));
    return;
  }}
  location.reload();
}}
document.querySelectorAll('.cat-select').forEach(sel => {{
  sel.addEventListener('change', () => manualClassify(sel.value, sel.dataset.url, sel.dataset.domain, sel));
}});
document.querySelectorAll('.quick-cat').forEach(btn => {{
  btn.addEventListener('click', () => manualClassify(btn.dataset.cat, btn.dataset.url, btn.dataset.domain, null));
}});
</script>
</body>
</html>"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send_json(self, code, payload, extra_headers=None):
        out = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(out)))
        if extra_headers:
            for k, v in extra_headers:
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(out)

    def _read_json(self):
        length = int(self.headers.get("Content-Length", 0) or 0)
        if length <= 0:
            return {}
        return json.loads(self.rfile.read(length) or b"{}")

    def _session_token(self):
        hdr = self.headers.get("X-Admin-Token")
        if hdr:
            return hdr.strip()
        raw_cookie = self.headers.get("Cookie", "")
        if not raw_cookie:
            return ""
        c = SimpleCookie()
        try:
            c.load(raw_cookie)
        except Exception:
            return ""
        morsel = c.get("ct_admin")
        return morsel.value if morsel else ""

    def _is_authed(self):
        return security.check_session(self._session_token())

    def _require_admin(self):
        if not self._is_authed():
            self._send_json(401, {"error": "请先输入管理员密码解锁"})
            return False
        return True

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            body = self._read_json()
        except Exception:
            return self._send_json(400, {"error": "无效的 JSON 请求"})

        if path == "/event":
            return self._send_json(200, record(body))

        if path == "/api/admin/setup":
            with lock:
                if cfg.get("admin_password"):
                    return self._send_json(400, {"error": "管理员密码已设置，请直接登录"})
                pwd = str(body.get("password") or "")
                if len(pwd) < 4:
                    return self._send_json(400, {"error": "密码至少 4 位"})
                cfg["admin_password"] = security.hash_password(pwd)
                security.save_config(CONFIG_PATH, cfg)
            tok = security.create_session()
            cookie = f"ct_admin={tok}; HttpOnly; SameSite=Lax; Path=/; Max-Age={security.SESSION_TTL}"
            return self._send_json(200, {"ok": True}, [("Set-Cookie", cookie)])

        if path == "/api/admin/login":
            pwd = str(body.get("password") or "")
            with lock:
                rec = cfg.get("admin_password")
            if not rec:
                return self._send_json(400, {"error": "尚未设置管理员密码"})
            if not security.verify_password(pwd, rec):
                return self._send_json(401, {"error": "管理员密码错误"})
            tok = security.create_session()
            cookie = f"ct_admin={tok}; HttpOnly; SameSite=Lax; Path=/; Max-Age={security.SESSION_TTL}"
            return self._send_json(200, {"ok": True}, [("Set-Cookie", cookie)])

        if path == "/api/admin/logout":
            security.revoke_session(self._session_token())
            cookie = "ct_admin=; HttpOnly; SameSite=Lax; Path=/; Max-Age=0"
            return self._send_json(200, {"ok": True}, [("Set-Cookie", cookie)])

        if path == "/api/admin/password":
            if not self._require_admin():
                return
            old_pw = str(body.get("old_password") or "")
            new_pw = str(body.get("new_password") or "")
            if len(new_pw) < 4:
                return self._send_json(400, {"error": "新密码至少 4 位"})
            with lock:
                if not security.verify_password(old_pw, cfg.get("admin_password")):
                    return self._send_json(401, {"error": "原密码错误"})
                cfg["admin_password"] = security.hash_password(new_pw)
                security.save_config(CONFIG_PATH, cfg)
            return self._send_json(200, {"ok": True})

        if path == "/api/admin/pause":
            if not self._require_admin():
                return
            global prev
            paused = bool(body.get("paused"))
            with lock:
                cfg["paused"] = paused
                if paused:
                    prev = None
                security.save_config(CONFIG_PATH, cfg)
            return self._send_json(200, {"ok": True, "paused": paused})

        if path == "/api/admin/game_limit":
            if not self._require_admin():
                return
            with lock:
                gl = cfg.setdefault("game_limit", {"enabled": False, "limit_minutes": 60})
                gl["enabled"] = bool(body.get("enabled"))
                try:
                    gl["limit_minutes"] = max(1, min(720, int(body.get("limit_minutes") or 60)))
                except (TypeError, ValueError):
                    gl["limit_minutes"] = 60
                security.save_config(CONFIG_PATH, cfg)
                out = dict(gl)
            return self._send_json(200, {"ok": True, "game_limit": out})

        if path == "/api/admin/shutdown":
            if not self._require_admin():
                return
            self._send_json(200, {"ok": True, "message": "shutting down"})
            if server_ref is not None:
                threading.Thread(target=server_ref.shutdown, daemon=True).start()
            return

        if path == "/api/admin/classify":
            if not self._require_admin():
                return
            try:
                added = classifier.add_manual_rule(
                    category=str(body.get("category") or ""),
                    url=str(body.get("url") or ""),
                    domain=str(body.get("domain") or ""),
                    app=str(body.get("app") or ""),
                )
                reclassified = reclassify_all_data()
            except Exception as e:
                return self._send_json(400, {"error": str(e)})
            return self._send_json(200, {"ok": True, "added": added, "reclassified_days": reclassified})

        if path == "/api/admin/rules":
            if not self._require_admin():
                return
            try:
                updated = classifier.save_rules(body)
                reclassified = reclassify_all_data()
            except Exception as e:
                return self._send_json(400, {"error": str(e)})
            return self._send_json(200, {"ok": True, "rules": updated, "reclassified_days": reclassified})

        if path == "/api/admin/data/delete":
            if not self._require_admin():
                return
            try:
                res = delete_data(day_iso=body.get("day"), clear_all=bool(body.get("all")))
            except Exception as e:
                return self._send_json(400, {"error": str(e)})
            return self._send_json(200, res)

        if path == "/api/admin/sync/config":
            if not self._require_admin():
                return
            with lock:
                sc = cfg["sync"]
                sc["enabled"] = bool(body.get("enabled"))
                sc["endpoint_url"] = str(body.get("endpoint_url") or "").strip()
                sc["device_id"] = str(body.get("device_id") or sc.get("device_id") or "device-1").strip()
                sc["device_name"] = str(body.get("device_name") or sc.get("device_name") or sc["device_id"]).strip()
                sc["token"] = str(body.get("token") or "").strip()
                try:
                    sc["interval_minutes"] = max(5, min(1440, int(body.get("interval_minutes") or 15)))
                except (TypeError, ValueError):
                    sc["interval_minutes"] = 15
                sc["daily_sync_time"] = str(body.get("daily_sync_time") or "23:55").strip()[:5]
                security.save_config(CONFIG_PATH, cfg)
                out = dict(sc)
            return self._send_json(200, {"ok": True, "sync": out})

        if path == "/api/admin/sync/now":
            if not self._require_admin():
                return
            res = sync_once()
            return self._send_json(200, res)

        return self._send_json(404, {"error": "Not found"})

    def do_GET(self):
        parsed = urlparse(self.path)
        qs = parse_qs(parsed.query)

        def _d(name):
            try:
                return date.fromisoformat(qs[name][0])
            except Exception:
                return None

        if parsed.path == "/api/status":
            with lock:
                sc = cfg.get("sync", {})
                payload = {
                    "password_set": bool(cfg.get("admin_password")),
                    "authenticated": self._is_authed(),
                    "paused": bool(cfg.get("paused")),
                    "sync_enabled": bool(sc.get("enabled")),
                    "last_sync_ts": sc.get("last_sync_ts"),
                    "last_sync_status": sc.get("last_sync_status"),
                }
            return self._send_json(200, payload)

        if parsed.path == "/api/admin/rules":
            if not self._require_admin():
                return
            return self._send_json(200, classifier.RULES)

        if parsed.path == "/api/admin/sync/config":
            if not self._require_admin():
                return
            with lock:
                out = dict(cfg.get("sync", {}))
            return self._send_json(200, out)

        if parsed.path == "/api/today":
            with lock:
                out = json.dumps(_save(), ensure_ascii=False).encode()
            ctype = "application/json; charset=utf-8"
        elif parsed.path == "/api/range":
            today = date.today()
            out = json.dumps(aggregate_range(_d("start") or today,
                                             _d("end") or today),
                             ensure_ascii=False).encode()
            ctype = "application/json; charset=utf-8"
        else:
            out = dashboard(_d("start"), _d("end")).encode()
            ctype = "text/html; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)


def poll_running_games():
    """Fallback for root LaunchDaemons (no GUI System Events access):
    detect active game app processes via `ps` with zero OS permission popups.
    """
    game_markers = [
        ("EpicGamesLauncher", "Epic Games Launcher"),
        ("FortniteClient", "Fortnite"),
        ("Roblox", "Roblox"),
        ("Minecraft", "Minecraft"),
        ("steam_osx", "Steam"),
        ("LagoFast", "LagoFast"),
        ("Foldit", "Foldit"),
        ("LeagueOfLegends", "League of Legends"),
        ("GenshinImpact", "Genshin Impact"),
        ("Battle.net", "Battle.net"),
    ]
    while True:
        try:
            out = subprocess.run(["ps", "-ax", "-o", "comm="], capture_output=True,
                                 text=True, timeout=4).stdout
            for needle, app_name in game_markers:
                if needle.lower() in out.lower():
                    record({"app": app_name, "title": app_name, "ts": time.time(), "idle": False})
                    break
        except Exception:
            pass
        time.sleep(5)


def poll_frontmost_app():
    """macOS: count non-Chrome foreground apps (games, Word, etc.)."""
    script = ('tell application "System Events" to get name of first process '
              'whose frontmost is true')
    while True:
        try:
            app = subprocess.run(["osascript", "-e", script], capture_output=True,
                                 text=True, timeout=4).stdout.strip()
            if app and app != "Google Chrome":
                record({"app": app, "title": app, "ts": time.time(), "idle": False})
        except Exception:
            pass
        time.sleep(5)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--apps", action="store_true", help="also track frontmost Mac app")
    ap.add_argument("--port", type=int, default=8766)
    ap.add_argument("--set-password", action="store_true", help="set or reset admin password via terminal")
    args = ap.parse_args()
    if args.set_password:
        pw = getpass.getpass("请输入新的管理员密码（至少 4 位）: ")
        if len(pw) < 4:
            print("错误：密码至少 4 位")
            raise SystemExit(1)
        pw2 = getpass.getpass("请再次输入确认: ")
        if pw != pw2:
            print("错误：两次密码不一致")
            raise SystemExit(1)
        cfg["admin_password"] = security.hash_password(pw)
        security.save_config(CONFIG_PATH, cfg)
        print("管理员密码已保存到", CONFIG_PATH)
        raise SystemExit(0)
    if args.apps and platform.system() == "Darwin":
        threading.Thread(target=poll_frontmost_app, daemon=True).start()
        threading.Thread(target=poll_running_games, daemon=True).start()
    reclassify_all_data()
    threading.Thread(target=sync_worker, daemon=True).start()
    print(f"Chrome time agent on http://127.0.0.1:{args.port}/")
    server_ref = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    server_ref.serve_forever()
