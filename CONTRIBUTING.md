# Contributing to homebrew-tools

This repository maintains the updater scripts, tests, and workflows for the `jakewimmer/tools` Homebrew tap.

## Running checks locally

CI (`.github/workflows/ci.yml`) runs on pull requests and pushes to `main` using Python `3.12` and `actionlint` `1.7.12` with read-only permissions. Run the same checks from the repository root before opening a pull request:

```bash
python3 -m unittest discover -s tests
actionlint .github/workflows/ci.yml .github/workflows/update-cask.yml .github/workflows/dependabot-approve.yml
```

Pass `-v` to `unittest` for per-test output (CI runs `python3 -m unittest discover -s tests -v`). The unit tests cover release validation, version monotonicity, formula rendering, and failure handling without external network access. The transport tests bind real loopback HTTP servers on `127.0.0.1` and the stale-push test uses a local bare Git repository, so loopback networking and a local `git` binary are required.

## Repository invariants

Keep these rules intact when changing updater code or workflows:

- **Never force push.** Pushes to `main` must be plain fast-forward pushes. A rejected push means the checkout is stale; fail the run and rerun against fresh `main` instead of overwriting history.
- **Never edit the generated formula by hand.** `Formula/dattobcdr-mcp.rb` is generated deterministically by `scripts/update_formula.py` from verified upstream releases. Manual edits break exact-match replay detection and will be overwritten by the next release.
- **Never trust dispatch payloads.** `repository_dispatch` payloads are hints limited to `repository` and `tag`. Every update must re-fetch the authoritative release from `jakewimmer/dattobcdr-mcp` and re-verify release state, asset set, checksums, and archive structure before writing anything.
- **Rejected updates leave the formula byte-identical.** Downgrades, same-version divergence, corrupt or unexpected archives, and write errors must fail without altering `Formula/dattobcdr-mcp.rb`. Formula writes use a temporary file and atomic rename so partial writes never replace the existing file.
- **Commit only the allowlisted formula.** `scripts/update_formula.py` refuses to commit if unrelated working-tree changes are present and stages only `Formula/dattobcdr-mcp.rb`.
- **Keep secrets out of the repository.** Never commit tokens, credentials, or secret-manager references in code, tests, workflows, or documentation.

<!--
Created with: [polytoken:copilot/gemini-4-neon-long(medium)@0kb1vz-widow]
-->
