"""Version-sequence end-to-end tests through the updater entry point."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import _support  # noqa: F401
import fakes  # noqa: E402

import update_formula  # noqa: E402
from tap_core import ARCHIVE_NAMES, MANIFEST_NAME  # noqa: E402


class FormulaVersionSequenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base_payloads = fakes.release_payloads()
        self.base_formula = fakes.formula_for(self.base_payloads, "v0.1.0")
        self.repo = fakes.init_tap_repo(
            Path(self.tmp.name) / "tap", self.base_formula
        )
        self.formula_path = self.repo / "Formula" / "dattobcdr-mcp.rb"

    def updater_argv(self, tag: str) -> list[str]:
        return ["--trigger", "workflow_dispatch",
            "--product", "dattobcdr-mcp", "--tag", tag, "--repo-root", str(self.repo)]

    def head(self) -> str:
        return fakes.git("rev-parse", "HEAD", cwd=self.repo).strip()

    def test_newer_version_updates_and_commits(self):
        transport = fakes.FakeTransport()
        fakes.serve_release(transport, self.base_payloads, "v0.1.0")
        newer = fakes.release_payloads(b"\x7fELF-newer-binary", tag="v0.2.0")
        fakes.serve_release(transport, newer, "v0.2.0")
        before = self.head()
        code = fakes.run_updater(self.updater_argv("v0.2.0"), transport)
        self.assertEqual(code, 0)
        self.assertEqual(
            self.formula_path.read_text(encoding="utf-8"),
            fakes.formula_for(newer, "v0.2.0"),
        )
        self.assertNotEqual(self.head(), before)
        self.assertIn("v0.2.0", self.formula_path.read_text(encoding="utf-8"))

    def test_older_version_is_rejected_unchanged(self):
        transport = fakes.FakeTransport()
        fakes.serve_release(transport, self.base_payloads, "v0.0.9")
        before = self.head()
        code = fakes.run_updater(self.updater_argv("v0.0.9"), transport)
        self.assertEqual(code, 1)
        self.assertEqual(
            self.formula_path.read_text(encoding="utf-8"), self.base_formula
        )
        self.assertEqual(self.head(), before)

    def test_same_version_identical_is_noop(self):
        transport = fakes.FakeTransport()
        fakes.serve_release(transport, self.base_payloads, "v0.1.0")
        before = self.head()
        code = fakes.run_updater(self.updater_argv("v0.1.0"), transport)
        self.assertEqual(code, 0)
        self.assertEqual(
            self.formula_path.read_text(encoding="utf-8"), self.base_formula
        )
        self.assertEqual(self.head(), before)

    def test_same_version_altered_platform_bytes_are_rejected(self):
        altered = fakes.release_payloads()
        altered[ARCHIVE_NAMES[3]] = fakes.build_archive_bytes(b"\x7fELF-tampered")
        altered[MANIFEST_NAME] = fakes.manifest_bytes(altered)
        transport = fakes.FakeTransport()
        fakes.serve_release(transport, altered, "v0.1.0")
        code = fakes.run_updater(self.updater_argv("v0.1.0"), transport)
        self.assertEqual(code, 1)
        self.assertEqual(
            self.formula_path.read_text(encoding="utf-8"), self.base_formula
        )

    def test_malformed_existing_formula_is_rejected(self):
        (self.repo / "Formula" / "dattobcdr-mcp.rb").write_text("garbage", encoding="utf-8")
        transport = fakes.FakeTransport()
        fakes.serve_release(transport, self.base_payloads, "v0.1.0")
        code = fakes.run_updater(self.updater_argv("v0.1.0"), transport)
        self.assertEqual(code, 1)
        self.assertEqual(
            self.formula_path.read_text(encoding="utf-8"), "garbage"
        )

    def test_nonexistent_tag_is_an_actionable_failure(self):
        transport = fakes.FakeTransport()
        transport.on_json(
            "GET", "/repos/jakewimmer/dattobcdr-mcp/releases/tags/v9.9.9", (404, None)
        )
        code = fakes.run_updater(self.updater_argv("v9.9.9"), transport)
        self.assertEqual(code, 1)


if __name__ == "__main__":
    unittest.main()
