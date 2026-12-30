[中文](README.md) | **English**

# Chrome Time Tracker (v1.0.0 Standalone)

A **local-first, zero-dependency** Chrome extension that tracks how much time you spend on every website—with **optional self-hosted cloud sync**.

Automatically splits browsing into **7 categories**: **Study / Work / Games / Video / Social / System Tools / Other**. Even on mixed-content platforms like YouTube or Bilibili, title keywords separate lectures from gaming videos.

- **Landing Page & Privacy Policy**: https://ifblack.github.io/chrome-time-tracker/
- **Download Latest Release**: https://github.com/ifblack/chrome-time-tracker/releases/latest

---

## Features
- **Zero Python / Standalone MV3 Extension**: Stores data locally in `chrome.storage.local`. Nothing is uploaded by default. Works on Chrome, Edge, and Brave across Windows, macOS, and Linux.
- **7 Smart Categories + Same-Site Title Splitting**:
  - **Study** (courses, docs, research, lectures)
  - **Work** (dev tools, design, AI assistants, `localhost` workspaces)
  - **Games** (gaming sites, walkthroughs, streams)
  - **Video** (YouTube/Bilibili non-study/non-game videos, Shorts, streaming)
  - **Social** (X/Twitter, Reddit, Instagram, Discord, Xiaohongshu, Weibo)
  - **System Tools** (`chrome://`, `127.0.0.1`, system utilities)
  - **Other** (uncategorized pages ready for one-click assignment)
- **Duration & Timeline Views**: Switch between ranked totals and chronological merged session timelines in both the popup and full dashboard.
- **One-Click Manual Classification**: Reclassify any website inline or from the uncategorized list—rules update and all history is recalculated immediately.
- **Bilingual UI (`中文` / `EN`)**: One-click language toggle synced across popup and dashboard.
- **Admin Password Lock**: Salted PBKDF2-SHA256 password protects pausing, rule edits, data deletion, and cloud sync settings.
- **Backup & Export**: Multi-file JSON backup import/export and CSV report export (UTF-8 BOM).
- **Optional Self-Hosted Sync**: Disabled by default. Enable in Admin Settings to sync daily summaries to your own `admin_server.py` or any `POST JSON + Bearer Token` endpoint.

---

## Quick Install

### Option 1: From GitHub Release (Recommended)
1. Download `Chrome时间统计-v1.0.0-WebStore.zip` from [Releases](https://github.com/ifblack/chrome-time-tracker/releases/latest) and unzip it.
2. Open `chrome://extensions` in Chrome and turn on **Developer Mode** (top-right).
3. Drag the unzipped folder directly into the extensions page (or click **Load unpacked**).

### Option 2: Load from Source
Load the `extension/` directory in this repository directly via `chrome://extensions`.

---

## Optional: Self-Hosted Multi-Device Admin Server

Run on your Mac, home server, or VPS (Python stdlib only, zero external dependencies):

```bash
python3 agent/admin_server.py --port 8767 --token YOUR_SECRET_TOKEN --admin-password YOUR_WEB_PASSWORD
```

- **Sync endpoint**: `POST http://YOUR_HOST:8767/api/sync` (`Authorization: Bearer YOUR_SECRET_TOKEN`)
- **Admin web UI**: `http://YOUR_HOST:8767/` (protected by `--admin-password`; defaults to `--token` if omitted)
- **Client setup**: Open Dashboard → **🔒 Admin → Cloud Sync**, enable sync, and enter your endpoint URL, device ID, device name, and token.

> For remote setups without a public IP, consider **Tailscale**. On a public VPS, put **Caddy** in front for automatic HTTPS.

---

## Optional: macOS Desktop App Companion
To also track non-Chrome macOS apps (e.g., `Steam`, `Roblox`, `Finder`, `VS Code`), run:
```bash
python3 agent/agent.py --apps
```

---

## Privacy
All data stays locally in `chrome.storage.local` by default. Only active tab **domain, title, and elapsed time** are recorded—**page content, passwords, and form inputs are never read or collected**. Data is only sent externally if an admin unlocks settings, enables Cloud Sync, and explicitly grants origin permission for your chosen server.

## License
[MIT License](LICENSE)
