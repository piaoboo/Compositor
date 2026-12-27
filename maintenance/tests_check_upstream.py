#!/usr/bin/env python3
"""check_upstream.py 的单元测试（stdlib unittest，无第三方依赖）。

跑法：/usr/bin/python3 ~/Projects/compositor-maintenance/tests_check_upstream.py
"""
from __future__ import annotations

import contextlib
import io
import json
import plistlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_upstream as cu


class VersionParsingTests(unittest.TestCase):
    def test_parses_tag_with_and_without_v_prefix(self):
        self.assertEqual(cu.parse_version("v2.2.1"), (2, 2, 1))
        self.assertEqual(cu.parse_version("2.2.1"), (2, 2, 1))
        self.assertEqual(cu.parse_version(" v1.9 "), (1, 9))

    def test_rejects_non_version_strings(self):
        for bad in ("", "latest", "v2.2.1-beta", "release-2", None, 221):
            self.assertIsNone(cu.parse_version(bad), f"{bad!r} 不该被解析成版本")


class JudgeTests(unittest.TestCase):
    def test_remote_higher_is_newer(self):
        self.assertEqual(cu.judge("v2.2.2", "2.2.1"), "newer")
        self.assertEqual(cu.judge("v2.10.0", "2.9.9"), "newer")

    def test_same_version_with_different_prefix_is_equal(self):
        self.assertEqual(cu.judge("v2.2.1", "2.2.1"), "equal")
        self.assertEqual(cu.judge("v1.9", "1.9.0"), "equal")

    def test_local_higher_is_not_reported_as_newer(self):
        self.assertEqual(cu.judge("v2.2.1", "2.2.2"), "local_ahead")

    def test_unparseable_version_is_invalid_not_equal(self):
        self.assertEqual(cu.judge("v2.2.1", "dev"), "invalid")
        self.assertEqual(cu.judge("", "2.2.1"), "invalid")


class LatestTagTests(unittest.TestCase):
    def test_picks_numeric_max_not_lexicographic_or_arbitrary_tag(self):
        tags = ["v1.9", "v2.9", "v2.10", "latest", "v2.2.1"]
        self.assertEqual(cu.latest_tag(tags), "v2.10")

    def test_pads_shorter_versions_before_comparing(self):
        self.assertEqual(cu.latest_tag(["v2.2.1", "v2.2"]), "v2.2.1")

    def test_returns_none_when_no_version_tag(self):
        self.assertIsNone(cu.latest_tag([]))
        self.assertIsNone(cu.latest_tag(["latest", "stable"]))


class RemoteTagsTests(unittest.TestCase):
    def test_reads_tags_from_origin_and_ignores_non_tag_refs(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            work = root / "work"
            work.mkdir()
            git = ["git", "-C", str(work)]
            subprocess.run(["git", "init", "-q"], cwd=work, check=True)
            subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=work, check=True)
            subprocess.run(["git", "config", "user.name", "t"], cwd=work, check=True)
            (work / "a.txt").write_text("x\n", encoding="utf-8")
            subprocess.run(git + ["add", "a.txt"], check=True)
            subprocess.run(git + ["commit", "-q", "-m", "init"], check=True)
            for tag in ("v2.2.0", "v2.2.1", "not-a-version"):
                subprocess.run(git + ["tag", tag], check=True)
            bare = root / "origin.git"
            subprocess.run(["git", "clone", "-q", "--bare", str(work), str(bare)], check=True)
            clone = root / "clone"
            subprocess.run(["git", "clone", "-q", str(bare), str(clone)], check=True)

            tags = cu.remote_tags(clone)

            self.assertIn("v2.2.1", tags)
            self.assertIn("not-a-version", tags)
            self.assertEqual(cu.latest_tag(tags), "v2.2.1")

    def test_missing_repo_raises_runtime_error(self):
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(RuntimeError):
                cu.remote_tags(Path(td) / "no-such-repo")


class LocalAppVersionTests(unittest.TestCase):
    def test_reads_version_and_build_from_info_plist(self):
        with tempfile.TemporaryDirectory() as td:
            app = Path(td) / "Compositor.app"
            contents = app / "Contents"
            contents.mkdir(parents=True)
            with (contents / "Info.plist").open("wb") as fh:
                plistlib.dump({"CFBundleShortVersionString": "2.2.1",
                               "CFBundleVersion": "96"}, fh)
            self.assertEqual(cu.local_app_version(app), ("2.2.1", "96"))

    def test_missing_plist_raises_runtime_error(self):
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(RuntimeError):
                cu.local_app_version(Path(td) / "Nope.app")

    def test_missing_version_key_raises_runtime_error(self):
        with tempfile.TemporaryDirectory() as td:
            app = Path(td) / "Compositor.app"
            contents = app / "Contents"
            contents.mkdir(parents=True)
            with (contents / "Info.plist").open("wb") as fh:
                plistlib.dump({"CFBundleVersion": "96"}, fh)
            with self.assertRaises(RuntimeError):
                cu.local_app_version(app)


class RunTests(unittest.TestCase):
    def _run(self, tag, version, *, as_json=False):
        calls = []
        with tempfile.TemporaryDirectory() as td:
            state = Path(td) / "state.json"
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                rc = cu.run(tag, version, "96", as_json=as_json,
                            notify_fn=lambda t, b: calls.append((t, b)),
                            state_path=state)
            state_data = json.loads(state.read_text(encoding="utf-8")) if state.exists() else None
        return rc, out.getvalue(), err.getvalue(), calls, state_data

    def test_newer_writes_state_notifies_and_returns_2(self):
        rc, out, err, calls, state = self._run("v2.2.2", "2.2.1")
        self.assertEqual(rc, 2)
        self.assertEqual(len(calls), 1)
        self.assertIn("v2.2.2", calls[0][1])
        self.assertIsNotNone(state)
        self.assertTrue(state["needs_upgrade"])
        self.assertEqual(state["remote_tag"], "v2.2.2")
        self.assertEqual(state["local_version"], "2.2.1")
        self.assertIn("./build.sh v2.2.2", state["next_step"])

    def test_newer_json_keeps_stdout_valid_json_and_warns_on_stderr(self):
        rc, out, err, calls, state = self._run("v2.2.2", "2.2.1", as_json=True)
        self.assertEqual(rc, 2)
        parsed = json.loads(out)
        self.assertTrue(parsed["needs_upgrade"])
        self.assertIn("⚠️", err)
        self.assertEqual(len(calls), 1)

    def test_equal_is_silent_rc0_and_writes_nothing(self):
        rc, out, err, calls, state = self._run("v2.2.1", "2.2.1")
        self.assertEqual(rc, 0)
        self.assertIsNone(state)
        self.assertEqual(calls, [])
        self.assertIn("无需升级", out)

    def test_local_ahead_is_rc0_without_notification_or_state(self):
        rc, out, err, calls, state = self._run("v2.2.1", "2.2.2")
        self.assertEqual(rc, 0)
        self.assertIsNone(state)
        self.assertEqual(calls, [])

    def test_invalid_input_returns_1_and_writes_nothing(self):
        rc, out, err, calls, state = self._run("not-a-tag", "2.2.1")
        self.assertEqual(rc, 1)
        self.assertIsNone(state)
        self.assertEqual(calls, [])
        self.assertIn("无法给出结论", err)


if __name__ == "__main__":
    unittest.main(verbosity=2)
