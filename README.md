**中文** | [English](README.en.md)

# Chrome 时间统计（v1.0.0 独立版）

- **中英文宣传页 & 隐私政策**：https://ifblack.github.io/chrome-time-tracker/
- **下载最新安装包**：https://github.com/ifblack/chrome-time-tracker/releases/latest

**默认纯本地、零依赖、按需激活云端同步**的 Chrome 网页使用时间统计插件。
自动把网页分为 **学习 / 工作 / 游戏 / 视频 / 社交 / 系统工具 / 其他** 七大类；支持同站（如 YouTube / B站）按标题关键词拆分内容，提供**时间顺序流水**、**一键手动分类**、**中英文切换**与**管理员密码锁**。

---

## 核心功能
- **纯浏览器独立运行（零 Python 依赖）**：数据保存在 `chrome.storage.local`，默认**不上传任何数据**，Windows / macOS / Linux 全平台 Chrome / Edge / Brave 通用。
- **7 大分类 + 同站内容拆分**：
  - 学习（课程、学术、讲座、习题等）
  - 工作（开发、设计、AI 工具、`localhost` 工作台等）
  - 游戏（游戏网站、游戏实况/直播/攻略等）
  - 视频（非学习/非游戏的 YouTube/B站、Shorts、抖音、Netflix 等）
  - 社交（X/Twitter、Reddit、Instagram、Discord、小红书、微博、知乎等）
  - 系统工具（`chrome://`、`127.0.0.1`、Apple/iCloud 等）
  - 其他（未命中规则的网页进入「待分类」，点一下即可归类并自动重算历史）
- **按时长 & 按时间顺序双视图**：弹窗与完整报表均支持切换，连续停留自动合并为时间段。
- **一键中英文切换**：弹窗与报表页右上角 `EN` / `中文` 按钮，偏好自动同步。
- **管理员密码保护**：PBKDF2-SHA256 加盐哈希存储；未解锁前禁止暂停统计、修改分类规则、删除数据及修改同步配置。
- **数据备份与导出**：内置 JSON 全量备份/恢复与 CSV 报表导出。
- **可选云端同步**：默认关闭；开启后可定时/每日向自建 `admin_server.py` 或任何兼容 `POST JSON + Bearer Token` 的云端接口同步每日汇总。

---

## 快速安装（推荐）

### 方式一：本地直接加载（开发者模式）
1. Chrome 打开 `chrome://extensions` → 打开右上角 **开发者模式**；
2. 点击 **加载已解压的扩展程序**（或直接把 `extension/` 文件夹拖进去），选择本项目的 `extension/` 目录；
3. 点击工具栏圆环图标即可查看当天统计，点 **「完整报表」** 打开内置 `dashboard.html`。

### 方式二：上传 Chrome 网上应用店（一键安装）
- 可直接上传打包好的 `dist/Chrome时间统计-v1.0.0-WebStore.zip`（建议前期先选择 **不公开列出 / Unlisted**，仅持有链接的用户可安装）。

---

## 可选：部署管理员跨设备同步服务器

在管理员电脑、家里主机或云服务器上运行（Python 标准库，零依赖）：

```bash
python3 agent/admin_server.py --port 8767 --token 你的密钥 --admin-password 网页登录密码
```

- **同步接收接口**：`POST http://服务器地址:8767/api/sync`（带 `Authorization: Bearer 你的密钥`）
- **管理员查看网页**：`http://服务器地址:8767/`（需输入 `--admin-password` 登录；不传时默认复用 `--token`）
- **客户端配置**：在使用者 Chrome 的「完整报表 → 🔒 管理设置 → 云端同步」中勾选启用，填入地址、设备 ID、设备名称和相同 Token 即可。

> **异地建议**：如无公网 IP，可使用 **Tailscale** 把管理员和使用者的电脑组到同一私有网络中；若部署在公网 VPS，建议配合 **Caddy** 开启 HTTPS。

---

## 可选：macOS 桌面 App 统计伴侣
如需同时统计 Chrome 之外的前台桌面应用（如 `Roblox`、`Steam`、`Antigravity`、`Finder` 等），可运行：
```bash
python3 agent/agent.py --apps
```
正式防止使用者卸载/关闭时，请配合 macOS **普通用户账号** + `LaunchDaemon`（见 `com.ifcc.erictime.plist`）+ Chrome 企业策略 `ExtensionInstallForcelist`。

---

## 隐私说明
本插件默认完全离线运行，仅记录活跃标签页的 **域名、标题与停留时长**，**不读取、不上传网页正文内容**。只有管理员手动开启云端同步并授权目标域名后，才会向你指定的地址发送汇总 JSON。
