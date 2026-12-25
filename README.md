# homebrew-tools

`homebrew-tools` is a public [Homebrew](https://brew.sh/) tap (`jakewimmer/tools`) that distributes a binary formula for [`dattobcdr-mcp`](https://github.com/jakewimmer/dattobcdr-mcp).

## Installation

Prebuilt binaries are available from `v0.1.0` onward for macOS (`arm64` and `x86_64`) and Linux (`arm64` and `x86_64`):

```bash
brew install jakewimmer/tools/dattobcdr-mcp
```

`Formula/dattobcdr-mcp.rb` installs only these four Unix platforms. There is deliberately no Homebrew entry for Windows; Windows users download `dattobcdr-mcp-x86_64-pc-windows-msvc.zip` directly from [GitHub Releases](https://github.com/jakewimmer/dattobcdr-mcp/releases) on `jakewimmer/dattobcdr-mcp` (`v0.1.1` and later).

## How formula updates work

Updates run through `.github/workflows/update-cask.yml` and `scripts/update_formula.py`:

1. **Release notification.** After `jakewimmer/dattobcdr-mcp` publishes and verifies a release, it sends a `repository_dispatch` event (`homebrew-tools-release`) containing only `repository` and `tag`.
2. **Authoritative re-verification.** The updater treats the dispatch payload as a hint and fetches the release directly from `jakewimmer/dattobcdr-mcp`. It confirms the release is published and stable (not a draft or prerelease), contains the exact expected asset set for that version (`v0.1.0`: the four Unix `.tar.gz` archives and `SHA256SUMS`; `v0.1.1` and later: those five assets plus `dattobcdr-mcp-x86_64-pc-windows-msvc.zip`), matches every SHA-256 digest in `SHA256SUMS` against the downloaded bytes, and inspects every archive in memory without extracting it—verifying that each Unix `.tar.gz` holds one regular executable root file named `dattobcdr-mcp` and, for `v0.1.1` and later, that the Windows `.zip` holds one regular root file named `dattobcdr-mcp.exe`.
3. **Monotonic atomic commit.** Even though the updater verifies the entire release including the Windows ZIP, it renders `Formula/dattobcdr-mcp.rb` with only the four Unix URL/SHA-256 pairs. For a strictly newer `X.Y.Z` version (or initial creation), the updater writes the formula via a temporary file and atomic rename, commits only `Formula/dattobcdr-mcp.rb`, and pushes to `main` without `--force`. Replaying an already-committed release with identical rendered bytes is an idempotent no-op; downgrades, same-version divergence, or a malformed formula are rejected with the existing file left untouched.
4. **Installation verification matrix.** After the `update` job finishes on `ubuntu-24.04`, the `verify` job checks out the produced commit on four full-VM runner architectures (`ubuntu-24.04`, `ubuntu-24.04-arm`, `macos-15`, and `macos-15-intel`) and runs `scripts/verify_install.sh`. With `HOMEBREW_NO_AUTO_UPDATE=1`, it runs `brew install jakewimmer/tools/dattobcdr-mcp`, verifies that Homebrew's tap checkout `HEAD` and formula bytes match the produced commit, and runs `dattobcdr-mcp --version` and `dattobcdr-mcp --help` without Datto credentials.

## Replay and reconciliation

Besides `repository_dispatch`, `.github/workflows/update-cask.yml` supports two recovery paths:

- **Manual replay (`workflow_dispatch`):** Trigger the workflow with a `tag` input (`vX.Y.Z`) to replay that release, or leave `tag` empty to reconcile to the latest stable published release.
- **Daily reconciliation (`schedule`):** Runs daily at `07:23 UTC` (`23 7 * * *`) to pick up any missed or coalesced dispatch events.

All three entry points share one concurrency group (`update-formula`, `cancel-in-progress: false`), which prevents overlap and never cancels in-flight runs. Pending runs can still be dropped by GitHub Actions, so the daily reconciliation is the recovery path for missed or coalesced events; every run checks out fresh `main` before acting. Pushes are never forced; if a push is rejected as non-fast-forward, the run fails and must be rerun against current `main`.

## Credential boundary

- **Producer notification:** `jakewimmer/dattobcdr-mcp` mints a short-lived token from a GitHub App scoped to `jakewimmer/homebrew-tools` (`contents: write`) solely to send the `repository_dispatch` hint.
- **Formula commits:** This tap writes and pushes `Formula/dattobcdr-mcp.rb` using only its own workflow `GITHUB_TOKEN`.
- **Untrusted hint:** The dispatch payload is validated against the single enrolled producer (`jakewimmer/dattobcdr-mcp`) and canonical `vX.Y.Z` tag format, and is never trusted for download URLs, checksums, or release metadata.

## Dependency updates

Dependabot checks GitHub Actions weekly (Monday `06:00 UTC`, open-PR limit of 5) with a 7-day cooldown on version updates; security updates are never delayed by the cooldown. Minor and patch updates are grouped separately from major updates. `.github/workflows/dependabot-approve.yml` auto-approves verified Dependabot minor and patch pull requests originating in this repository without checking out PR source or merging; major or unknown updates require manual review.

See [CONTRIBUTING.md](CONTRIBUTING.md) for local test commands and repository invariants.

<!--
Created with: [polytoken:copilot/gemini-4-neon-long(medium)@0kb1vz-widow]
Last updated with: [polytoken:copilot/gemini-4-neon-long(medium)@0kb1vz-widow]
-->
