"""Formula rendering and version-sequence decision unit tests."""

from __future__ import annotations

import unittest

import _support  # noqa: F401
import fakes  # noqa: E402

from tap_core import (  # noqa: E402
    ReleaseBundle,
    TapContractError,
    formula_source,
    parse_formula_version,
    update_decision,
)

V010 = {
    "aarch64-apple-darwin": "a" * 64,
    "x86_64-apple-darwin": "b" * 64,
    "aarch64-unknown-linux-gnu": "c" * 64,
    "x86_64-unknown-linux-gnu": "d" * 64,
}


def bundle(digests: dict[str, str], tag: str = "v0.1.0") -> ReleaseBundle:
    return ReleaseBundle(tag=tag, version=tag[1:], target_digests=digests)


class FormulaRenderingTests(unittest.TestCase):
    def test_renders_all_four_platform_mappings(self):
        text = formula_source(bundle(V010))
        for target in V010:
            self.assertIn(f"dattobcdr-mcp-{target}.tar.gz", text)
            self.assertIn(f'sha256 "{V010[target]}"', text)
        self.assertIn("on_macos do", text)
        self.assertIn("on_linux do", text)
        self.assertIn("on_arm do", text)
        self.assertIn("on_intel do", text)

    def test_renders_metadata_and_contract(self):
        text = formula_source(bundle(V010))
        self.assertIn("class DattobcdrMcp < Formula", text)
        self.assertIn('version "0.1.0"', text)
        self.assertIn('license any_of: ["MIT", "Apache-2.0"]', text)
        self.assertIn('desc "Read-only MCP server for inspecting Datto BCDR appliances"', text)
        self.assertIn('homepage "https://github.com/jakewimmer/dattobcdr-mcp"', text)
        self.assertIn('bin.install "dattobcdr-mcp"', text)
        self.assertIn('shell_output("#{binary} --version")', text)
        self.assertIn('system binary, "--help"', text)

    def test_urls_are_immutable_release_downloads(self):
        text = formula_source(bundle(V010))
        self.assertIn(
            'url "https://github.com/jakewimmer/dattobcdr-mcp/releases/download/'
            'v0.1.0/dattobcdr-mcp-aarch64-apple-darwin.tar.gz"',
            text,
        )

    def test_rendering_is_deterministic(self):
        self.assertEqual(formula_source(bundle(V010)), formula_source(bundle(V010)))

    def test_rendering_is_homebrew_style_clean(self):
        text = formula_source(bundle(V010))
        # Homebrew style: no extra empty line between a nested block's end and
        # the enclosing block's end (brew style EmptyLinesAroundBlockBody).
        self.assertNotIn("    end\n\n  end", text)
        self.assertNotIn("      end\n\n", text)

    def test_changed_digest_changes_rendering(self):
        altered = dict(V010)
        altered["x86_64-apple-darwin"] = "e" * 64
        self.assertNotEqual(formula_source(bundle(V010)), formula_source(bundle(altered)))


class ParseFormulaVersionTests(unittest.TestCase):
    def test_reads_rendered_version(self):
        text = formula_source(bundle(V010))
        self.assertEqual(parse_formula_version(text), "0.1.0")

    def test_missing_version_returns_none(self):
        self.assertIsNone(parse_formula_version("class Foo < Formula\nend\n"))


class UpdateDecisionTests(unittest.TestCase):
    def test_absent_formula_creates(self):
        self.assertEqual(update_decision(None, bundle(V010)), "create")

    def test_newer_version_updates(self):
        current = formula_source(bundle(V010))
        newer = bundle(V010, tag="v0.2.0")
        self.assertEqual(update_decision(current, newer), "update")

    def test_numeric_version_ordering(self):
        current = formula_source(bundle(V010, tag="v0.1.10"))
        newer = bundle(V010, tag="v0.2.0")
        self.assertEqual(update_decision(current, newer), "update")

    def test_older_version_is_rejected(self):
        current = formula_source(bundle(V010, tag="v0.2.0"))
        older = bundle(V010, tag="v0.1.9")
        self.assertEqual(update_decision(current, older), "reject")

    def test_same_version_identical_is_noop(self):
        current = formula_source(bundle(V010))
        self.assertEqual(update_decision(current, bundle(V010)), "noop")

    def test_same_version_altered_digest_is_rejected(self):
        current = formula_source(bundle(V010))
        altered = dict(V010)
        altered["aarch64-unknown-linux-gnu"] = "f" * 64
        self.assertEqual(update_decision(current, bundle(altered)), "reject")

    def test_malformed_formula_is_rejected(self):
        self.assertEqual(update_decision("not a formula", bundle(V010)), "reject")


class VersionKeyTests(unittest.TestCase):
    def test_numeric_comparison(self):
        from tap_core import version_key

        self.assertLess(version_key("0.1.9"), version_key("0.1.10"))
        self.assertLess(version_key("0.9.0"), version_key("0.10.0"))
        self.assertEqual(version_key("1.2.3"), (1, 2, 3))

    def test_invalid_version_raises(self):
        from tap_core import version_key

        self.assertEqual(version_key("01.2.3"), (1, 2, 3))
        with self.assertRaises(TapContractError):
            version_key("1.2")


if __name__ == "__main__":
    unittest.main()
