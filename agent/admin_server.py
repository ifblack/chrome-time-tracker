"""Standalone Admin Sync Receiver & Multi-Device Dashboard (stdlib only).

Run on admin's Mac / home server / VPS:
    python3 admin_server.py --port 8767 --token your-secret-token

Each client agent.py posts daily summaries to:
    POST http://<admin-host>:8767/api/sync
    Authorization: Bearer your-secret-token

Admin views all synced devices at:
    http://<admin-host>:8767/
"""
import argparse
import base64
import html
import json
import os
import re
import secrets
import threading
import time
from collections import defaultdict
from datetime import date, timedelta
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib import request as urlrequest
from urllib.parse import urlparse, parse_qs, urlencode

from classifier import classify

HERE = os.path.dirname(os.path.abspath(__file__))
ADMIN_DATA_DIR = os.path.join(os.path.dirname(HERE), "admin_data")
ADGUARD_CFG_PATH = os.path.join(ADMIN_DATA_DIR, "adguard.json")
os.makedirs(ADMIN_DATA_DIR, exist_ok=True)


def load_adguard_cfg():
    default = {
        "url": "http://192.168.51.48:8177",
        "username": "",
        "password": "",
        "client": "",
    }
    if not os.path.exists(ADGUARD_CFG_PATH):
        return default
    try:
        raw = json.load(open(ADGUARD_CFG_PATH, encoding="utf-8"))
        if isinstance(raw, dict):
            default.update(raw)
    except Exception:
        pass
    return default


def save_adguard_cfg(cfg_dict):
    tmp = ADGUARD_CFG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg_dict, f, ensure_ascii=False, indent=2)
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, ADGUARD_CFG_PATH)


def fetch_adguard_logs():
    ac = load_adguard_cfg()
    base = (ac.get("url") or "").rstrip("/")
    if not base or not ac.get("username") or not ac.get("password"):
        return {"configured": False, "items": [], "error": ""}
    params = {"limit": "200"}
    client = (ac.get("client") or "").strip()
    if client:
        params["search"] = client
    url = f"{base}/control/querylog?{urlencode(params)}"
    token = base64.b64encode(f"{ac['username']}:{ac['password']}".encode("utf-8")).decode("ascii")
    req = urlrequest.Request(url, headers={"Authorization": f"Basic {token}"})
    try:
        with urlrequest.urlopen(req, timeout=6) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        return {"configured": True, "items": [], "error": str(e)[:120]}

    raw_items = data.get("data") or []
    items = []
    seen = set()
    for row in raw_items:
        q = row.get("question") or {}
        dom = str(q.get("name") or "").rstrip(".")
        if not dom:
            continue
        cli = str(row.get("client") or "")
        if client and client.lower() not in cli.lower() and client.lower() not in str(row.get("client_info", {}).get("name", "")).lower():
            continue
        # Deduplicate repeated DNS lookups of same domain per minute for readability
        ts_str = str(row.get("time") or "")
        hm = ts_str[11:16] if len(ts_str) >= 16 else ts_str
        key = (hm, dom, cli)
        if key in seen:
            continue
        seen.add(key)
        cat = classify(f"https://{dom}/", dom)["category"]
        items.append({
            "time": hm,
            "domain": dom,
            "client": row.get("client_info", {}).get("name") or cli,
            "category": cat,
            "reason": row.get("reason") or "",
        })
        if len(items) >= 60:
            break
    return {"configured": True, "items": items, "error": ""}

_lock = threading.Lock()
SYNC_TOKEN = ""
ADMIN_PASSWORD = ""
_SESSIONS = {}  # token -> expiry timestamp
SESSION_TTL = 12 * 3600


def _safe_id(raw: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]", "-", (raw or "device-1").strip())
    return cleaned[:48] or "device-1"


def _device_dir(device_id: str) -> str:
    return os.path.join(ADMIN_DATA_DIR, _safe_id(device_id))


def save_sync_payload(payload: dict):
    device_id = _safe_id(payload.get("device_id") or "device-1")
    device_name = str(payload.get("device_name") or device_id)[:60]
    summary = payload.get("summary") or {}
    day_iso = str(payload.get("day") or summary.get("day") or date.today().isoformat())
    date.fromisoformat(day_iso)  # validate strictly

    ddir = _device_dir(device_id)
    with _lock:
        os.makedirs(ddir, exist_ok=True)
        meta_path = os.path.join(ddir, "meta.json")
        meta = {
            "device_id": device_id,
            "device_name": device_name,
            "last_synced_at": str(payload.get("synced_at") or ""),
            "last_day": day_iso,
            "paused": bool(payload.get("paused")),
        }
        with open(meta_path, "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=2)
        day_path = os.path.join(ddir, f"summary-{day_iso}.json")
        with open(day_path, "w", encoding="utf-8") as f:
            json.dump(summary, f, ensure_ascii=False, indent=2)
    return meta


def list_devices():
    devices = []
    if not os.path.isdir(ADMIN_DATA_DIR):
        return devices
    for entry in sorted(os.listdir(ADMIN_DATA_DIR)):
        ddir = os.path.join(ADMIN_DATA_DIR, entry)
        meta_path = os.path.join(ddir, "meta.json")
        if os.path.isdir(ddir) and os.path.exists(meta_path):
            try:
                devices.append(json.load(open(meta_path, encoding="utf-8")))
            except Exception:
                continue
    return devices


def load_device_range(device_id: str, start: date, end: date):
    if start > end:
        start, end = end, start
    ddir = _device_dir(device_id)
    totals_r, pages_r, timeline_r, days = defaultdict(float), defaultdict(float), [], []
    cur = start
    while cur <= end:
        iso = cur.isoformat()
        path = os.path.join(ddir, f"summary-{iso}.json")
        day_totals = {}
        if os.path.exists(path):
            try:
                snap = json.load(open(path, encoding="utf-8"))
                for c, s in snap.get("totals_seconds", {}).items():
                    totals_r[c] += float(s)
                    day_totals[c] = round(float(s))
                for pg in snap.get("pages", []):
                    key = (pg["category"], pg["url"], pg["domain"], pg["title"])
                    pages_r[key] += float(pg["seconds"])
                for seg in snap.get("timeline", []):
                    if isinstance(seg, dict):
                        timeline_r.append({**seg, "day": iso})
            except Exception:
                pass
        days.append({"day": iso, "totals_seconds": day_totals})
        cur += timedelta(days=1)
    timeline_r.sort(key=lambda s: float(s.get("start", 0)))
    return {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "days": days,
        "totals_seconds": {c: round(v) for c, v in totals_r.items()},
        "pages": [
            {"category": c, "url": u, "domain": d, "title": t, "seconds": round(v)}
            for (c, u, d, t), v in sorted(pages_r.items(), key=lambda x: -x[1])[:50]
        ],
        "timeline": timeline_r[-300:],
    }


def _fmt(sec):
    sec = max(0, round(sec or 0))
    if sec < 60:
        return f"{sec} 秒"
    h, m = sec // 3600, (sec % 3600) // 60
    if h > 0:
        return f"{h} 小时 {m} 分钟" if m > 0 else f"{h} 小时"
    return f"{m} 分钟"


def render_adguard_card():
    ac = load_adguard_cfg()
    res = fetch_adguard_logs()
    labels = {"study": "学习工作", "game": "游戏", "video": "视频社交", "system": "系统工具", "other": "其他"}
    if res.get("error"):
        status = f"<div style='color:#be123c;background:#fff1f2;padding:8px 10px;border-radius:8px;font-size:12.5px;margin:10px 0'>连接 AdGuard Home 失败：{html.escape(res['error'])}</div>"
    elif res.get("configured"):
        status = f"<div style='color:#047857;background:#ecfdf5;padding:8px 10px;border-radius:8px;font-size:12.5px;margin:10px 0'>已连接 {html.escape(ac['url'])}（显示最近 {len(res['items'])} 条域名记录）</div>"
    else:
        status = "<div style='color:#475569;background:#f8fafc;padding:8px 10px;border-radius:8px;font-size:12.5px;margin:10px 0'>填入 AdGuard Home 账号密码后，可在这里统一查看 iPhone 等全屋设备的 DNS 域名记录。</div>"

    rows = "".join(
        f"<tr><td class='mono' style='width:68px;color:#64748b'>{html.escape(it['time'])}</td>"
        f"<td style='width:88px'><span class='badge badge-{it['category']}'>{labels.get(it['category'], '其他')}</span></td>"
        f"<td>{html.escape(it['domain'])}</td>"
        f"<td style='width:140px;color:#64748b;font-size:12px'>{html.escape(it['client'])}</td></tr>"
        for it in res.get("items") or []
    )
    table = (
        f"<table style='margin-top:10px'><thead><tr><th>时间</th><th>分类</th><th>访问域名</th><th>设备</th></tr></thead><tbody>{rows}</tbody></table>"
        if rows else ""
    )
    return f"""<div class="card">
<h3 style="margin:0 0 6px">📱 AdGuard Home DNS 记录（iPhone / 全屋设备）</h3>
{status}
<form method="post" action="/api/adguard/config" style="display:flex;flex-wrap:wrap;gap:8px;align-items:center">
  <input type="url" name="url" value="{html.escape(ac['url'], quote=True)}" placeholder="http://192.168.51.48:8177" style="flex:1;min-width:190px;padding:7px 9px;border:1px solid #e5e9f0;border-radius:8px">
  <input type="text" name="username" value="{html.escape(ac['username'], quote=True)}" placeholder="AdGuard 用户名" style="width:130px;padding:7px 9px;border:1px solid #e5e9f0;border-radius:8px">
  <input type="password" name="password" value="" placeholder="{'已保存(留空不改)' if ac['password'] else 'AdGuard 密码'}" style="width:130px;padding:7px 9px;border:1px solid #e5e9f0;border-radius:8px">
  <input type="text" name="client" value="{html.escape(ac['client'], quote=True)}" placeholder="筛选设备IP/名称(可选)" style="width:165px;padding:7px 9px;border:1px solid #e5e9f0;border-radius:8px">
  <button type="submit" style="border:0;background:#0f172a;color:#fff;padding:7px 14px;border-radius:8px;font-weight:600;cursor:pointer">保存并拉取</button>
</form>
{table}
</div>"""


def render_admin_page(selected_device=None, start=None, end=None):
    devices = list_devices()
    today = date.today()
    start = start or (today - timedelta(days=6))
    end = end or today

    if not devices:
        return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>管理员总览 · Chrome 时间统计</title>
<style>*{{box-sizing:border-box}}body{{font-family:-apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif;background:#f4f6f9;color:#0f172a;margin:0;padding:36px 20px}}
.wrap{{max-width:960px;margin:0 auto}}.card{{background:#fff;border:1px solid #e5e9f0;border-radius:16px;padding:24px;margin-bottom:14px}}
table{{width:100%;border-collapse:collapse;font-size:13px}}th,td{{padding:8px;border-bottom:1px solid #f1f5f9;text-align:left}}.mono{{white-space:nowrap;font-variant-numeric:tabular-nums}}
.badge{{font-size:11px;font-weight:600;padding:2px 8px;border-radius:999px;white-space:nowrap}}
.badge-study{{background:#ecfdf5;color:#047857}}.badge-game{{background:#fff1f2;color:#be123c}}.badge-video{{background:#fffbeb;color:#b45309}}.badge-system{{background:#eef2ff;color:#4338ca}}.badge-other{{background:#f1f5f9;color:#475569}}
code{{background:#f1f5f9;padding:2px 6px;border-radius:6px;font-size:13px}}</style></head>
<body><div class="wrap"><div class="card" style="text-align:center"><h2>管理员总览</h2>
<p style="color:#64748b">暂未收到任何设备同步的数据。</p>
<p style="font-size:13px;color:#475569;line-height:1.7">请在客户端的「管理设置 → 云端同步」中填入本机地址：<br><code>http://本服务器IP:端口/api/sync</code></p>
</div>{render_adguard_card()}</div></body></html>"""

    dev_ids = {d["device_id"] for d in devices}
    if not selected_device or selected_device not in dev_ids:
        selected_device = devices[0]["device_id"]

    snap = load_device_range(selected_device, start, end)
    tot = snap["totals_seconds"]
    s_sec, g_sec, v_sec, sy_sec, o_sec = (
        tot.get("study", 0), tot.get("game", 0), tot.get("video", 0), tot.get("system", 0), tot.get("other", 0)
    )
    all_sec = s_sec + g_sec + v_sec + sy_sec + o_sec

    dev_tabs = "".join(
        f"<a class='dev-tab{' active' if d['device_id'] == selected_device else ''}' "
        f"href='/?device={html.escape(d['device_id'], quote=True)}&start={snap['start']}&end={snap['end']}'>"
        f"<b>{html.escape(d['device_name'])}</b>"
        f"<small>{'已暂停' if d.get('paused') else '同步于 ' + html.escape(d.get('last_synced_at', '-')[-8:])}</small></a>"
        for d in devices
    )

    labels = {"study": "学习工作", "game": "游戏", "video": "视频社交", "system": "系统工具", "other": "其他"}
    page_rows = "".join(
        f"<tr><td><span class='badge badge-{p['category']}'>{labels[p['category']]}</span></td>"
        f"<td>{html.escape(p['title'] or p['url'])}<br><small style='color:#94a3b8'>{html.escape(p['domain'])}</small></td>"
        f"<td class='num'>{_fmt(p['seconds'])}</td></tr>"
        for p in snap["pages"]
    ) or "<tr><td colspan='3' style='text-align:center;color:#94a3b8;padding:24px'>该时间段暂无记录</td></tr>"

    multi_day = len(snap["days"]) > 1
    tl_rows = "".join(
        f"<tr><td class='mono' style='width:140px;color:#475569'>{html.escape((seg.get('day', '')[5:] + ' ' if multi_day and seg.get('day') else '') + (seg.get('start_hm') or '') + (' – ' + seg['end_hm'] if seg.get('end_hm') and seg.get('end_hm') != seg.get('start_hm') else ''))}</td>"
        f"<td style='width:88px'><span class='badge badge-{seg.get('category', 'other')}'>{labels.get(seg.get('category', 'other'), '其他')}</span></td>"
        f"<td>{html.escape(seg.get('title') or seg.get('url') or '')}<br><small style='color:#94a3b8'>{html.escape(seg.get('domain') or '')}</small></td>"
        f"<td class='num' style='width:100px'>{_fmt(seg.get('seconds', 0))}</td></tr>"
        for seg in reversed(snap.get("timeline") or [])
    ) or "<tr><td colspan='4' style='text-align:center;color:#94a3b8;padding:24px'>暂无按时间顺序的记录</td></tr>"

    day_rows = "".join(
        f"<tr><td class='mono'>{d['day']}</td>"
        f"<td class='num' style='color:#047857'>{_fmt(d['totals_seconds'].get('study', 0))}</td>"
        f"<td class='num' style='color:#be123c'>{_fmt(d['totals_seconds'].get('game', 0))}</td>"
        f"<td class='num'>{_fmt(d['totals_seconds'].get('other', 0))}</td>"
        f"<td class='num'><b>{_fmt(sum(d['totals_seconds'].values()))}</b></td></tr>"
        for d in reversed(snap["days"])
    )

    def q(a, b):
        return f"/?device={html.escape(selected_device, quote=True)}&start={a.isoformat()}&end={b.isoformat()}"

    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>管理员总览 · Chrome 时间统计</title>
<style>
*{{box-sizing:border-box}}body{{margin:0;background:#f4f6f9;color:#0f172a;font-family:-apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif}}
.wrap{{max-width:1020px;margin:0 auto;padding:28px 20px 48px}}
.top{{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:12px;margin-bottom:16px}}
h1{{margin:0;font-size:20px}}
.quick a{{padding:6px 11px;border-radius:8px;text-decoration:none;color:#475569;font-size:12.5px;font-weight:600;background:#e9edf3;margin-left:4px}}
.dev-bar{{display:flex;flex-wrap:wrap;gap:10px;margin-bottom:16px}}
.dev-tab{{display:flex;flex-direction:column;gap:2px;background:#fff;border:1px solid #e5e9f0;border-radius:12px;padding:10px 14px;text-decoration:none;color:#0f172a;min-width:150px}}
.dev-tab.active{{border-color:#0f172a;box-shadow:0 0 0 1px #0f172a}}
.dev-tab small{{color:#94a3b8;font-size:11.5px}}
.kpis{{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin-bottom:14px}}
.card{{background:#fff;border:1px solid #e5e9f0;border-radius:14px;padding:16px 18px;margin-bottom:14px}}
.kpi-l{{font-size:12.5px;color:#475569;font-weight:600}}.kpi-v{{font-size:21px;font-weight:700;margin-top:6px}}
table{{width:100%;border-collapse:collapse;font-size:13px}}th,td{{padding:9px 8px;border-bottom:1px solid #f1f5f9;text-align:left}}
.num{{text-align:right;white-space:nowrap;font-variant-numeric:tabular-nums}}.mono{{white-space:nowrap;font-variant-numeric:tabular-nums}}
.badge{{font-size:11px;font-weight:600;padding:2px 8px;border-radius:999px;white-space:nowrap}}
.badge-study{{background:#ecfdf5;color:#047857}}.badge-game{{background:#fff1f2;color:#be123c}}.badge-video{{background:#fffbeb;color:#b45309}}.badge-system{{background:#eef2ff;color:#4338ca}}.badge-other{{background:#f1f5f9;color:#475569}}
@media(max-width:780px){{.kpis{{grid-template-columns:repeat(2,1fr)}}}}
</style></head><body><div class="wrap">
<div class="top"><div><h1>管理员总览 · 多设备同步报表</h1>
<div style="color:#94a3b8;font-size:12.5px;margin-top:3px">{snap['start']} 至 {snap['end']}</div></div>
<div class="quick"><a href="{q(today, today)}">今天</a><a href="{q(today - timedelta(days=1), today - timedelta(days=1))}">昨天</a>
<a href="{q(today - timedelta(days=6), today)}">近 7 天</a><a href="{q(today - timedelta(days=29), today)}">近 30 天</a></div></div>
<div class="dev-bar">{dev_tabs}</div>
<div class="kpis">
<div class="card"><div class="kpi-l">总使用时长</div><div class="kpi-v">{_fmt(all_sec)}</div></div>
<div class="card"><div class="kpi-l">学习工作</div><div class="kpi-v" style="color:#047857">{_fmt(s_sec)}</div></div>
<div class="card"><div class="kpi-l">游戏娱乐</div><div class="kpi-v" style="color:#be123c">{_fmt(g_sec)}</div></div>
<div class="card"><div class="kpi-l">视频社交</div><div class="kpi-v" style="color:#b45309">{_fmt(v_sec)}</div></div>
<div class="card"><div class="kpi-l">系统工具 / 其他</div><div class="kpi-v">{_fmt(sy_sec + o_sec)}</div></div>
</div>
<div class="card"><h3 style="margin:0 0 10px">每日明细</h3>
<table><thead><tr><th>日期</th><th class="num">学习工作</th><th class="num">游戏娱乐</th><th class="num">其他</th><th class="num">合计</th></tr></thead>
<tbody>{day_rows}</tbody></table></div>
<div class="card"><div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px">
<h3 style="margin:0">网页 / 应用使用明细</h3>
<div style="display:inline-flex;background:#e9edf3;padding:2px;border-radius:8px;gap:2px">
<button type="button" id="b-dur" onclick="showTab('dur')" style="border:0;background:#fff;padding:4px 10px;border-radius:6px;font-weight:600;font-size:12px;cursor:pointer">按时长</button>
<button type="button" id="b-tl" onclick="showTab('tl')" style="border:0;background:transparent;padding:4px 10px;border-radius:6px;font-weight:600;font-size:12px;color:#475569;cursor:pointer">按时间顺序</button>
</div></div>
<table id="t-dur"><thead><tr><th>分类</th><th>网页 / 应用</th><th class="num">时长</th></tr></thead>
<tbody>{page_rows}</tbody></table>
<table id="t-tl" style="display:none"><thead><tr><th>时间段</th><th>分类</th><th>网页 / 应用</th><th class="num">持续时长</th></tr></thead>
<tbody>{tl_rows}</tbody></table></div>
{render_adguard_card()}
<script>
function showTab(w){{
  document.getElementById('t-dur').style.display = w==='dur'?'':'none';
  document.getElementById('t-tl').style.display = w==='tl'?'':'none';
  document.getElementById('b-dur').style.background = w==='dur'?'#fff':'transparent';
  document.getElementById('b-tl').style.background = w==='tl'?'#fff':'transparent';
}}
</script>
</div></body></html>"""


def render_login_page(error_msg=""):
    err = f"<div style='color:#be123c;background:#fff1f2;padding:8px 10px;border-radius:8px;font-size:13px;margin-bottom:12px'>{html.escape(error_msg)}</div>" if error_msg else ""
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>管理员登录 · Chrome 时间统计</title>
<style>
*{{box-sizing:border-box}}body{{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;background:#f4f6f9;color:#0f172a;font-family:-apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif;padding:16px}}
.card{{width:100%;max-width:380px;background:#fff;border:1px solid #e5e9f0;border-radius:16px;padding:28px 26px;box-shadow:0 8px 30px rgba(15,23,42,.06)}}
h2{{margin:0 0 6px;font-size:19px}}p{{margin:0 0 18px;font-size:13px;color:#64748b}}
input{{width:100%;border:1px solid #e5e9f0;border-radius:9px;padding:10px 12px;font-size:14px;margin-bottom:12px}}
button{{width:100%;border:0;background:#0f172a;color:#fff;font-size:14px;font-weight:600;padding:10px;border-radius:9px;cursor:pointer}}
</style></head><body><div class="card">
<h2>管理员总览登录</h2><p>输入管理员密码以查看已同步设备的使用情况。</p>{err}
<form method="post" action="/login">
<input type="password" name="password" placeholder="管理员密码" autofocus required>
<button type="submit">登录</button>
</form></div></body></html>"""


class AdminHandler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send_json(self, code, payload):
        out = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def _send_html(self, code, text, extra_headers=None):
        body = text.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        if extra_headers:
            for k, v in extra_headers:
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _session_tok(self):
        raw = self.headers.get("Cookie", "")
        if not raw:
            return ""
        c = SimpleCookie()
        try:
            c.load(raw)
        except Exception:
            return ""
        return c["ct_admin_srv"].value if "ct_admin_srv" in c else ""

    def _is_logged_in(self):
        if not ADMIN_PASSWORD:
            return True
        tok = self._session_tok()
        if not tok:
            return False
        now = time.time()
        with _lock:
            exp = _SESSIONS.get(tok)
            if not exp or exp < now:
                _SESSIONS.pop(tok, None)
                return False
            return True

    def do_POST(self):
        path = urlparse(self.path).path
        length = int(self.headers.get("Content-Length", 0) or 0)
        raw_body = self.rfile.read(length) or b""

        if path == "/login":
            qs = parse_qs(raw_body.decode("utf-8", errors="replace"))
            pw = (qs.get("password") or [""])[0]
            if not ADMIN_PASSWORD or secrets.compare_digest(pw, ADMIN_PASSWORD):
                tok = secrets.token_urlsafe(32)
                with _lock:
                    _SESSIONS[tok] = time.time() + SESSION_TTL
                self.send_response(302)
                self.send_header("Set-Cookie", f"ct_admin_srv={tok}; HttpOnly; SameSite=Lax; Path=/; Max-Age={SESSION_TTL}")
                self.send_header("Location", "/")
                self.end_headers()
                return
            return self._send_html(401, render_login_page("密码错误，请重试"))

        if path == "/logout":
            tok = self._session_tok()
            with _lock:
                _SESSIONS.pop(tok, None)
            self.send_response(302)
            self.send_header("Set-Cookie", "ct_admin_srv=; HttpOnly; SameSite=Lax; Path=/; Max-Age=0")
            self.send_header("Location", "/")
            self.end_headers()
            return

        if path == "/api/adguard/config":
            if not self._is_logged_in():
                return self._send_html(401, render_login_page("请先登录"))
            qs = parse_qs(raw_body.decode("utf-8", errors="replace"))
            cur = load_adguard_cfg()
            pw_in = (qs.get("password") or [""])[0]
            updated = {
                "url": ((qs.get("url") or [cur["url"]])[0]).strip().rstrip("/"),
                "username": ((qs.get("username") or [""])[0]).strip(),
                "password": pw_in if pw_in else cur.get("password", ""),
                "client": ((qs.get("client") or [""])[0]).strip(),
            }
            save_adguard_cfg(updated)
            self.send_response(302)
            self.send_header("Location", "/")
            self.end_headers()
            return

        if path != "/api/sync":
            return self._send_json(404, {"error": "Not found"})
        if SYNC_TOKEN:
            auth = self.headers.get("Authorization", "")
            if auth != f"Bearer {SYNC_TOKEN}":
                return self._send_json(401, {"error": "Invalid token"})
        try:
            payload = json.loads(raw_body or b"{}")
            meta = save_sync_payload(payload)
        except Exception as e:
            return self._send_json(400, {"error": str(e)})
        return self._send_json(200, {"ok": True, "device": meta})

    def do_GET(self):
        parsed = urlparse(self.path)
        qs = parse_qs(parsed.query)

        if not self._is_logged_in():
            if parsed.path.startswith("/api/"):
                return self._send_json(401, {"error": "Unauthorized"})
            return self._send_html(200, render_login_page())

        def _d(name):
            try:
                return date.fromisoformat(qs[name][0])
            except Exception:
                return None

        if parsed.path == "/api/devices":
            return self._send_json(200, {"devices": list_devices()})
        html_out = render_admin_page(
            selected_device=(qs.get("device") or [None])[0],
            start=_d("start"),
            end=_d("end"),
        )
        return self._send_html(200, html_out)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8767)
    ap.add_argument("--token", default="", help="Bearer token required for /api/sync")
    ap.add_argument("--admin-password", default="", help="Password to view the admin web UI (defaults to --token if set)")
    args = ap.parse_args()
    SYNC_TOKEN = args.token.strip()
    ADMIN_PASSWORD = (args.admin_password or args.token).strip()
    print(f"Admin sync server listening on http://{args.host}:{args.port}/ (web login: {'ON' if ADMIN_PASSWORD else 'OFF'})")
    ThreadingHTTPServer((args.host, args.port), AdminHandler).serve_forever()
