"""Stale push rejection: no force, no automatic stale retry, fresh rerun works."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import _support  # noqa: F401
import fakes  # noqa: E402

import update_formula  # noqa: E402


class StalePushRejectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.remote = self.root / "origin.git"
        fakes.init_bare_remote(self.remote)
        self.updater_repo = fakes.init_tap_repo(
            self.root / "tap-a", None, with_origin=False
        )
        fakes.git("remote", "add", "origin", str(self.remote), cwd=self.updater_repo)
        fakes.git("push", "-q", "origin", "main", cwd=self.updater_repo)

    def remote_head(self) -> str:
        return fakes.git("rev-parse", "refs/heads/main", cwd=self.remote).strip()

    def test_conflicting_writer_makes_push_fail_without_force(self):
        # Competing writer advances origin/main behind the updater's back.
        # A real clone keeps the history shared, avoiding an unrelated-histories
        # pull that would make the setup depend on commit timestamps.
        competitor = self.root / "tap-b"
        fakes.git("clone", "-q", str(self.remote), str(competitor), cwd=self.root)
        fakes.git("config", "user.email", "test@example.com", cwd=competitor)
        fakes.git("config", "user.name", "tap-test", cwd=competitor)
        (competitor / "COMPETING.md").write_text("competing change\n", encoding="utf-8")
        fakes.git("add", "COMPETING.md", cwd=competitor)
        fakes.git("commit", "-q", "-m", "competing", cwd=competitor)
        fakes.git("push", "-q", "origin", "main", cwd=competitor)
        competing_head = self.remote_head()

        payloads = fakes.release_payloads()
        transport = fakes.FakeTransport()
        fakes.serve_release(transport, payloads, "v0.1.0")
        code = fakes.run_updater(
            [
                "--trigger", "workflow_dispatch",
            "--product", "dattobcdr-mcp",
                "--tag", "v0.1.0",
                "--repo-root", str(self.updater_repo),
            ],
            transport,
        )
        # The stale push failed; the remote keeps the competing commit.
        self.assertEqual(code, 1)
        self.assertEqual(self.remote_head(), competing_head)

    def test_fresh_checkout_rerun_succeeds(self):
        payloads = fakes.release_payloads()
        transport = fakes.FakeTransport()
        fakes.serve_release(transport, payloads, "v0.1.0")
        fresh = self.root / "tap-c"
        fakes.git("clone", "-q", str(self.remote), str(fresh), cwd=self.root)
        fakes.git("config", "user.email", "test@example.com", cwd=fresh)
        fakes.git("config", "user.name", "tap-test", cwd=fresh)
        code = fakes.run_updater(
            ["--trigger", "workflow_dispatch",
            "--product", "dattobcdr-mcp", "--tag", "v0.1.0", "--repo-root", str(fresh)],
            transport,
        )
        self.assertEqual(code, 0)
        pushed = fakes.git("show", "origin/main:Formula/dattobcdr-mcp.rb", cwd=fresh)
        self.assertEqual(pushed, fakes.formula_for(payloads, "v0.1.0"))

    def test_updater_never_uses_force_push(self):
        script = (
            Path(update_formula.__file__).read_text(encoding="utf-8")
        )
        self.assertNotIn("--force", script)
        self.assertNotIn("-f force", script)
        self.assertIn('"push", "origin", "main"', script)


if __name__ == "__main__":
    unittest.main()
