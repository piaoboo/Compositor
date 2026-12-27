#!/usr/bin/env python3
"""把 Compositor 上游源码改成 Intel Mac (x86_64) 本地构建。

用法：
    apply_patches.py <repo-dir> [--tag vX.Y.Z] [--check]

每个补丁都按「上游原文精确匹配」应用，并且幂等：
  - 已应用（文件里有本地标记）→ 跳过
  - 上游原文恰好出现一次      → 替换
  - 其他情况（上游改了这几行）→ 报错并指出补丁名与文件，退出码 1

--check 只报告，不写文件；有任何补丁未应用或冲突则退出码 1。

补丁清单与理由见 UPGRADE.md §二。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path


class PatchError(Exception):
    pass


def replace_once(text: str, old: str, new: str, *, what: str) -> str:
    count = text.count(old)
    if count != 1:
        raise PatchError(f"{what}：上游原文出现 {count} 次（期望 1 次），上游可能改动了这几行")
    return text.replace(old, new, 1)


# ---- 1. Xcode 工程：ARCHS arm64 -> x86_64（项目级 Debug + Release 两处） ----
def patch_pbxproj(text: str) -> tuple[str, bool]:
    n_arm = text.count("ARCHS = arm64;")
    n_x86 = text.count("ARCHS = x86_64;")
    if n_arm == 0 and n_x86 >= 2:
        return text, False
    if n_arm == 2 and n_x86 == 0:
        return text.replace("ARCHS = arm64;", "ARCHS = x86_64;"), True
    raise PatchError(f"ARCHS 配置不符预期：arm64={n_arm} 处，x86_64={n_x86} 处")


# ---- 2. Info.plist：SUEnableAutomaticChecks true -> false（原位替换，避免 key 重排） ----
def patch_info_plist(text: str) -> tuple[str, bool]:
    old = "\t<key>SUEnableAutomaticChecks</key>\n\t<true/>"
    new = "\t<key>SUEnableAutomaticChecks</key>\n\t<false/>"
    if new in text:
        return text, False
    return replace_once(text, old, new, what="Info.plist SUEnableAutomaticChecks"), True


# ---- 3. 菜单：去掉 Check for Updates… ----
APP_OLD = """                    CommandGroup(after: .appInfo) {
                        Button("Check for Updates…") { applicationDelegate.updater.checkForUpdates() }
                    }
"""
APP_NEW = """                    // Local Intel build: the upstream feed ships an arm64-only DMG that would
                    // replace this x86_64 build. Keep the menu item out entirely.
                    // Restore on upstream upgrade — see UPGRADE.md, section 三.
                    // CommandGroup(after: .appInfo) {
                    //     Button("Check for Updates…") { applicationDelegate.updater.checkForUpdates() }
                    // }
"""


def patch_app_menu(text: str) -> tuple[str, bool]:
    if APP_NEW in text:
        return text, False
    return replace_once(text, APP_OLD, APP_NEW, what="CompositorApp.swift 更新菜单项"), True


# ---- 4. 设置页：更新开关与按钮改为 inert ----
SETTINGS_OLD = """                    Toggle("Check for updates automatically", isOn: Binding(get: { checksAutomatically }, set: {
                        checksAutomatically = $0
                        updater.automaticallyChecksForUpdates = $0
                    }))
                    .toggleStyle(.checkbox)
                    Button {
                        updater.checkForUpdates()
                    } label: {
                        Text("Check for Updates…").padding(.horizontal, 14)
                    }
                    .buttonStyle(EditorToolbarPillStyle())
                    .disabled(!canCheck)
"""
SETTINGS_NEW = """                    // Local Intel build: the upstream feed ships an arm64-only DMG that would
                    // replace this x86_64 build, so both switches below are inert.
                    // Restore on upstream upgrade — see UPGRADE.md, section 三.
                    Toggle("Check for updates automatically", isOn: Binding(get: { checksAutomatically }, set: { _ in }))
                    .toggleStyle(.checkbox)
                    .disabled(true)
                    Button {
                    } label: {
                        Text("Check for Updates…").padding(.horizontal, 14)
                    }
                    .buttonStyle(EditorToolbarPillStyle())
                    .disabled(true)
"""


def patch_settings(text: str) -> tuple[str, bool]:
    if SETTINGS_NEW in text:
        return text, False
    return replace_once(text, SETTINGS_OLD, SETTINGS_NEW, what="CompositorSettingsView.swift 更新控件"), True


# ---- 5. 启动时不启动 Sparkle updater ----
DELEGATE_OLD = """            do { try self?.updater.start() } catch { NSLog("Sparkle didn't start: \\(error)") }
"""
DELEGATE_NEW = """            // Local Intel build: the upstream feed ships an arm64-only DMG that would replace
            // this x86_64 build, and Sparkle's persisted preference can still ask for checks
            // even when Info.plist says no. Leave the updater unstarted.
            // Restore on upstream upgrade — see UPGRADE.md, section 三.
            // do { try self?.updater.start() } catch { NSLog("Sparkle didn't start: \\(error)") }
"""


def patch_delegate(text: str) -> tuple[str, bool]:
    if DELEGATE_NEW in text:
        return text, False
    return replace_once(text, DELEGATE_OLD, DELEGATE_NEW, what="CompositorApplicationDelegate.swift updater.start()"), True


# ---- 6. libwebp：裁剪树只有 NEON 实现，x86_64 关掉 SSE/AVX 走纯 C 路径 ----
CPU_ANCHOR = "// WEBP_HAVE_* are used to indicate the presence of the instruction set in dsp\n"
CPU_INJECT = (
    "// Local Intel build: this trimmed tree ships only NEON kernels, no SSE/AVX\n"
    "// sources, so keep x86_64 on the portable C paths (see UPGRADE.md section 二).\n"
    "#if defined(__x86_64__) || defined(__i386__)\n"
    "#define WEBP_NO_X86_SIMD\n"
    "#endif\n\n"
)
CPU_CONDS = [
    "#if (defined(__SSE2__) || defined(WEBP_MSC_SSE2)) && \\\n    (!defined(HAVE_CONFIG_H) || defined(WEBP_HAVE_SSE2))\n",
    "#if (defined(__SSE4_1__) || defined(WEBP_MSC_SSE41)) && \\\n    (!defined(HAVE_CONFIG_H) || defined(WEBP_HAVE_SSE41))\n",
    "#if (defined(__AVX2__) || defined(WEBP_MSC_AVX2)) && \\\n    (!defined(HAVE_CONFIG_H) || defined(WEBP_HAVE_AVX2))\n",
]


def patch_cpu_h(text: str) -> tuple[str, bool]:
    if "WEBP_NO_X86_SIMD" in text:
        return text, False
    text = replace_once(text, CPU_ANCHOR, CPU_INJECT + CPU_ANCHOR, what="libwebp cpu.h 注入 WEBP_NO_X86_SIMD")
    for cond in CPU_CONDS:
        patched = cond.rstrip("\n") + " && \\\n    !defined(WEBP_NO_X86_SIMD)\n"
        text = replace_once(text, cond, patched, what="libwebp cpu.h SIMD 条件")
    return text, True


# ---- 7. README：声明这是 Intel Mac 本地分支 ----
def readme_block(version: str | None) -> str:
    ver = f", version {version}" if version else ""
    ver_zh = f" Compositor {version}" if version else ""
    return f"""
> **Intel Mac build (x86_64) — this fork{ver}.**
> Upstream ships arm64-only releases, so the official DMG and Homebrew cask do not run on an
> Intel Mac. This branch builds and runs there, and keeps the arm64 update feed from replacing
> it. 本分支为 Intel Mac（x86_64）构建{ver_zh}；上游只发布 arm64 包，在 Intel 机器上无法运行。
>
> What it changes:
> - `ARCHS = x86_64` in both project-level build configurations
> - Sparkle never starts: the update menu item and the Settings update controls are inert, and
>   `SUEnableAutomaticChecks` is off, so the arm64-only feed cannot overwrite this build
> - libwebp's x86 SIMD is off (`WEBP_NO_X86_SIMD`): the trimmed libwebp tree ships NEON only
> - the bundled `compositor-mcp` helper is signed along with the app
> - build, signing and verification steps, plus the known pitfalls: [UPGRADE.md](UPGRADE.md) (Chinese)
>
> The upstream project description follows.
"""


def patch_readme_factory(version: str | None):
    marker = "Intel Mac build (x86_64)"
    block = readme_block(version)

    def patch(text: str) -> tuple[str, bool]:
        if marker in text:
            return text, False
        return replace_once(text, "# Compositor\n", "# Compositor\n" + block, what="README Intel 说明"), True

    return patch


PATCHES = [
    ("1-pbxproj-archs", "Compositor.xcodeproj/project.pbxproj", patch_pbxproj),
    ("2-info-plist-autochecks", "Config/Info.plist", patch_info_plist),
    ("3-app-menu", "Compositor/CompositorApp.swift", patch_app_menu),
    ("4-settings-inert", "Compositor/UI/CompositorSettingsView.swift", patch_settings),
    ("5-updater-not-started", "Compositor/IO/CompositorApplicationDelegate.swift", patch_delegate),
    ("6-libwebp-x86-scalar", "Compositor/ThirdParty/libwebp/src/dsp/cpu.h", patch_cpu_h),
]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("repo", type=Path, help="Compositor 仓库目录")
    parser.add_argument("--tag", help="上游 tag（如 v2.2.1），写进 README 说明")
    parser.add_argument("--check", action="store_true", help="只检查不写入")
    args = parser.parse_args()

    repo = args.repo.resolve()
    if not (repo / "Compositor.xcodeproj").is_dir():
        print(f"✗ {repo} 看起来不是 Compositor 仓库", file=sys.stderr)
        return 1
    version = args.tag.lstrip("v") if args.tag else None
    patches = PATCHES + [("7-readme-intel-note", "README.md", patch_readme_factory(version))]

    failures = 0
    changed = 0
    for name, rel, fn in patches:
        path = repo / rel
        if not path.is_file():
            print(f"✗ {name}: 找不到文件 {rel}")
            failures += 1
            continue
        text = path.read_text(encoding="utf-8")
        try:
            new_text, applied = fn(text)
        except PatchError as exc:
            print(f"✗ {name}: {exc}")
            failures += 1
            continue
        if applied:
            if args.check:
                print(f"✗ {name}: 未应用（{rel}）")
                failures += 1
                continue
            path.write_text(new_text, encoding="utf-8")
            changed += 1
            print(f"✓ {name}: 已应用 → {rel}")
        else:
            print(f"✓ {name}: 已是最新")

    if failures:
        print(f"\n✗ {failures} 处补丁失败；上游可能改动了对应源码，需要人工处理（见 UPGRADE.md §二）")
        return 1
    print(f"\n✓ 7 处补丁全部就位（本次写入 {changed} 处）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
