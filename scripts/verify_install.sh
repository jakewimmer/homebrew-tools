#!/usr/bin/env bash
# Verify the tap's produced commit is exactly what Homebrew installs, then
# run the installed binary's version/help contract without Datto credentials.
#
# Bootstrap: while the tap has no formula, this reports that live
# installation is not yet available and exits successfully. Once a formula
# exists, every check below is mandatory.
set -euo pipefail

EXPECTED_COMMIT="${EXPECTED_COMMIT:?EXPECTED_COMMIT is required}"

if [[ ! -f "Formula/dattobcdr-mcp.rb" ]]; then
  echo "Bootstrap: no formula exists yet; live installation is not available."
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

brew install "jakewimmer/tools/dattobcdr-mcp"

# Bind Homebrew's actual tap checkout to the produced commit before
# trusting anything the installation reports.
tap_dir="$(brew --repository jakewimmer/tools)"
installed_head="$(git -C "$tap_dir" rev-parse HEAD)"
if [[ "$installed_head" != "$EXPECTED_COMMIT" ]]; then
  echo "Tap checkout mismatch: installed from $installed_head, expected $EXPECTED_COMMIT" >&2
  exit 1
fi

if ! cmp -s "$tap_dir/Formula/dattobcdr-mcp.rb" "Formula/dattobcdr-mcp.rb"; then
  echo "Installed formula bytes differ from the produced commit's formula" >&2
  exit 1
fi

binary_path="$(brew --prefix)/bin/dattobcdr-mcp"
formula_version="$(sed -n 's/^  version "\(.*\)"$/\1/p' "Formula/dattobcdr-mcp.rb")"
installed_version="$(env -u DATTO_BCDR_API_USERNAME -u DATTO_BCDR_API_PASSWORD "$binary_path" --version | awk '{print $2}')"

if [[ "$installed_version" != "$formula_version" ]]; then
  echo "Installed binary version $installed_version does not match formula version $formula_version" >&2
  exit 1
fi

env -u DATTO_BCDR_API_USERNAME -u DATTO_BCDR_API_PASSWORD "$binary_path" --help > /dev/null

echo "Verified installed dattobcdr-mcp $installed_version from tap commit $installed_head on $(uname -m)"
