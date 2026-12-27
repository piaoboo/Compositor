# Compositor — Intel Mac 本地升级手册

本文件是**本地维护文档**，不属于上游仓库。上游地址：
https://github.com/robbietilton/Compositor

上游只发布 **arm64** 的 DMG。这台机器是 Intel（x86_64），所以每次升级都要
拉源码、重做本地改动、本地重编、重新签名。

**本文件与 `build.sh`、`apply_patches.py` 一起放在 `~/Projects/compositor-maintenance/`**
（仓库外——切到上游 tag 时不会随分支消失）。仓库在 `~/Projects/compositor-upstream`。

环境（2026-11-30 实测）：
- macOS 26.7.3 (25G342)，Intel x86_64
- Xcode 26.6 (17F113)，位于 `/Applications/Xcode.app`
  （`xcode-select -p` 已指向它，**不需要**再传 `DEVELOPER_DIR`）
- 当前已装：**2.2.1** (build 96)

---

## 一、升级流程（一条命令）

```sh
cd ~/Projects/compositor-maintenance
git -C ~/Projects/compositor-upstream tag --sort=-v:refname | head -3   # 看最新 tag
./build.sh v2.2.1                                                        # 换成目标 tag
```

`build.sh <tag>` 依次做：

1. 校验工作区干净 → `git fetch origin --tags` → 确认 tag 存在
2. 切到本地分支 `intel-mac-<版本>`（已存在则复用，不存在则基于 tag 新建）
3. `apply_patches.py` 幂等打上 7 处本地补丁（见 §二）
4. `xcodebuild`（Release, x86_64，日志落 `logs/build-<tag>-<时间>.log`）
5. ad-hoc 签名（由内向外，见下）
6. 校验构建产物：版本 / x86_64 / codesign / Sparkle 关闭
7. 启动构建产物验证进程存活，然后退出
8. 旧 `/Applications/Compositor.app` 移入废纸篓 → `ditto` 安装新版
9. 再校验已安装版本并启动，确认进程存活

只校验已安装的 App（不编译不安装）：

```sh
./build.sh --check
```

上游有没有新版本（周检，详见 §七）：

```sh
python3 ~/Projects/compositor-maintenance/check_upstream.py
```

补丁脚本单独用（例如检查/排错）：

```sh
python3 ~/Projects/compositor-maintenance/apply_patches.py ~/Projects/compositor-upstream --tag v2.2.1 --check
```

补丁改动**不会自动提交**；需要时手动 `git add -A && git commit`（分支名 `intel-mac-<版本>`）。

### 补丁冲突怎么办

`apply_patches.py` 按上游原文精确匹配。上游改了某处源码时，会报：

```
✗ 3-app-menu: CompositorApp.swift 更新菜单项：上游原文出现 0 次（期望 1 次），上游可能改动了这几行
```

处理：按 `apply_patches.py` 里对应补丁的 `OLD`/`NEW` 字符串人工对照上游新代码改一次，
再跑 `./build.sh <tag>`。其余补丁已应用的部分不受影响（幂等）。

### 手工流程（脚本不可用时的参考）

以下为 2026-11-30 首次构建时的手工步骤，`build.sh` 内部执行的就是这些：

```sh
cd ~/Projects/compositor-upstream
git fetch --tags
git checkout <tag>
# 应用补丁：python3 ~/Projects/compositor-maintenance/apply_patches.py . --tag <tag>
xcodebuild -project Compositor.xcodeproj -scheme Compositor \
  -configuration Release -derivedDataPath ./build \
  ARCHS=x86_64 ONLY_ACTIVE_ARCH=NO \
  CODE_SIGN_IDENTITY="-" CODE_SIGNING_REQUIRED=NO CODE_SIGNING_ALLOWED=NO \
  build 2>&1 | tail -20
```

必须看到 `** BUILD SUCCEEDED **`。

### 签名（关键：由内向外 + 不能带 `--options runtime`）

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

### 启动验证（不能只看编译成功）

```sh
open "$B"
pgrep -fl "$B/Contents/MacOS/Compositor" || echo "启动失败"
ls -t ~/Library/Logs/DiagnosticReports/ | grep -i compositor | head -1
```

进程存在才算通过。

### 安装到 /Applications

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

## 二、本地改动清单（`apply_patches.py` 自动重做）

| # | 文件 | 改动 |
|---|---|---|
| 1 | `Compositor.xcodeproj/project.pbxproj` | 两处 `ARCHS = arm64;` → `x86_64;`（项目级 Debug + Release） |
| 2 | `Config/Info.plist` | `SUEnableAutomaticChecks` `<true/>` → `<false/>`（原位改，别用 PlistBuddy） |
| 3 | `Compositor/CompositorApp.swift` | 注释掉 `CommandGroup(after: .appInfo)` 里的「Check for Updates…」 |
| 4 | `Compositor/UI/CompositorSettingsView.swift` | 设置页的「Check for updates automatically」开关与「Check for Updates…」按钮改为 inert（`.disabled(true)`，动作清空）。1.7.x 起新增，旧手册没覆盖 |
| 5 | `Compositor/IO/CompositorApplicationDelegate.swift` | 注释掉 `updater.start()`，让 Sparkle 根本不启动 |
| 6 | `Compositor/ThirdParty/libwebp/src/dsp/cpu.h` | x86_64 上定义 `WEBP_NO_X86_SIMD`，禁用 SSE2/SSE4.1/AVX2 宏（1.8.3 引入的 libwebp 只带 NEON 实现，没有 SSE 源文件，否则链接报 `VP8…SSE2/SSE41` 符号缺失） |
| 7 | `README.md` | 顶部加 Intel Mac 分支说明（不参与构建，仅声明分支范围） |

`apply_patches.py` 幂等重放以上 7 处（已应用的跳过；上游改动导致匹配失败会报补丁名与文件）。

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

---

## 七、每周自动检查上游（launchd）

`check_upstream.py` 比较「上游 origin 最新版本 tag」和「`/Applications/Compositor.app` 已装版本」：

| 退出码 | 含义 | 动作 |
|---|---|---|
| 0 | 已是最新（或本地版本高于上游） | 不通知、不写文件 |
| 2 | 上游有新版本 | 写 `upstream-state.json` + 弹通知（`--notify` 时） |
| 1 | 查询失败（网络/仓库/版本号畸形） | 不算「没更新」，不覆盖旧凭证；`--notify` 时弹「探针失效」 |

```sh
cd ~/Projects/compositor-maintenance
python3 check_upstream.py            # 人工跑
python3 check_upstream.py --notify   # 有新版时弹 macOS 通知
python3 check_upstream.py --json     # 机器读
```

看到退出码 2 / 通知后，按提示跑 `./build.sh <tag>` 升级。

定时任务（每周一 09:17，休眠错过会补跑）：

```sh
./install_upstream_check.sh           # 安装并立即试跑一次
./install_upstream_check.sh --status  # 查看注册状态
./install_upstream_check.sh --remove  # 卸载
```

- launchd 标签：`local.compositor.upstream-check`
- plist：`~/Library/LaunchAgents/local.compositor.upstream-check.plist`
- 日志：`logs/upstream-check.log`
- 凭证：`upstream-state.json`（只在发现新版时写）
- 上游 tag 通过 `git -C ~/Projects/compositor-upstream ls-remote --tags --refs origin` 获取，不占 GitHub API 限额。
- 可用环境变量 `COMPOSITOR_REPO` / `COMPOSITOR_APP` 临时指向别处（测试用）。

单元测试：

```sh
/usr/bin/python3 ~/Projects/compositor-maintenance/tests_check_upstream.py
```
