"""Atomic formula replacement: failures leave the previous formula intact."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import _support  # noqa: F401
import fakes  # noqa: E402

import update_formula  # noqa: E402
from tap_core import formula_source, parse_formula_version  # noqa: E402


class AtomicFormulaFailureTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.old_payloads = fakes.release_payloads()
        self.old_formula = fakes.formula_for(self.old_payloads, "v0.1.0")
        self.repo = fakes.init_tap_repo(
            Path(self.tmp.name) / "tap", self.old_formula
        )
        self.formula_path = self.repo / "Formula" / "dattobcdr-mcp.rb"

    def failing_release(self) -> tuple[fakes.FakeTransport, list[str]]:
        new_payloads = fakes.release_payloads(b"\x7fELF-v02", tag="v0.2.0")
        transport = fakes.FakeTransport()
        fakes.serve_release(transport, new_payloads, "v0.2.0")
        argv = [
            "--trigger", "workflow_dispatch",
            "--product", "dattobcdr-mcp",
            "--tag", "v0.2.0",
            "--repo-root", str(self.repo),
        ]
        return transport, argv

    def test_write_failure_leaves_old_formula_intact(self):
        transport, argv = self.failing_release()
        with mock.patch.object(
            update_formula, "_write_tmp", side_effect=OSError("disk full")
        ):
            code = fakes.run_updater(argv, transport)
        self.assertEqual(code, 1)
        self.assertEqual(self.formula_path.read_text(encoding="utf-8"), self.old_formula)
        self.assertEqual(list((self.repo / "Formula").glob("*.tmp-*")), [])

    def test_replace_failure_leaves_old_formula_intact(self):
        transport, argv = self.failing_release()
        real_replace = __import__("os").replace

        def failing_replace(src, dst):
            if str(dst).endswith("dattobcdr-mcp.rb"):
                raise OSError("injected replace failure")
            return real_replace(src, dst)

        with mock.patch.object(
            update_formula.os, "replace", side_effect=failing_replace
        ):
            code = fakes.run_updater(argv, transport)
        self.assertEqual(code, 1)
        self.assertEqual(self.formula_path.read_text(encoding="utf-8"), self.old_formula)
        self.assertEqual(list((self.repo / "Formula").glob("*.tmp-*")), [])

    def test_successful_replacement_swaps_content(self):
        new_payloads = fakes.release_payloads(b"\x7fELF-v02", tag="v0.2.0")
        transport = fakes.FakeTransport()
        fakes.serve_release(transport, new_payloads, "v0.2.0")
        argv = [
            "--trigger", "workflow_dispatch",
            "--product", "dattobcdr-mcp",
            "--tag", "v0.2.0",
            "--repo-root", str(self.repo),
        ]
        code = fakes.run_updater(argv, transport)
        self.assertEqual(code, 0)
        new_text = self.formula_path.read_text(encoding="utf-8")
        self.assertEqual(parse_formula_version(new_text), "0.2.0")
        self.assertEqual(new_text, formula_source(fakes.bundle_for(new_payloads, "v0.2.0")))

    def test_push_failure_still_leaves_formula_written_but_remote_unchanged(self):
        # A failed push is a safe stop: local commit exists, remote unchanged,
        # and the run must be retried against fresh main.
        transport, argv = self.failing_release()
        with mock.patch.object(
            update_formula,
            "run_git",
            side_effect=update_formula.UpdaterError("git push failed with exit 1: non-fast-forward"),
        ):
            code = fakes.run_updater(argv, transport)
        self.assertEqual(code, 1)
        self.assertEqual(parse_formula_version(self.formula_path.read_text(encoding="utf-8")), "0.2.0")


if __name__ == "__main__":
    unittest.main()
