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
  dattobcdr-mcp|winhost-mcp|freshservice-mcp) ;;
  *)
    echo "unsupported product $FORMULA_NAME; enrolled products are dattobcdr-mcp, winhost-mcp, and freshservice-mcp" >&2
    exit 1
    ;;
esac

export HOMEBREW_NO_AUTO_UPDATE=1
export HOMEBREW_NO_INSTALL_CLEANUP=1

tap_dir="$(brew --repository jakewimmer/tools)"

# Pin the tap to the produced commit BEFORE any existence checks:
# setup-homebrew replaces the runner workspace with its own clone of the tap,
# which may lag the formula commit this run just produced. After the pin, the
# tap content is authoritative for the produced commit.
installed_head="$(git -C "$tap_dir" rev-parse HEAD)"
if [[ "$installed_head" != "$EXPECTED_COMMIT" ]]; then
  # setup-homebrew pins to the dispatch event commit, which predates its produced commit.
  git -C "$tap_dir" fetch --force origin "$EXPECTED_COMMIT"
  git -C "$tap_dir" checkout --force "$EXPECTED_COMMIT"
fi

# Bootstrap: ask Homebrew whether the formula exists at the pinned commit.
if ! brew info --json=v2 "jakewimmer/tools/${FORMULA_NAME}" > /dev/null 2>&1; then
  echo "Bootstrap: no formula exists yet for ${FORMULA_NAME} at tap commit ${EXPECTED_COMMIT}; live installation is not available."
  exit 0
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

# The installed formula must match the produced commit's formula exactly
# (read from the pinned tap's Git object, independent of any workspace).
produced_formula="$(git -C "$tap_dir" show "${EXPECTED_COMMIT}:Formula/${FORMULA_NAME}.rb")"
installed_formula="$(cat "$tap_dir/Formula/${FORMULA_NAME}.rb")"
if [[ "$produced_formula" != "$installed_formula" ]]; then
  echo "Installed formula bytes differ from the produced commit's formula" >&2
  exit 1
fi

binary_path="$(brew --prefix)/bin/${FORMULA_NAME}"
formula_version="$(sed -n 's/^  version "\(.*\)"$/\1/p' "$tap_dir/Formula/${FORMULA_NAME}.rb")"

# Credential hygiene: never let product credentials flow into verification.
# (winhost-mcp needs no credentials to start; tools fail on missing tickets
# at call time, which is not part of this smoke. freshservice-mcp starts
# without credentials for --version/--help; startup validation itself is the
# formula test's job.)
case "$FORMULA_NAME" in
  freshservice-mcp)
    installed_version="$(env -u FRESHSERVICE_DOMAIN -u FRESHSERVICE_API_KEY \
      "$binary_path" --version | awk '{print $2}')"
    ;;
  *)
    installed_version="$(env -u DATTO_BCDR_API_USERNAME -u DATTO_BCDR_API_PASSWORD \
      "$binary_path" --version | awk '{print $2}')"
    ;;
esac

if [[ "$installed_version" != "$formula_version" ]]; then
  echo "Installed binary version $installed_version does not match formula version $formula_version" >&2
  exit 1
fi

env -u DATTO_BCDR_API_USERNAME -u DATTO_BCDR_API_PASSWORD \
  -u FRESHSERVICE_DOMAIN -u FRESHSERVICE_API_KEY "$binary_path" --help > /dev/null

echo "Verified installed ${FORMULA_NAME} $installed_version from tap commit $installed_head on $(uname -m)"
