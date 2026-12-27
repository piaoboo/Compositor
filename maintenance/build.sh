#!/bin/bash
# Compositor Intel Mac (x86_64) 一键构建 / 安装 / 校验
#
# 上游只发布 arm64，本机是 Intel，所以每次升级都要：
#   取上游 tag → 打本地补丁 → xcodebuild → 签名 → 校验 → 装 /Applications → 启动验证
# 手工做要记 7 处补丁和签名顺序（漏签 compositor-mcp / 带 --options runtime 都会启动即崩），
# 交给脚本。
#
# 用法：
#   ./build.sh v2.2.1     # 完整流程：checkout tag、打补丁、编译、签名、校验、安装、启动验证
#   ./build.sh --check    # 只校验已安装的 /Applications/Compositor.app，不编译不安装
#
# 环境变量：
#   COMPOSITOR_REPO  仓库位置（默认 ~/Projects/compositor-upstream）
#
# 退出码：0 = 全部通过；非 0 = 有问题，看输出。
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO="${COMPOSITOR_REPO:-$HOME/Projects/compositor-upstream}"
APP="/Applications/Compositor.app"
LOG_DIR="${SCRIPT_DIR}/logs"

die() { echo "✗ $*" >&2; exit 1; }
ok()  { echo "✓ $*"; }

# ---- 精确进程匹配：argv[0] 恰好等于给定路径（不用 pgrep -f 子串匹配）----
proc_pids_exact() {
  ps -ww -axo pid=,command= | while read -r pid cmd; do
    [ "$cmd" = "$1" ] && printf '%s\n' "$pid"
  done
}

# ---- 校验一个 Compositor.app：版本/架构/签名/Sparkle 关闭 ----
# 返回 0 = 全部通过；失败项逐条打印并返回 1
CHECK_FAILS=0
check_one() {
  local label="$1" cond="$2"
  if [ "$cond" = "ok" ]; then ok "$label"; else echo "✗ $label"; CHECK_FAILS=$((CHECK_FAILS + 1)); fi
}

check_app() {
  local app="$1"
  CHECK_FAILS=0
  echo "── 校验 ${app} ──"
  if [ ! -d "$app" ]; then echo "✗ 找不到 $app"; return 1; fi
  local plist="$app/Contents/Info.plist"
  local ver build
  ver="$(/usr/libexec/PlistBuddy -c "Print :CFBundleShortVersionString" "$plist" 2>/dev/null || true)"
  build="$(/usr/libexec/PlistBuddy -c "Print :CFBundleVersion" "$plist" 2>/dev/null || true)"
  check_one "版本号：${ver:-<空>} (build ${build:-<空>})" "$([ -n "$ver" ] && [ -n "$build" ] && echo ok || echo bad)"

  local bin="$app/Contents/MacOS/Compositor"
  local mcp="$app/Contents/MacOS/compositor-mcp"
  local arch_bin arch_mcp
  arch_bin="$(lipo -archs "$bin" 2>/dev/null || true)"
  arch_mcp="$(lipo -archs "$mcp" 2>/dev/null || true)"
  check_one "主程序架构：${arch_bin:-<无>}（应为 x86_64）" "$([ "$arch_bin" = "x86_64" ] && echo ok || echo bad)"
  check_one "compositor-mcp 架构：${arch_mcp:-<无>}（应为 x86_64）" "$([ "$arch_mcp" = "x86_64" ] && echo ok || echo bad)"

  local sig="bad"
  if codesign --verify --deep --strict "$app" >/dev/null 2>&1; then sig="ok"; fi
  check_one "codesign --verify --deep --strict" "$sig"

  local sparkle_n
  sparkle_n="$(strings "$bin" 2>/dev/null | grep -c "Sparkle didn't start" || true)"
  check_one "Sparkle updater 未启动标记（应为 0，实际 ${sparkle_n}）" "$([ "$sparkle_n" = "0" ] && echo ok || echo bad)"

  local auto
  auto="$(/usr/libexec/PlistBuddy -c "Print :SUEnableAutomaticChecks" "$plist" 2>/dev/null || true)"
  check_one "SUEnableAutomaticChecks = ${auto:-<空>}（应为 false）" "$([ "$auto" = "false" ] && echo ok || echo bad)"

  [ "$CHECK_FAILS" = "0" ]
}

# ---- --check：只校验已安装的 App ----
if [ "${1:-}" = "--check" ]; then
  if [ $# -ne 1 ]; then die "用法：./build.sh --check（不带其他参数）"; fi
  check_app "$APP" || die "已安装的 Compositor 校验未通过"
  echo
  ok "已安装的 Compositor 校验通过"
  exit 0
fi

if [ "${1:-}" = "" ] || [ "${1:-}" = "-h" ] || [ "${1:-}" = "--help" ]; then
  sed -n '2,18p' "$0"
  exit 0
fi
if [ $# -ne 1 ]; then die "用法：./build.sh <tag>  或  ./build.sh --check"; fi
TAG="$1"
case "$TAG" in
  v*) ;;
  *) die "tag 应以 v 开头（如 v2.2.1），收到：$TAG" ;;
esac
VER="${TAG#v}"
BRANCH="intel-mac-${VER}"

# ---- 1. 仓库与上游 tag ----
[ -d "$REPO/.git" ] || die "找不到仓库 ${REPO}（可用 COMPOSITOR_REPO 指定）"
cd "$REPO"
[ -z "$(git status --porcelain)" ] || die "工作区有未提交改动，先提交或 stash 再构建：
$(git status --short)"

echo "── 拉取上游 tag ──"
git fetch origin --tags --prune 2>&1 | tail -5 || true
git rev-parse -q --verify "refs/tags/${TAG}^{commit}" >/dev/null || die "上游没有 tag ${TAG}"
ok "上游 tag ${TAG} 存在"

# ---- 2. 切到本地分支 ----
if git show-ref --verify --quiet "refs/heads/${BRANCH}"; then
  git checkout "${BRANCH}" >/dev/null 2>&1 || die "git checkout ${BRANCH} 失败"
  git merge-base --is-ancestor "$TAG" HEAD || die "本地分支 ${BRANCH} 不是基于 ${TAG} 的，先人工确认"
  ok "已在本地分支 ${BRANCH}"
else
  git checkout -b "${BRANCH}" "${TAG}" >/dev/null 2>&1 || die "git checkout -b ${BRANCH} ${TAG} 失败"
  ok "已创建本地分支 ${BRANCH}（基于 ${TAG}）"
fi

# ---- 3. 打本地补丁 ----
echo
echo "── 应用 Intel 本地补丁 ──"
python3 "${SCRIPT_DIR}/apply_patches.py" "$REPO" --tag "$TAG" || die "补丁应用失败（见上）"

# ---- 4. 编译 ----
echo
echo "── 编译（Release, x86_64）──"
mkdir -p "$LOG_DIR"
LOG="${LOG_DIR}/build-${TAG}-$(date +%Y%m%d-%H%M%S).log"
rm -rf "${REPO}/build"
if ! xcodebuild -project Compositor.xcodeproj -scheme Compositor \
  -configuration Release -derivedDataPath "${REPO}/build" \
  ARCHS=x86_64 ONLY_ACTIVE_ARCH=NO \
  CODE_SIGN_IDENTITY="-" CODE_SIGNING_REQUIRED=NO CODE_SIGNING_ALLOWED=NO \
  build > "$LOG" 2>&1; then
  tail -30 "$LOG"
  die "编译失败，完整日志：$LOG"
fi
grep -q '\*\* BUILD SUCCEEDED \*\*' "$LOG" || { tail -30 "$LOG"; die "xcodebuild 未报告 BUILD SUCCEEDED，完整日志：$LOG"; }
ok "编译成功（日志：${LOG}）"

B="${REPO}/build/Build/Products/Release/Compositor.app"
[ -d "$B" ] || die "找不到构建产物 $B"

# ---- 5. 签名（由内向外；不能带 --options runtime，否则 dyld 拒绝加载 Sparkle）----
echo
echo "── 签名（ad-hoc，由内向外）──"
F="${B}/Contents/Frameworks/Sparkle.framework"
if [ -d "$F/Versions/B" ]; then
  for x in "$F"/Versions/B/XPCServices/*.xpc; do
    [ -e "$x" ] || continue
    codesign --force --sign - "$x" >/dev/null 2>&1 || die "签名失败：$x"
  done
  for item in Updater.app Autoupdate Sparkle; do
    [ -e "$F/Versions/B/$item" ] || continue
    codesign --force --sign - "$F/Versions/B/$item" >/dev/null 2>&1 || die "签名失败：$item"
  done
  codesign --force --sign - "$F" >/dev/null 2>&1 || die "签名失败：Sparkle.framework"
fi
codesign --force --sign - "$B/Contents/MacOS/compositor-mcp" >/dev/null 2>&1 || die "签名失败：compositor-mcp"
codesign --force --sign - --entitlements "${REPO}/Config/Compositor.entitlements" "$B" >/dev/null 2>&1 || die "签名失败：Compositor.app"
ok "签名完成"

# ---- 6. 校验构建产物 ----
echo
check_app "$B" || die "构建产物校验未通过"
BVER="$(/usr/libexec/PlistBuddy -c "Print :CFBundleShortVersionString" "$B/Contents/Info.plist")"
[ "$BVER" = "$VER" ] || die "构建产物版本 ${BVER} 与 tag ${TAG} 不一致"
ok "构建产物校验通过（${BVER}）"

# ---- 7. 启动验证（构建产物）----
echo
echo "── 启动验证（构建产物）──"
osascript -e 'tell application "Compositor" to quit' >/dev/null 2>&1 || true
sleep 2
open "$B"
sleep 4
if [ -z "$(proc_pids_exact "$B/Contents/MacOS/Compositor")" ]; then
  die "构建产物启动失败（进程未存活）"
fi
ok "构建产物启动存活"
osascript -e 'tell application "Compositor" to quit' >/dev/null 2>&1 || true
sleep 2
if [ -n "$(proc_pids_exact "$B/Contents/MacOS/Compositor")" ]; then
  pkill -f "^${B}/Contents/MacOS/Compositor$" 2>/dev/null || true
  sleep 1
fi

# ---- 8. 安装到 /Applications（旧版走废纸篓，不保留旧副本）----
echo
echo "── 安装到 ${APP} ──"
if [ -d "$APP" ]; then
  osascript -e "tell application \"Finder\" to delete POSIX file \"${APP}\"" >/dev/null 2>&1 || true
  sleep 2
  [ -d "$APP" ] && die "旧版 ${APP} 未能移入废纸篓，请手动处理"
  ok "旧版已移入废纸篓"
fi
ditto "$B" "$APP" || die "ditto 安装失败"
ok "已安装到 ${APP}"

# ---- 9. 校验并启动已安装版本 ----
echo
check_app "$APP" || die "已安装的 Compositor 校验未通过"
IVER="$(/usr/libexec/PlistBuddy -c "Print :CFBundleShortVersionString" "$APP/Contents/Info.plist")"
[ "$IVER" = "$VER" ] || die "已安装版本 ${IVER} 与 tag ${TAG} 不一致"
open "$APP"
sleep 4
if [ -z "$(proc_pids_exact "$APP/Contents/MacOS/Compositor")" ]; then
  die "已安装的 Compositor 启动失败（进程未存活）"
fi
ok "已安装的 Compositor 启动存活"

echo
echo "════════════════════════════════════════"
ok "完成：Compositor ${VER} (build $(/usr/libexec/PlistBuddy -c "Print :CFBundleVersion" "$APP/Contents/Info.plist")) x86_64 已安装并运行"
echo "分支：${BRANCH}（补丁改动未自动提交，需要的话：git add -A && git commit）"
echo "日志：${LOG}"
