# Compositor（Intel Mac 本地重编）维护规则

## 这是什么

上游 `github.com/robbietilton/Compositor` 只发布 **arm64** DMG；这台机器是 Intel（x86_64），
所以每次升级都要拉源码、重放本地补丁、本地重编、ad-hoc 签名、装进 `/Applications/Compositor.app`。

- **本目录** `~/ziva-probe/compositor/`：维护脚本与手册（属于 ziva-probe 仓库，与 Ziva Probe 同仓维护）
- **源码仓库** `~/Projects/compositor-upstream/`：`origin` = 上游，`fork` = `piaoboo/Compositor`，
  本地分支 `intel-mac-<版本>`（如 `intel-mac-2.2.1`）；`maintenance/` 是维护文件在 fork 上的同步副本
- **已装 App** `/Applications/Compositor.app`（版本从 `Contents/Info.plist` 读，不保留旧版副本）

| 文件 | 作用 |
|---|---|
| `build.sh` | 唯一构建入口：`./build.sh <tag>` 全流程；`./build.sh --check` 只校验已装 App |
| `apply_patches.py` | 7 处本地补丁的唯一正本，幂等，冲突报补丁名与文件 |
| `check_upstream.py` | 周检：上游 tag vs 本地已装版本，退出码 0/2/1 |
| `install_upstream_check.sh` | 安装/卸载/查看 launchd 周检（`local.compositor.upstream-check`，周一 09:17） |
| `local.compositor.upstream-check.plist` | launchd 模板（`__PROBE_DIR__` 由安装脚本替换） |
| `tests_check_upstream.py` | 周检单元测试（stdlib unittest，19 例） |
| `UPGRADE.md` | 手工流程、签名、坑位、补丁清单（§二）、周检（§七） |
| `logs/` | xcodebuild 与周检日志 |
| `upstream-state.json` | 周检凭证，**只在发现新版时生成** |

## 标准流程

```sh
cd ~/ziva-probe/compositor
python3 check_upstream.py --notify      # 1. 看上游有没有新版（或等周一通知）
./build.sh vX.Y.Z                       # 2. 编译 → 签名 → 校验 → 安装 → 启动验证
./build.sh --check                      # 随时校验已安装 App（不编译）
/usr/bin/python3 tests_check_upstream.py  # 改了 check_upstream.py 后必跑
```

升级后需要保留补丁提交时手动操作源码仓库：
`cd ~/Projects/compositor-upstream && git status && git add -A && git commit`，
再按需 `git push fork intel-mac-<版本>`。`build.sh` **不会自动提交**。

## 硬规则

1. **本地改动只进 `apply_patches.py`。** 新增/修改任何本地适配 → 同步改
   `PATCHES` 和 `UPGRADE.md` §二 表格（含补丁总数）。不要在上游分支上手改后不回写脚本，
   否则下次 `./build.sh` 重放旧补丁会覆盖或冲突。
2. **补丁冲突必须修，不能跳过。** 按报错里的补丁名对照上游新代码更新 `OLD`/`NEW`，
   再重跑 `./build.sh <tag>`。`apply_patches.py --check` 未全绿前不构建。
3. **上游工作区必须干净。** `build.sh` 自己 `fetch --tags`、切/建 `intel-mac-<版本>` 分支；
   不要用 `git pull` 拿中间态，只用 tag。
4. **不恢复 Sparkle 自动更新。** 菜单项、设置页控件、`updater.start()`、Info.plist 自动检查
   四处都保持关闭（补丁 2–5）。上游 arm64 DMG 会静默覆盖本地 x86 版本。
   验证判据：`strings /Applications/Compositor.app/Contents/MacOS/Compositor | grep -c "Sparkle didn't start"` 应为 0。
5. **签名由内向外、ad-hoc、不带 `--options runtime`。** 顺序：Sparkle `XPCServices/*.xpc` →
   `Updater.app` → `Autoupdate` → `Sparkle` → `Sparkle.framework` → `compositor-mcp` →
   带 `Config/Compositor.entitlements` 签主包。带 runtime + `--deep` 会因 Team ID 不一致启动即崩。
6. **`/Applications` 不保留旧版。** 旧包移入废纸篓，再 `ditto` 新版；回滚靠 checkout 旧 tag 重编。
7. **编译成功 ≠ 完成。** 必须通过 `build.sh` 的产物校验（版本/架构/codesign/Sparkle 关闭）
   和启动进程存活检查；安装后再校验并启动一次。
8. **libwebp 的 `WEBP_NO_X86_SIMD` 不能删。** 上游裁剪版 libwebp 只有 NEON 实现，
   x86_64 走 portable C（较慢但功能等价），删了会报 `VP8…SSE2/SSE41` 链接错误。
9. **周检判据只在 `check_upstream.judge()` 一处。** 离线/畸形返回退出码 1 且**不覆盖**
   旧凭证；「查不到」不等于「没更新」；本地版本高于上游返回 0 不催降级；
   `--json` 时警告走 stderr，保证 stdout 是合法 JSON。
10. **脚本依赖 `/usr/bin/python3`（3.9）和标准库**，不引入第三方包。
    bash 里变量后紧跟全角标点时写 `${VAR}`（如 `${LOG}）`），否则变量名会被吞。
11. **本项目不套用 ziva-probe 的「每次改动升版本号 + gh release」**：版本号 SSOT 是上游 tag，
    本地已装版本从 Info.plist 读；也没有状态账本和 SpannerCG/Nanolize 流程。
    只改 `compositor/` 时不推进 Ziva Probe 的 `APP_VERSION`。
12. **`UPGRADE.md` 是手册正本。** 改了构建流程、补丁、签名或周检行为，同步更新对应章节。

## 验证纪律

- 改 `check_upstream.py` → 跑 `tests_check_upstream.py`，再真跑一次（当前应 rc=0），
  并测失败路径（`COMPOSITOR_REPO=/tmp/no-such-repo ./check_upstream.py` 应 rc=1 且不写凭证）。
- 改 `apply_patches.py` → 在临时目录导出目标 tag 验证：`--check` 先报未应用、apply 后全应用、
  第二次运行幂等、产物与已提交分支逐字节一致；再制造一处上游改行确认能报冲突。
- 改 `build.sh` → 先 `bash -n build.sh`，再完整跑一次 `./build.sh <tag>`，最后 `./build.sh --check`。
- **宣布完成前跑只读命令确认**（`./build.sh --check`、`git status --short`），不凭脑内状态。
- 日志证据要核对时间戳；测试残留与真实构建分开说。
