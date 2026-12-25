# Contributing to homebrew-tools

This repository maintains the updater scripts, tests, and workflows for the `jakewimmer/tools` Homebrew tap.

## Running checks locally

CI (`.github/workflows/ci.yml`) runs on pull requests and pushes to `main` on `ubuntu-slim` using Python `3.12` and `actionlint` `1.7.12` with read-only permissions. Run the same checks from the repository root before opening a pull request:

```bash
python3 -m unittest discover -s tests
actionlint .github/workflows/ci.yml .github/workflows/update-cask.yml .github/workflows/dependabot-approve.yml
```

Pass `-v` to `unittest` for per-test output (CI runs `python3 -m unittest discover -s tests -v`). The unit tests cover release validation, versioned asset contracts (including Windows ZIP validation), version monotonicity, formula rendering, and failure handling without external network access. The transport tests bind real loopback HTTP servers on `127.0.0.1` and the stale-push test uses a local bare Git repository, so loopback networking and a local `git` binary are required.

Lightweight validation and approval workflows (`.github/workflows/ci.yml` and `.github/workflows/dependabot-approve.yml`) run on `ubuntu-slim` (a minimal 1-CPU runner with a 15-minute cap). Formula updates and the native Homebrew install matrix in `.github/workflows/update-cask.yml` stay on full, OS-pinned VMs (`ubuntu-24.04`, `ubuntu-24.04-arm`, `macos-15`, `macos-15-intel`).

## Release asset contract and review flow

`scripts/tap_core.py` binds the expected upstream release asset set to the release version:

- **`v0.1.0`:** Exactly 5 assets—the four Unix `.tar.gz` archives (`aarch64-apple-darwin`, `x86_64-apple-darwin`, `aarch64-unknown-linux-gnu`, `x86_64-unknown-linux-gnu`) plus `SHA256SUMS`.
- **`v0.1.1` and later:** Exactly 6 assets—those five assets plus `dattobcdr-mcp-x86_64-pc-windows-msvc.zip`.
- **Versions before `v0.1.0`:** No asset contract is defined; tags older than `v0.1.0` are rejected.

For any `v0.1.1+` release to pass verification, the upstream release on `jakewimmer/dattobcdr-mcp` must be published and stable (canonical `vX.Y.Z` tag, not a draft or prerelease) and contain:

- `SHA256SUMS` listing every expected archive with matching SHA-256 digests against the downloaded bytes (each asset bounded at 64 MiB).
- Four Unix `.tar.gz` archives, each containing a single regular executable root file named `dattobcdr-mcp`.
- `dattobcdr-mcp-x86_64-pc-windows-msvc.zip`, containing a single regular (non-symlink) root file named `dattobcdr-mcp.exe` within the 64 MiB decompressed member bound.

When reviewing updater changes or formula updates:

- Confirm that `Formula/dattobcdr-mcp.rb` renders only the four Unix URL/SHA-256 entries; never add a Windows entry to the Homebrew formula.
- Confirm that replaying an existing release with identical rendered bytes is a no-op, while downgrades or same-version divergence fail without mutating `Formula/dattobcdr-mcp.rb`.
- To replay a release manually after fixing a transient issue, run `.github/workflows/update-cask.yml` via `workflow_dispatch` with the `tag` input (`vX.Y.Z`), or leave `tag` empty to reconcile to the latest stable release.

## Repository invariants

Keep these rules intact when changing updater code or workflows:

- **Never force push.** Pushes to `main` must be plain fast-forward pushes. A rejected push means the checkout is stale; fail the run and rerun against fresh `main` instead of overwriting history.
- **Never edit the generated formula by hand.** `Formula/dattobcdr-mcp.rb` is generated deterministically by `scripts/update_formula.py` from verified upstream releases. Manual edits break exact-match replay detection and will be overwritten by the next release.
- **Never trust dispatch payloads.** `repository_dispatch` payloads are hints limited to `repository` and `tag`. Every update must re-fetch the authoritative release from `jakewimmer/dattobcdr-mcp` and re-verify release state, versioned asset set, checksums, and archive structure before writing anything.
- **Rejected updates leave the formula byte-identical.** Downgrades, same-version divergence, corrupt or unexpected archives, and write errors must fail without altering `Formula/dattobcdr-mcp.rb`. Formula writes use a temporary file and atomic rename so partial writes never replace the existing file.
- **Commit only the allowlisted formula.** `scripts/update_formula.py` refuses to commit if unrelated working-tree changes are present and stages only `Formula/dattobcdr-mcp.rb`.
- **Keep secrets out of the repository.** Never commit tokens, credentials, or secret-manager references in code, tests, workflows, or documentation.

<!--
Created with: [polytoken:copilot/gemini-4-neon-long(medium)@0kb1vz-widow]
Last updated with: [polytoken:copilot/gemini-4-neon-long(medium)@0kb1vz-widow]
-->
