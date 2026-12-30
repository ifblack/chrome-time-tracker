"""Classify a Chrome page (or Mac app) into 5 categories:
study (学习工作) / game (游戏娱乐) / video (视频社交) / system (系统工具) / other (其他).

Priority:
1. System local tools (127.0.0.1 / localhost / Finder / Installer, etc.)
2. Explicit game domain / app
3. Explicit study/work domain / app
4. Title keywords (splits same-domain sites like YouTube/Bilibili accurately)
5. Video/social domain / app / shorts path
6. Other (low confidence -> appears in unknown list for one-click manual labeling)
"""
import json
import os
from urllib.parse import urlparse

_HERE = os.path.dirname(os.path.abspath(__file__))
_RULES_PATH = os.path.join(_HERE, "rules.json")
with open(_RULES_PATH, encoding="utf-8") as f:
    RULES = json.load(f)

ALL_RULE_KEYS = (
    "game_apps",
    "game_domains",
    "game_title_keywords",
    "study_apps",
    "study_domains",
    "study_title_keywords",
    "video_apps",
    "video_domains",
    "video_title_keywords",
    "system_apps",
    "system_domains",
)

CAT_TO_KEYS = {
    "study": ("study_domains", "study_apps"),
    "game": ("game_domains", "game_apps"),
    "video": ("video_domains", "video_apps"),
    "system": ("system_domains", "system_apps"),
}


def reload_rules():
    global RULES
    with open(_RULES_PATH, encoding="utf-8") as f:
        RULES = json.load(f)
    return RULES


def save_rules(new_rules: dict):
    global RULES
    cleaned = {}
    for key in ALL_RULE_KEYS:
        val = new_rules.get(key, RULES.get(key, []))
        if not isinstance(val, list):
            raise ValueError(f"{key} must be a list of strings")
        seen = set()
        items = []
        for x in val:
            s = str(x).strip()
            if s and s.lower() not in seen:
                seen.add(s.lower())
                items.append(s)
        cleaned[key] = items
    tmp = _RULES_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cleaned, f, ensure_ascii=False, indent=2)
    os.replace(tmp, _RULES_PATH)
    RULES = cleaned
    return RULES


def add_manual_rule(category: str, url: str = "", domain: str = "", app: str = ""):
    """Assign a domain or app manually to a category, removing it from other categories."""
    if category not in ("study", "game", "video", "system", "other"):
        raise ValueError("Invalid category")

    is_web = bool(url and url.startswith(("http://", "https://")))
    target = ""
    if is_web:
        target = _domain_of(url) or (domain or "").lower().removeprefix("www.")
        kind_idx = 0  # *_domains
    else:
        target = (app or domain or url or "").strip()
        kind_idx = 1  # *_apps

    if not target:
        raise ValueError("Missing domain or app name")

    updated = {k: list(RULES.get(k, [])) for k in ALL_RULE_KEYS}
    # Remove target from all categories' matching list first
    for keys in CAT_TO_KEYS.values():
        key = keys[kind_idx]
        updated[key] = [x for x in updated[key] if x.lower() != target.lower()]

    if category != "other":
        add_key = CAT_TO_KEYS[category][kind_idx]
        updated[add_key].append(target)

    save_rules(updated)
    return {"target": target, "kind": "domain" if kind_idx == 0 else "app", "category": category}


def _domain_of(url):
    try:
        host = urlparse(url).hostname or ""
    except Exception:
        return ""
    return host.lower().removeprefix("www.")


def _domain_match(domain, listed):
    return domain == listed or domain.endswith("." + listed)


def classify(url="", title="", app=""):
    title_l = (title or "").lower()
    if app and app != "Google Chrome":
        if app in RULES.get("game_apps", []):
            return {"category": "game", "reason": f"app:{app}", "confidence": "high"}
        if app in RULES.get("study_apps", []):
            return {"category": "study", "reason": f"app:{app}", "confidence": "high"}
        if app in RULES.get("system_apps", []):
            return {"category": "system", "reason": f"app:{app}", "confidence": "high"}
        if app in RULES.get("video_apps", []):
            return {"category": "video", "reason": f"app:{app}", "confidence": "high"}
        return {"category": "other", "reason": f"app:{app}", "confidence": "low"}

    domain = _domain_of(url)
    for d in RULES.get("system_domains", []):
        if _domain_match(domain, d):
            return {"category": "system", "reason": f"domain:{d}", "confidence": "high"}
    for d in RULES.get("game_domains", []):
        if _domain_match(domain, d):
            return {"category": "game", "reason": f"domain:{d}", "confidence": "high"}
    for d in RULES.get("study_domains", []):
        if _domain_match(domain, d):
            return {"category": "study", "reason": f"domain:{d}", "confidence": "high"}

    path = urlparse(url).path.lower() if url else ""
    if "/shorts" in path:
        return {"category": "video", "reason": "short-video", "confidence": "high"}

    # Split mixed-content sites (YouTube/Bilibili) by title keywords BEFORE fallback video domain
    study_hits = [k for k in RULES.get("study_title_keywords", []) if k.lower() in title_l]
    game_hits = [k for k in RULES.get("game_title_keywords", []) if k.lower() in title_l]
    if study_hits and len(study_hits) > len(game_hits):
        return {"category": "study", "reason": "title:" + ",".join(study_hits), "confidence": "medium"}
    if game_hits and len(game_hits) > len(study_hits):
        return {"category": "game", "reason": "title:" + ",".join(game_hits), "confidence": "medium"}

    video_hits = [k for k in RULES.get("video_title_keywords", []) if k.lower() in title_l]
    if video_hits:
        return {"category": "video", "reason": "title:" + ",".join(video_hits), "confidence": "medium"}

    for d in RULES.get("video_domains", []):
        if _domain_match(domain, d):
            return {"category": "video", "reason": f"domain:{d}", "confidence": "medium"}

    return {"category": "other", "reason": "no-rule-matched", "confidence": "low"}
