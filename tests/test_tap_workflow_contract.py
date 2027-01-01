"""Tap workflow contracts: serialization, permissions, fixed destinations."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

import _support  # noqa: F401

TAP_ROOT = Path(_support.TAP_ROOT)
UPDATE_CASK = TAP_ROOT / ".github" / "workflows" / "update-cask.yml"
CI_YML = TAP_ROOT / ".github" / "workflows" / "ci.yml"
APPROVE_YML = TAP_ROOT / ".github" / "workflows" / "dependabot-approve.yml"
DEPENDABOT_YML = TAP_ROOT / ".github" / "dependabot.yml"
UPDATER = TAP_ROOT / "scripts" / "update_formula.py"
VERIFY_SH = TAP_ROOT / "scripts" / "verify_install.sh"


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def run_blocks(text: str) -> list[str]:
    """Extract every run: block from a workflow file."""
    blocks: list[str] = []
    lines = text.splitlines()
    index = 0
    while index < len(lines):
        stripped = lines[index].strip()
        if stripped.startswith("run:"):
            content = stripped[len("run:"):].strip()
            if content in {"|", "|-", ">", ">-", "|+", ">+"}:
                indent = len(lines[index]) - len(lines[index].lstrip())
                collected: list[str] = []
                index += 1
                while index < len(lines):
                    line = lines[index]
                    if line.strip() and (len(line) - len(line.lstrip())) <= indent:
                        break
                    collected.append(line)
                    index += 1
                blocks.append("\n".join(collected))
                continue
            blocks.append(content)
        index += 1
    return blocks


class UpdateCaskContractTests(unittest.TestCase):
    def setUp(self):
        self.text = read(UPDATE_CASK)

    def test_single_shared_concurrency_group_never_cancels(self):
        self.assertEqual(self.text.count("group: update-formula"), 1)
        self.assertIn("cancel-in-progress: false", self.text)

    def test_dispatch_event_is_only_the_enrolled_one(self):
        self.assertIn("repository_dispatch:", self.text)
        self.assertIn("- homebrew-tools-release", self.text)

    def test_replay_and_reconciliation_entry_points(self):
        self.assertIn("workflow_dispatch:", self.text)
        self.assertIn("tag:", self.text)
        self.assertIn("cron:", self.text)

    def test_update_job_checks_out_fresh_main(self):
        update = self.text[self.text.index("  update:") : self.text.index("  verify-datto:")]
        self.assertIn("ref: main", update)
        self.assertNotIn("force", update.lower())

    def test_permissions_are_least_privilege(self):
        self.assertRegex(self.text, r"permissions:\s*\n\s*contents:\s*read")
        self.assertEqual(len(re.findall(r"(?m)^\s*contents: write$", self.text)), 1)
        update_section = self.text[
            self.text.index("  update:") : self.text.index("  verify-datto:")
        ]
        self.assertIn("contents: write", update_section)

    def test_verify_job_checks_out_the_produced_commit(self):
        verify = self.text[self.text.index("  verify-datto:") :]
        self.assertIn("ref: ${{ needs.update.outputs.commit }}", verify)
        # Datto verifies on all four rendered targets; winhost adds exactly
        # one Linux x86_64 verification.
        for runner in ("ubuntu-24.04-arm", "ubuntu-24.04", "macos-15", "macos-15-intel"):
            self.assertIn(f"runs-on: {runner}", verify)
        self.assertIn("verify_install.sh dattobcdr-mcp", self.text)
        self.assertIn("verify_install.sh winhost-mcp", self.text)

    def test_reconciliation_covers_both_products(self):
        run = self.text[self.text.index("Verify release and update formula") :]
        self.assertIn("for product in dattobcdr-mcp winhost-mcp", run)
        # The dispatch path lets the payload choose the product instead.
        self.assertIn('--trigger "$TRIGGER_EVENT"', run)

    def test_homebrew_setup_is_pinned(self):
        self.assertIn(
            "Homebrew/actions/setup-homebrew@adc387859055a3361ce97cd8b835d79563269a3f",
            self.text,
        )

    def test_run_blocks_have_no_expression_interpolation(self):
        for block in run_blocks(self.text):
            self.assertNotIn("${{", block)

    def test_actions_are_sha_pinned(self):
        for line in self.text.splitlines():
            if "uses:" in line:
                self.assertRegex(line, r"uses:\s+[\w./-]+@[0-9a-f]{40}\s+#")


class VerifyScriptContractTests(unittest.TestCase):
    def setUp(self):
        self.text = read(VERIFY_SH)

    def test_auto_updates_are_disabled(self):
        self.assertIn("HOMEBREW_NO_AUTO_UPDATE=1", self.text)

    def test_installs_from_the_enrolled_tap(self):
        # The install target is the product parameter; unsupported products
        # are refused before any install.
        self.assertIn('brew install "jakewimmer/tools/${FORMULA_NAME}"', self.text)
        self.assertIn('dattobcdr-mcp|winhost-mcp|freshservice-mcp) ;;', self.text)

    def test_repins_tap_to_expected_commit_before_install(self):
        fetch = 'git -C "$tap_dir" fetch --force origin "$EXPECTED_COMMIT"'
        checkout = 'git -C "$tap_dir" checkout --force "$EXPECTED_COMMIT"'
        install = 'brew install "jakewimmer/tools/${FORMULA_NAME}"'
        self.assertIn(fetch, self.text)
        self.assertIn(checkout, self.text)
        self.assertLess(self.text.index(fetch), self.text.index(install))
        self.assertLess(self.text.index(checkout), self.text.index(install))
        self.assertIn('if [[ "$installed_head" != "$EXPECTED_COMMIT" ]]; then', self.text)

    def test_binds_real_tap_checkout_to_expected_commit(self):
        self.assertIn('brew --repository jakewimmer/tools', self.text)
        self.assertIn('rev-parse HEAD', self.text)
        self.assertIn("EXPECTED_COMMIT", self.text)

    def test_installed_formula_bytes_must_match(self):
        # The installed formula is compared byte-for-byte against the
        # produced commit's formula read from the pinned tap's Git object,
        # not from the runner workspace (setup-homebrew replaces the
        # workspace with its own clone, which may lag the produced commit).
        git_show = (
            'produced_formula="$(git -C "$tap_dir" show '
            '"${EXPECTED_COMMIT}:Formula/${FORMULA_NAME}.rb")"'
        )
        self.assertIn(git_show, self.text)
        self.assertIn(
            'if [[ "$produced_formula" != "$installed_formula" ]]; then', self.text
        )
        self.assertIn("Installed formula bytes differ", self.text)
        # The comparison binds the install to the produced commit, so it
        # must happen after both the pin and the install.
        checkout = 'git -C "$tap_dir" checkout --force "$EXPECTED_COMMIT"'
        install = 'brew install "jakewimmer/tools/${FORMULA_NAME}"'
        self.assertGreater(self.text.index(git_show), self.text.index(install))
        self.assertGreater(self.text.index(git_show), self.text.index(checkout))

    def test_version_and_help_run_without_credentials(self):
        self.assertEqual(
            self.text.count("env -u DATTO_BCDR_API_USERNAME -u DATTO_BCDR_API_PASSWORD"), 2
        )

    def test_bootstrap_reports_absent_formula(self):
        self.assertIn("no formula exists yet", self.text)
        self.assertIn("exit 0", self.text)

    def test_unsupported_product_is_refused_before_install(self):
        self.assertIn("unsupported product", self.text)
        # The refusal fires before the install command (match the full
        # command, not the header comment's "Homebrew installs" substring).
        self.assertLess(
            self.text.index("unsupported product"),
            self.text.index('brew install "jakewimmer/tools/'),
        )


class UpdaterScriptContractTests(unittest.TestCase):
    def setUp(self):
        self.text = read(UPDATER)

    def test_push_is_plain_and_never_forced(self):
        self.assertIn('"push", "origin", "main"', self.text)
        self.assertNotIn("--force", self.text)

    def test_commit_is_allowlisted_to_the_formula(self):
        # The allowlist is the producing contract's single formula path.
        self.assertIn("changed - {contract.formula_path}", self.text)
        self.assertIn('"add", "--", contract.formula_path', self.text)

    def test_atomic_replace_is_used(self):
        self.assertIn("os.replace(tmp, path)", self.text)


class SupportingWorkflowContractTests(unittest.TestCase):
    def test_approval_workflow_targets_this_repository_without_checkout(self):
        text = read(APPROVE_YML)
        self.assertIn("github.repository == 'jakewimmer/homebrew-tools'", text)
        self.assertNotIn("actions/checkout", text)

    def test_approval_and_probe_run_on_slim(self):
        text = read(APPROVE_YML)
        self.assertIn("runs-on: ubuntu-slim", text)
        self.assertNotIn("runs-on: ubuntu-latest", text)
        self.assertIn("if: github.event_name == 'workflow_dispatch'", text)
        self.assertIn("gh api \"repos/$GITHUB_REPOSITORY\" --jq .full_name", text)

    def test_dependabot_tracks_actions_only(self):
        text = read(DEPENDABOT_YML)
        self.assertIn('package-ecosystem: "github-actions"', text)
        self.assertNotIn("cargo", text)

    def test_ci_runs_unit_tests_and_actionlint(self):
        text = read(CI_YML)
        self.assertIn("python3 -m unittest discover -s tests", text)
        self.assertIn("actionlint", text)
        self.assertIn('ACTIONLINT_VERSION: "1.7.12"', text)
        self.assertIn("sha256sum -c -", text)

    def test_ci_runs_on_slim_within_the_time_bound(self):
        text = read(CI_YML)
        self.assertIn("runs-on: ubuntu-slim", text)
        self.assertNotIn("runs-on: ubuntu-24.04\n", text)
        self.assertRegex(text, r"timeout-minutes:\s*(\d+)")

    def test_update_workflow_keeps_full_vms(self):
        text = read(UPDATE_CASK)
        self.assertIn("runs-on: ubuntu-24.04", text)
        self.assertNotIn("runs-on: ubuntu-slim", text)


if __name__ == "__main__":
    unittest.main()
