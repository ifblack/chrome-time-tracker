#!/bin/bash
# Chrome 时间插件 - 卸载后台服务（数据保留在 ~/ChromeTimePlugin/data）
launchctl bootout "gui/$(id -u)/com.ifcc.erictime" 2>/dev/null || true
rm -f "$HOME/Library/LaunchAgents/com.ifcc.erictime.plist"
echo "后台服务已停、开机自启已取消。"
echo "Chrome 插件请到 chrome://extensions 里点「移除」。"
echo "数据还保留在 $HOME/ChromeTimePlugin/data，不想要了把整个 ChromeTimePlugin 文件夹删掉即可。"
read -p "按回车关闭..." _
