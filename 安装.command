#!/bin/bash
# Chrome 时间插件 - 本机试装（用户级，不需要管理员密码）
set -e
SRC="$(cd "$(dirname "$0")" && pwd)"
DEST="$HOME/ChromeTimePlugin"
PLIST="$HOME/Library/LaunchAgents/com.ifcc.erictime.plist"

echo "=== Chrome 时间插件 试装 ==="

if ! /usr/bin/python3 -c "pass" 2>/dev/null; then
  echo "这台 Mac 还没有可用的 python3，系统可能会弹出安装提示，装完再双击一次本文件。"
  /usr/bin/python3 --version || true
  read -p "按回车关闭..." _
  exit 1
fi

mkdir -p "$DEST" "$HOME/Library/LaunchAgents"
# 拷贝程序文件，保留已有数据
cp -R "$SRC/extension" "$SRC/agent" "$DEST/"
mkdir -p "$DEST/data"

cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.ifcc.erictime</string>
  <key>ProgramArguments</key>
  <array>
    <string>/usr/bin/python3</string>
    <string>$DEST/agent/agent.py</string>
    <string>--apps</string>
  </array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>$DEST/data/agent.log</string>
  <key>StandardErrorPath</key><string>$DEST/data/agent.log</string>
</dict>
</plist>
EOF

launchctl bootout "gui/$(id -u)/com.ifcc.erictime" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
sleep 2

if curl -s -m 3 http://127.0.0.1:8766/api/today >/dev/null; then
  echo "后台服务已启动（开机自动运行，数据存在 $DEST/data）。"
else
  echo "后台服务没起来，看日志：$DEST/data/agent.log"
fi

echo ""
echo "最后一步，在 Chrome 里加载插件（只需做一次）："
echo "1. Chrome 地址栏输入 chrome://extensions 回车"
echo "2. 打开右上角「开发者模式」"
echo "3. 点「加载已解压的扩展程序」，选择文件夹：$DEST/extension"
echo ""
echo "装好后随便打开几个网页等一分钟，点工具栏插件图标就能看统计；"
echo "完整报表：http://127.0.0.1:8766/"

open "http://127.0.0.1:8766/" || true
open "$DEST/extension" || true
read -p "按回车关闭..." _
