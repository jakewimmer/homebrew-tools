# homebrew-tools

`homebrew-tools` is a public [Homebrew](https://brew.sh/) tap (`jakewimmer/tools`) that distributes a binary formula for [`dattobcdr-mcp`](https://github.com/jakewimmer/dattobcdr-mcp).

## Installation

Prebuilt binaries are available from `v0.1.0` onward for macOS (`arm64` and `x86_64`) and Linux (`arm64` and `x86_64`):

```bash
brew install jakewimmer/tools/dattobcdr-mcp
```

### Bootstrap state

Until the first verified stable release of `jakewimmer/dattobcdr-mcp` is published, `Formula/dattobcdr-mcp.rb` does not exist in this repository. During bootstrap, `scripts/verify_install.sh` reports that live installation is not yet available rather than failing. Once `v0.1.0` is published and verified, the updater creates `Formula/dattobcdr-mcp.rb` and installation works as shown above.

## How formula updates work

Updates run through `.github/workflows/update-cask.yml` and `scripts/update_formula.py`:

1. **Release notification.** After `jakewimmer/dattobcdr-mcp` publishes and verifies a release, it sends a `repository_dispatch` event (`homebrew-tools-release`) containing only `repository` and `tag`.
2. **Authoritative re-verification.** The updater treats the dispatch payload as a hint and fetches the release directly from `jakewimmer/dattobcdr-mcp`. It confirms the release is published and stable (not a draft or prerelease), contains the exact five expected assets (four target `.tar.gz` archives and `SHA256SUMS`), matches every SHA-256 digest in `SHA256SUMS` against the downloaded bytes, and inspects each archive in memory without extracting it to verify it holds one regular executable root file named `dattobcdr-mcp`.
3. **Monotonic atomic commit.** For the first release or a strictly newer `X.Y.Z` version, the updater renders `Formula/dattobcdr-mcp.rb` deterministically, swaps it in with a temporary file and atomic rename, commits only `Formula/dattobcdr-mcp.rb`, and pushes to `main` without `--force`. Exact replays are no-ops; downgrades, same-version divergence, or a malformed formula are rejected with the existing file left untouched.
4. **Installation verification matrix.** After the update job finishes, the `verify` job checks out the produced commit on four runner architectures (`ubuntu-24.04`, `ubuntu-24.04-arm`, `macos-15`, and `macos-15-intel`) and runs `scripts/verify_install.sh`. With `HOMEBREW_NO_AUTO_UPDATE=1`, it runs `brew install jakewimmer/tools/dattobcdr-mcp`, verifies that Homebrew's tap checkout `HEAD` and formula bytes match the produced commit, and runs `dattobcdr-mcp --version` and `dattobcdr-mcp --help` without Datto credentials.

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
-->
