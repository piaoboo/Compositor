#!/usr/bin/env python3
"""每周自检：上游 Compositor 有没有发新版。

只回答一件事：**上游最新 tag ≠ 本地已装的 /Applications/Compositor.app 版本吗？**
是   → 写凭证到 upstream-state.json，并（可选）弹系统通知，退出码 2。
否   → 什么都不写，退出码 0（本地版本高于上游也算 0，不催人降级）。
查不到（网络/仓库/tag 畸形）→ 退出码 1，**不算「有新版本」**，也不覆盖旧凭证。

上游只发布 arm64 DMG；这台 Intel 机器每次升级都要用
`./build.sh <tag>` 重编（见 UPGRADE.md）。本脚本只负责发现新版，不自动编译。

用法
----
    python3 ~/Projects/compositor-maintenance/check_upstream.py            # 人工跑
    python3 ~/Projects/compositor-maintenance/check_upstream.py --notify   # 有新版时弹 macOS 通知
    python3 ~/Projects/compositor-maintenance/check_upstream.py --json     # 机器读

环境变量（一般不用设）：
    COMPOSITOR_REPO  默认 ~/Projects/compositor-upstream（用其 origin 查询 tag）
    COMPOSITOR_APP   默认 /Applications/Compositor.app

退出码：0 = 已是最新；2 = 上游有新版本；1 = 查询失败（不是「没更新」）
"""
from __future__ import annotations

import argparse
import json
import os
import plistlib
import re
import subprocess
import sys
import time
from pathlib import Path

# 凭证落这里（不放 /tmp：/tmp 会被清，而它要记录「上次看到新版是什么时候」）。
STATE = Path(__file__).resolve().parent / "upstream-state.json"

DEFAULT_REPO = Path.home() / "Projects" / "compositor-upstream"
DEFAULT_APP = Path("/Applications/Compositor.app")
MACOS_NOTIFY = "/usr/bin/osascript"
GIT_TIMEOUT_SECONDS = 30

# 上游 tag 形如 v2.2.1 / v1.9 / v2.0；非版本 tag 忽略。
VERSION_RE = re.compile(r"^v?(\d+(?:\.\d+)*)$")


def parse_version(text) -> tuple | None:
    """'v2.2.1' / '2.2.1' → (2, 2, 1)；不是纯数字版本 → None。"""
    if not isinstance(text, str):
        return None
    m = VERSION_RE.match(text.strip())
    if not m:
        return None
    return tuple(int(part) for part in m.group(1).split("."))


def judge(remote_tag: str, local_version: str) -> str:
    """上游 tag 与本地版本的比较结论。**唯一一条判据**，别在 main 里再算一遍。

    返回 "newer" / "equal" / "local_ahead" / "invalid"。
    区分「不同」和「更新」：本地比上游还高时不催升级，避免误报让人降级。
    'v1.9' 与 '1.9.0' 补零后相等，不能因为长度不同判成新版。
    """
    remote_key = parse_version(remote_tag)
    local_key = parse_version(local_version)
    if remote_key is None or local_key is None:
        return "invalid"
    width = max(len(remote_key), len(local_key))
    remote_key = remote_key + (0,) * (width - len(remote_key))
    local_key = local_key + (0,) * (width - len(local_key))
    if remote_key > local_key:
        return "newer"
    if remote_key < local_key:
        return "local_ahead"
    return "equal"


def latest_tag(tags) -> str | None:
    """从远端 tag 列表里挑出版本号最大的一个；没有合法版本 tag → None。"""
    best_tag = None
    best_key = None
    for tag in tags:
        key = parse_version(tag)
        if key is None:
            continue
        width = max(len(key), len(best_key)) if best_key is not None else len(key)
        padded = key + (0,) * (width - len(key))
        best_padded = (best_key + (0,) * (width - len(best_key))
                       if best_key is not None else None)
        if best_padded is None or padded > best_padded:
            best_tag, best_key = tag, key
    return best_tag


def remote_tags(repo: Path) -> list[str]:
    """`git ls-remote --tags origin` 拿上游 tag 列表（不依赖 GitHub API 限额）。"""
    try:
        r = subprocess.run(
            ["git", "-C", str(repo), "ls-remote", "--tags", "--refs", "origin"],
            capture_output=True, text=True, timeout=GIT_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f"git ls-remote 失败：{exc}") from exc
    if r.returncode != 0:
        err = (r.stderr or "").strip().splitlines()
        detail = err[-1] if err else f"rc={r.returncode}"
        raise RuntimeError(detail)
    tags = []
    for line in r.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) == 2 and parts[1].startswith("refs/tags/"):
            tags.append(parts[1][len("refs/tags/"):])
    return tags


def local_app_version(app: Path = DEFAULT_APP) -> tuple[str, str]:
    """读已安装 App 的 Info.plist，返回 (CFBundleShortVersionString, CFBundleVersion)。"""
    info_path = app / "Contents" / "Info.plist"
    try:
        with info_path.open("rb") as fh:
            info = plistlib.load(fh)
    except (OSError, plistlib.InvalidFileException) as exc:
        raise RuntimeError(f"读不到 {info_path}：{exc}") from exc
    version = str(info.get("CFBundleShortVersionString") or "").strip()
    if not version:
        raise RuntimeError(f"{info_path} 里没有 CFBundleShortVersionString")
    build = str(info.get("CFBundleVersion") or "").strip()
    return version, build


def notify(title: str, body: str) -> bool:
    """弹一条系统通知。参数经 on run argv 传入，避开 AppleScript 转义/注入。"""
    script = ("on run argv\n"
              "  display notification (item 2 of argv) with title (item 1 of argv)\n"
              "end run")
    try:
        r = subprocess.run([MACOS_NOTIFY, "-e", script, title, body],
                           timeout=10, capture_output=True)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"（通知没发出去：{exc}）", file=sys.stderr)
        return False
    if r.returncode != 0:
        err = (r.stderr or b"").decode("utf-8", "replace").strip()
        print(f"（通知没发出去：osascript rc={r.returncode} {err[:160]}）",
              file=sys.stderr)
        return False
    return True


def run(remote_tag: str, local_version: str, local_build: str = "", *,
        as_json: bool = False, notify_fn=None,
        state_path: Path | None = None) -> int:
    """给一份远端 tag 和本地版本，出结论。不碰网络、不碰真通知，所以能测。"""
    state_path = STATE if state_path is None else state_path
    verdict = judge(remote_tag, local_version)

    if verdict == "invalid":
        reason = ("上游返回的 tag 不是版本号" if parse_version(remote_tag) is None
                  else "本地已装版本号无法解析")
        msg = f"探针无法给出结论：{reason}（远端 {remote_tag!r}，本地 {local_version!r}）"
        print(f"✗ {msg}", file=sys.stderr)
        if as_json:
            print(json.dumps({"checked_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                              "remote_tag": remote_tag,
                              "local_version": local_version,
                              "error": msg}, ensure_ascii=False, indent=2))
        return 1

    result = {
        "checked_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "remote_tag": remote_tag,
        "local_version": local_version,
        "local_build": local_build,
        "verdict": verdict,
        "needs_upgrade": verdict == "newer",
        "next_step": (f"cd ~/Projects/compositor-maintenance && ./build.sh {remote_tag}"
                      if verdict == "newer" else None),
    }

    if as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"上游最新：{remote_tag}")
        print(f"本地已装：{local_version}" + (f" (build {local_build})" if local_build else ""))

    if verdict != "newer":
        if not as_json:
            print("✅ 无需升级" if verdict == "equal" else "✅ 本地版本高于上游，无需升级")
        return 0

    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(result, ensure_ascii=False, indent=2),
                          encoding="utf-8")

    msg = f"上游 {remote_tag} 已发布，本地 {local_version} 待升级"
    # --json 时正文走 stderr，保证 stdout 仍是合法 JSON。
    out = sys.stderr if as_json else sys.stdout
    print(f"⚠️ {msg}", file=out)
    print(f"   下一步：{result['next_step']}", file=out)
    if notify_fn is not None:
        notify_fn("Compositor 有新版本", f"{msg}。{result['next_step']}")
    return 2


def main() -> int:
    ap = argparse.ArgumentParser(description="检查上游 Compositor 有无新版")
    ap.add_argument("--notify", action="store_true", help="有新版时弹系统通知")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    args = ap.parse_args()

    repo = Path(os.environ.get("COMPOSITOR_REPO", str(DEFAULT_REPO)))
    app = Path(os.environ.get("COMPOSITOR_APP", str(DEFAULT_APP)))

    try:
        tag = latest_tag(remote_tags(repo))
    except RuntimeError as exc:
        # 刻意不改 STATE：查不到不等于「没有新版」。
        print(f"✗ 查不到上游版本：{exc}", file=sys.stderr)
        if args.notify:
            # 探针失效本身也要吵一次：静默失效比没有探针更危险。
            notify("Compositor 探针失效", "查不到上游版本，请检查网络或代理")
        return 1
    if tag is None:
        print("✗ 查不到上游版本：origin 没有任何版本 tag", file=sys.stderr)
        if args.notify:
            notify("Compositor 探针失效", "上游仓库没有版本 tag，请检查 origin")
        return 1

    try:
        version, build = local_app_version(app)
    except RuntimeError as exc:
        print(f"✗ 查不到本地已安装版本：{exc}", file=sys.stderr)
        if args.notify:
            notify("Compositor 探针失效", f"读不到 {app} 的版本")
        return 1

    return run(tag, version, build, as_json=args.json,
               notify_fn=notify if args.notify else None)


if __name__ == "__main__":
    sys.exit(main())
