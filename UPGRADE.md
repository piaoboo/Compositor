# Compositor — Intel Mac 本地升级手册

本文件是**本地维护文档**，不属于上游仓库。上游地址：
https://github.com/robbietilton/Compositor

上游只发布 **arm64** 的 DMG。这台机器是 Intel（x86_64），所以每次升级都要
拉源码、重做本地改动、本地重编、重新签名。

环境（2026-11-30 实测）：
- macOS 26.7.3 (25G342)，Intel x86_64
- Xcode 26.6 (17F113)，位于 `/Applications/Xcode.app`
  （`xcode-select -p` 已指向它，**不需要**再传 `DEVELOPER_DIR`）
- 当前已装：**2.2.1** (build 96)

---

## 一、完整升级流程

### 1. 拉取上游最新代码

```sh
cd ~/Projects/compositor-upstream
git fetch --tags
git tag --sort=-v:refname | head -3      # 确认目标版本
git checkout <tag>                        # 用 tag 而非 main，保证可复现
```

### 2. 重做本地改动（共 6 处，见 §二）

`git checkout` 会把改动全部还原成上游状态，必须逐条重做。

### 3. 编译

```sh
xcodebuild -project Compositor.xcodeproj -scheme Compositor \
  -configuration Release -derivedDataPath ./build \
  ARCHS=x86_64 ONLY_ACTIVE_ARCH=NO \
  CODE_SIGN_IDENTITY="-" CODE_SIGNING_REQUIRED=NO CODE_SIGNING_ALLOWED=NO \
  build 2>&1 | tail -20
```

必须看到 `** BUILD SUCCEEDED **`。

### 4. 签名（关键：由内向外 + 不能带 `--options runtime`）

1.8.0 起 app 内多了 `Contents/MacOS/compositor-mcp`，**不签它主包会报
`code object is not signed at all`**。

```sh
B=build/Build/Products/Release/Compositor.app
F="$B/Contents/Frameworks/Sparkle.framework"

for x in "$F"/Versions/B/XPCServices/*.xpc; do codesign --force --sign - "$x"; done
codesign --force --sign - "$F/Versions/B/Updater.app"
codesign --force --sign - "$F/Versions/B/Autoupdate"
codesign --force --sign - "$F/Versions/B/Sparkle"
codesign --force --sign - "$F"
codesign --force --sign - "$B/Contents/MacOS/compositor-mcp"
codesign --force --sign - --entitlements Config/Compositor.entitlements "$B"

codesign --verify --deep --strict "$B"    # 必须通过
```

**为什么不能用 `codesign --deep --sign - --options runtime`：**
带着 hardened runtime 的 `--deep` 签名会让主程序与内嵌 Sparkle 框架的 Team ID 不一致，
dyld 直接拒绝加载，启动即崩。崩溃报告特征：

```
termination: { namespace: DYLD, indicator: 'Library missing',
  reasons: ['Library not loaded: @rpath/Sparkle.framework/Versions/B/Sparkle',
            '... mapping process and mapped file (non-platform) have different Team IDs'] }
```

本地自用不需要公证，ad-hoc 签名足够。

### 5. 启动验证（不能只看编译成功）

```sh
open "$B"
pgrep -fl "$B/Contents/MacOS/Compositor" || echo "启动失败"
ls -t ~/Library/Logs/DiagnosticReports/ | grep -i compositor | head -1
```

进程存在才算通过。

### 6. 安装到 /Applications

**自 2026-11-30 起不保留任何旧版本**（用户要求）。旧包直接删进垃圾桶，不再改名备份：

```sh
osascript -e 'tell application "Finder" to delete POSIX file "/Applications/Compositor.app"'
ditto "$B" /Applications/Compositor.app
```

验证：

```sh
/usr/libexec/PlistBuddy -c "Print :CFBundleShortVersionString" /Applications/Compositor.app/Contents/Info.plist
/usr/libexec/PlistBuddy -c "Print :CFBundleVersion" /Applications/Compositor.app/Contents/Info.plist
lipo -archs /Applications/Compositor.app/Contents/MacOS/Compositor    # 应为 x86_64
codesign --verify --deep --strict /Applications/Compositor.app
```

最后从 `/Applications` 启动一次：

```sh
open /Applications/Compositor.app
pgrep -fl "/Applications/Compositor.app/Contents/MacOS/Compositor" || echo "启动失败"
```

---

## 二、本地改动清单（每次 checkout 后全部重做）

| # | 文件 | 改动 |
|---|---|---|
| 1 | `Compositor.xcodeproj/project.pbxproj` | 两处 `ARCHS = arm64;` → `x86_64;`（项目级 Debug + Release） |
| 2 | `Config/Info.plist` | `SUEnableAutomaticChecks` `<true/>` → `<false/>`（原位改，别用 PlistBuddy） |
| 3 | `Compositor/CompositorApp.swift` | 注释掉 `CommandGroup(after: .appInfo)` 里的「Check for Updates…」 |
| 4 | `Compositor/UI/CompositorSettingsView.swift` | 设置页的「Check for updates automatically」开关与「Check for Updates…」按钮改为 inert（`.disabled(true)`，动作清空）。1.7.x 起新增，旧手册没覆盖 |
| 5 | `Compositor/IO/CompositorApplicationDelegate.swift` | 注释掉 `updater.start()`，让 Sparkle 根本不启动 |
| 6 | `Compositor/ThirdParty/libwebp/src/dsp/cpu.h` | x86_64 上定义 `WEBP_NO_X86_SIMD`，禁用 SSE2/SSE4.1/AVX2 宏（1.8.3 引入的 libwebp 只带 NEON 实现，没有 SSE 源文件，否则链接报 `VP8…SSE2/SSE41` 符号缺失） |

复查是否只改了这些：

```sh
git status --short && git diff --stat
```

Intel 适配目前仍**不需要改业务代码**。上游若引入 ARM 专用代码，用这条命令复查：

```sh
grep -rn "arch(arm64)\|arch(x86_64)\|targetEnvironment" --include="*.swift" Compositor/
```

---

## 三、Sparkle 自动更新（本机已彻底关闭）

上游 `Config/Info.plist` 里 `SUFeedURL` 指向上游 `appcast.xml`。若保持默认：
**应用内更新会下载官方 arm64 包，静默覆盖掉本地编译的 x86_64 版本**——覆盖后在这台 Intel 上打不开。

### 3.1 为什么不能只改 plist（2026-11-30 实犯）

`SUEnableAutomaticChecks=false` 只是**初始值**。Sparkle 会把用户的选择持久化进
`~/Library/Preferences/com.wonderassembly.compositor.plist`，而**持久化的值优先于 Info.plist**。

实测（升级前）：

```
SUEnableAutomaticChecks = 1;
SUAutomaticallyUpdate = 0;
SULastCheckTime = "2026-11-24 04:26:01 +0000";
SUSkippedVersion = 75;
```

即：plist 早已改成 `false`，Sparkle 却一直在检查。查法：

```sh
defaults read com.wonderassembly.compositor | grep -i "^ *SU"
```

⟹ 修法是**代码层不启动 updater**（改动 #5），任何持久化偏好都失效。
若还想清掉偏好本身（需要手动执行）：

```sh
defaults write com.wonderassembly.compositor SUEnableAutomaticChecks -bool false
defaults write com.wonderassembly.compositor SUAutomaticallyUpdate -bool false
```

### 3.2 验证（旧判据已失效）

旧手册的 `strings … | grep -c "Check for Updates"` **不再适用**：设置页仍有这条文案。
改用「updater 的启动日志字符串」做对照，旧包应为 1、新包应为 0：

```sh
strings /Applications/Compositor.app/Contents/MacOS/Compositor | grep -c "Sparkle didn't start"   # 应为 0
```

2026-11-30 实测：新装 1.8.1 = 0，1.6.6 对照 = 1。

---

## 四、已知坑位

| 坑 | 表现 | 处置 |
|---|---|---|
| `--options runtime` + `--deep` | 启动即崩，DYLD "Library missing" | 去掉 runtime，由内向外逐个签 |
| 漏签 `compositor-mcp`（1.8+） | 主包签名报 `code object is not signed at all` | 先签 `Contents/MacOS/compositor-mcp` |
| 漏签 `XPCServices/*.xpc` | `--verify --deep` 失败 | 最先签 XPC |
| `PlistBuddy -c "Set …"` 改 Info.plist | diff 里冒出大量 key 重排 | 用原位替换 |
| 只改命令行 `ARCHS=x86_64` | 可能不生效 | 同时改 pbxproj 里两处硬编码 |
| 用 `git pull` 而非 tag | 拿到未发版的中间态 | 用 `git checkout <tag>` |
| Sparkle 持久化偏好覆盖 plist | plist 是 false 但仍在检查 | 见 §3.1，代码层不启动 |

---

## 五、回滚

自 2026-11-30 起**不保留旧版副本**，因此没有可直接换回的本地产物。
需要回滚时：checkout 旧 tag → 按 §一 重做 → 重新编译安装。
上游 DMG 是 arm64，不能直接替代。

---

## 六、已知的 LaunchServices 残留

曾经在 `/Volumes/Compositor*`（1.4.5 的 DMG）挂载过，卸载后 Finder 右击「打开方式」
仍会显示它。这是 LaunchServices 的残留注册，不是磁盘上还有文件。

```sh
LS=/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister
"$LS" -dump | grep -i compositor        # 看还有哪些路径
"$LS" -u /Volumes/Compositor/Compositor.app
```
