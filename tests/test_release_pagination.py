"""Pagination and reconciliation behavior for release discovery."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import _support  # noqa: F401
import fakes  # noqa: E402
import tap_core  # noqa: E402
import update_formula  # noqa: E402

RELEASES_PAGE_1 = "/repos/jakewimmer/dattobcdr-mcp/releases?per_page=100&page=1"
RELEASES_PAGE_2 = "/repos/jakewimmer/dattobcdr-mcp/releases?per_page=100&page=2"


def full_page_without_stable_releases() -> list[dict]:
    """Return a full API page containing only ineligible releases."""
    return [
        {"tag_name": f"v0.0.{index}", "draft": True, "prerelease": False}
        for index in range(100)
    ]


class ReleasePaginationTests(unittest.TestCase):
    def test_selects_stable_release_from_page_two(self):
        transport = fakes.FakeTransport()
        transport.on_json("GET", RELEASES_PAGE_1, (200, full_page_without_stable_releases()))
        transport.on_json(
            "GET",
            RELEASES_PAGE_2,
            (200, [{"tag_name": "v2.4.0", "draft": False, "prerelease": False}]),
        )

        tag = update_formula.pick_latest_stable_tag(transport, tap_core.DATTO_CONTRACT)

        self.assertEqual(tag, "v2.4.0")
        self.assertEqual(
            [call[2] for call in transport.calls], [RELEASES_PAGE_1, RELEASES_PAGE_2]
        )

    def test_page_two_http_failure_exits_updater_with_error(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            repo = fakes.init_tap_repo(Path(temporary_directory) / "tap", None)
            transport = fakes.FakeTransport()
            transport.on_json("GET", RELEASES_PAGE_1, (200, full_page_without_stable_releases()))
            transport.on_json("GET", RELEASES_PAGE_2, (500, None))

            exit_code = fakes.run_updater(
                ["--trigger", "schedule",
            "--product", "dattobcdr-mcp", "--repo-root", str(repo)], transport
            )

        self.assertEqual(exit_code, 1)

    def test_later_older_stable_release_does_not_downgrade_formula(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            payloads = fakes.release_payloads()
            formula = fakes.formula_for(payloads, "v0.1.0")
            repo = fakes.init_tap_repo(Path(temporary_directory) / "tap", formula)
            transport = fakes.FakeTransport()
            transport.on_json("GET", RELEASES_PAGE_1, (200, full_page_without_stable_releases()))
            transport.on_json(
                "GET",
                RELEASES_PAGE_2,
                (200, [{"tag_name": "v0.0.9", "draft": False, "prerelease": False}]),
            )
            fakes.serve_release(transport, payloads, "v0.0.9")

            exit_code = fakes.run_updater(
                ["--trigger", "schedule",
            "--product", "dattobcdr-mcp", "--repo-root", str(repo)], transport
            )

            actual_formula = (repo / "Formula" / "dattobcdr-mcp.rb").read_text(
                encoding="utf-8"
            )

        self.assertEqual(exit_code, 1)
        self.assertEqual(actual_formula, formula)


if __name__ == "__main__":
    unittest.main()
