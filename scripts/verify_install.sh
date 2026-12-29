#!/usr/bin/env bash
# Verify the tap's produced commit is exactly what Homebrew installs, then
# run the installed binary's version/help contract without product
# credentials or Kerberos tickets.
#
# Usage: verify_install.sh [formula-name]   (default: dattobcdr-mcp)
#
# Bootstrap: while the tap has no formula for the product, this reports that
# live installation is not yet available and exits successfully. Once a
# formula exists, every check below is mandatory.
set -euo pipefail

EXPECTED_COMMIT="${EXPECTED_COMMIT:?EXPECTED_COMMIT is required}"
FORMULA_NAME="${1:-dattobcdr-mcp}"

case "$FORMULA_NAME" in
  dattobcdr-mcp|winhost-mcp) ;;
  *)
    echo "unsupported product $FORMULA_NAME; enrolled products are dattobcdr-mcp and winhost-mcp" >&2
    exit 1
    ;;
esac
# Resolve the tap checkout robustly: setup-homebrew may alter the runner's
# workspace layout, so anchor to the Git repository root when available.
REPO_ROOT="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
FORMULA_FILE="${REPO_ROOT}/Formula/${FORMULA_NAME}.rb"

if [[ ! -f "$FORMULA_FILE" ]]; then
  echo "Bootstrap: no formula exists yet for ${FORMULA_NAME}; live installation is not available."
  exit 0
fi

export HOMEBREW_NO_AUTO_UPDATE=1
export HOMEBREW_NO_INSTALL_CLEANUP=1

tap_dir="$(brew --repository jakewimmer/tools)"
installed_head="$(git -C "$tap_dir" rev-parse HEAD)"
if [[ "$installed_head" != "$EXPECTED_COMMIT" ]]; then
  # setup-homebrew pins to the dispatch event commit, which predates its produced commit.
  git -C "$tap_dir" fetch --force origin "$EXPECTED_COMMIT"
  git -C "$tap_dir" checkout --force "$EXPECTED_COMMIT"
fi

brew install "jakewimmer/tools/${FORMULA_NAME}"

# Bind Homebrew's actual tap checkout to the produced commit before
# trusting anything the installation reports.
tap_dir="$(brew --repository jakewimmer/tools)"
installed_head="$(git -C "$tap_dir" rev-parse HEAD)"
if [[ "$installed_head" != "$EXPECTED_COMMIT" ]]; then
  echo "Tap checkout mismatch: installed from $installed_head, expected $EXPECTED_COMMIT" >&2
  exit 1
fi

if ! cmp -s "$tap_dir/Formula/${FORMULA_NAME}.rb" "$FORMULA_FILE"; then
  echo "Installed formula bytes differ from the produced commit's formula" >&2
  exit 1
fi

binary_path="$(brew --prefix)/bin/${FORMULA_NAME}"
formula_version="$(sed -n 's/^  version "\(.*\)"$/\1/p' "$FORMULA_FILE")"

# Credential hygiene: never let product credentials flow into verification.
# (winhost-mcp needs no credentials to start; tools fail on missing tickets
# at call time, which is not part of this smoke.)
installed_version="$(env -u DATTO_BCDR_API_USERNAME -u DATTO_BCDR_API_PASSWORD \
  "$binary_path" --version | awk '{print $2}')"

if [[ "$installed_version" != "$formula_version" ]]; then
  echo "Installed binary version $installed_version does not match formula version $formula_version" >&2
  exit 1
fi

env -u DATTO_BCDR_API_USERNAME -u DATTO_BCDR_API_PASSWORD "$binary_path" --help > /dev/null

echo "Verified installed ${FORMULA_NAME} $installed_version from tap commit $installed_head on $(uname -m)"
