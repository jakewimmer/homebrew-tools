"""AC.4 bootstrap cases: absent formula behavior across release states."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import _support  # noqa: F401
import fakes  # noqa: E402

from tap_core import ARCHIVE_NAMES, MANIFEST_NAME  # noqa: E402


class TapBootstrapCasesTests(unittest.TestCase):
    """Named cases: absent formula + no release / valid release / invalid release."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.remote = Path(self.tmp.name) / "origin.git"
        self.repo = fakes.init_tap_repo(Path(self.tmp.name) / "tap", None, with_origin=False)
        self.seed_bare_remote()

    def seed_bare_remote(self) -> None:
        fakes.init_bare_remote(self.remote)
        fakes.git("remote", "add", "origin", str(self.remote), cwd=self.repo)
        fakes.git("push", "-q", "origin", "main", cwd=self.repo)

    def remote_head(self) -> str:
        return fakes.git("rev-parse", "origin/main", cwd=self.repo).strip()

    def test_no_stable_release_is_successful_noop(self):
        transport = fakes.FakeTransport()
        transport.on_json(
            "GET", "/repos/jakewimmer/dattobcdr-mcp/releases?per_page=100&page=1", (200, [])
        )
        code = fakes.run_updater(
            ["--trigger", "schedule",
            "--product", "dattobcdr-mcp", "--repo-root", str(self.repo)], transport
        )
        self.assertEqual(code, 0)
        self.assertFalse((self.repo / "Formula" / "dattobcdr-mcp.rb").exists())
        self.assertEqual(self.remote_head(), fakes.git("rev-parse", "HEAD", cwd=self.repo).strip())

    def test_valid_first_release_creates_formula(self):
        payloads = fakes.release_payloads()
        transport = fakes.FakeTransport()
        fakes.serve_release(transport, payloads, "v0.1.0")
        code = fakes.run_updater(
            ["--trigger", "workflow_dispatch",
            "--product", "dattobcdr-mcp", "--tag", "v0.1.0", "--repo-root", str(self.repo)],
            transport,
        )
        self.assertEqual(code, 0)
        formula_text = (self.repo / "Formula" / "dattobcdr-mcp.rb").read_text(encoding="utf-8")
        self.assertEqual(formula_text, fakes.formula_for(payloads, "v0.1.0"))
        # The formula commit was pushed to the enrolled remote.
        self.remote_head()  # origin/main resolves
        remote_formula = fakes.git("show", "origin/main:Formula/dattobcdr-mcp.rb", cwd=self.repo)
        self.assertEqual(remote_formula, formula_text)

    def test_invalid_release_leaves_tap_absent(self):
        payloads = fakes.release_payloads()
        del payloads[ARCHIVE_NAMES[0]]
        del payloads[MANIFEST_NAME]
        transport = fakes.FakeTransport()
        fakes.serve_release(transport, payloads, "v0.1.0")
        code = fakes.run_updater(
            ["--trigger", "workflow_dispatch",
            "--product", "dattobcdr-mcp", "--tag", "v0.1.0", "--repo-root", str(self.repo)],
            transport,
        )
        self.assertEqual(code, 1)
        self.assertFalse((self.repo / "Formula" / "dattobcdr-mcp.rb").exists())

    def test_dispatch_payload_is_only_a_hint(self):
        # A dispatch claiming a tag that does not match the authoritative
        # release data fails: the release itself is re-fetched and re-verified.
        payloads = fakes.release_payloads()
        transport = fakes.FakeTransport()
        fakes.serve_release(transport, payloads, "v0.1.0")
        transport.on_json(
            "GET", "/repos/jakewimmer/dattobcdr-mcp/releases/tags/v0.9.9", (404, None)
        )
        code = fakes.run_updater(
            ["--trigger", "workflow_dispatch",
            "--product", "dattobcdr-mcp", "--tag", "v0.9.9", "--repo-root", str(self.repo)],
            transport,
        )
        self.assertEqual(code, 1)
        self.assertFalse((self.repo / "Formula" / "dattobcdr-mcp.rb").exists())


if __name__ == "__main__":
    unittest.main()
