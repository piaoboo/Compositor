#!/bin/bash
# 安装「每周检查上游 Compositor 有无新版」的定时任务（macOS launchd）。
#
# 用法：
#   ./install_upstream_check.sh          # 安装并立即试跑一次
#   ./install_upstream_check.sh --remove # 卸载
#   ./install_upstream_check.sh --status # 只看状态
set -euo pipefail

LABEL="local.compositor.upstream-check"
PROBE="$(cd "$(dirname "$0")" && pwd)"
SRC_PLIST="${PROBE}/${LABEL}.plist"
DST_PLIST="${HOME}/Library/LaunchAgents/${LABEL}.plist"
LOG_DIR="${PROBE}/logs"
PY=/usr/bin/python3
UID_NUM="$(id -u)"

die() { echo "✗ $*" >&2; exit 1; }
ok()  { echo "✓ $*"; }

case "${1:-}" in
  --remove)
    launchctl bootout "gui/${UID_NUM}/${LABEL}" 2>/dev/null || true
    if [ -f "$DST_PLIST" ]; then
      /usr/bin/trash "$DST_PLIST" && ok "已移除 $DST_PLIST"
    else
      echo "（本来就没装）"
    fi
    exit 0
    ;;
  --status)
    echo "── plist ──"
    if [ -f "$DST_PLIST" ]; then ok "$DST_PLIST"; else echo "  未安装"; fi
    echo "── launchd ──"
    launchctl print "gui/${UID_NUM}/${LABEL}" 2>/dev/null \
      | grep -E "state|program|last exit|next fire" || echo "  未注册"
    exit 0
    ;;
  "") ;;
  *)  die "未知参数：$1（支持 --remove / --status）" ;;
esac

# ---- 1. 前置检查 ----
[ -f "$SRC_PLIST" ] || die "找不到 $SRC_PLIST"
[ -x "$PY" ]        || die "找不到 $PY"
[ -f "${PROBE}/check_upstream.py" ] || die "找不到 check_upstream.py"

# plist 语法错了 launchctl 会静默不加载 —— 先验一遍
/usr/bin/plutil -lint "$SRC_PLIST" >/dev/null || die "plist 语法错误"

# ---- 2. 先手动跑一次，确认它在这台机器上真能出结论 ----
echo "试跑一次（确认网络/代理下能查到上游版本）…"
set +e
out="$("$PY" "${PROBE}/check_upstream.py" 2>&1)"
rc=$?
set -e
echo "$out" | sed 's/^/  /'
case "$rc" in
  0) ok "连通，且已是最新" ;;
  2) ok "连通，且上游有新版本（下一步按提示跑 build.sh）" ;;
  *) die "试跑失败（rc=$rc）。先解决网络/代理再装 —— 装一个跑不通的定时任务没有意义" ;;
esac

# ---- 3. 安装 ----
mkdir -p "$(dirname "$DST_PLIST")" "$LOG_DIR"
sed "s|__PROBE_DIR__|${PROBE}|g" "$SRC_PLIST" > "$DST_PLIST"
ok "已写入 $DST_PLIST"

launchctl bootout "gui/${UID_NUM}/${LABEL}" 2>/dev/null || true
launchctl bootstrap "gui/${UID_NUM}" "$DST_PLIST" \
  || die "launchctl bootstrap 失败"

# ---- 4. 确认真的注册上了（不能只看 bootstrap 没报错）----
if launchctl print "gui/${UID_NUM}/${LABEL}" 2>/dev/null | grep -q "$LABEL"; then
  ok "launchd 已注册"
else
  die "launchd 里查不到这个任务 —— 装了等于没装"
fi

echo
echo "下次运行：每周一 09:17（机器休眠错过会自动补跑）"
echo "日志：$LOG_DIR/upstream-check.log"
echo "查看：./install_upstream_check.sh --status"
echo "卸载：./install_upstream_check.sh --remove"
