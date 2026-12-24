#!/usr/bin/env python3
# pattern: Imperative Shell
"""Update the tap formula from a fully verified upstream release.

Trigger modes:
  repository_dispatch : read the dispatch payload (a hint) from
      GITHUB_EVENT_PATH and re-verify everything from the source of truth.
  workflow_dispatch   : replay one tag (--tag TAG) or, without --tag,
      reconcile to the latest stable release.
  schedule            : daily reconciliation to the latest stable release.

The updater never trusts the trigger: the authoritative release is always
re-fetched from the enrolled source and fully re-verified (published stable
release, exact asset set, manifest, checksums, archive structure) before
anything is written. Writes are atomic; every failure leaves the previous
formula unchanged. The push is never forced: a rejected non-fast-forward
push is a stale checkout and must be rerun against fresh main.

Usage (workflow):

    python3 scripts/update_formula.py --trigger "$TRIGGER_EVENT" [--tag "$INPUT_TAG"]
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

from github_transport import GitHubApiError, GitHubTransport
from tap_core import (
    ENROLLED_SOURCE,
    EVENT_TYPE,
    FORMULA_PATH,
    MANIFEST_NAME,
    ReleaseBundle,
    TapContractError,
    bundle_from_payloads,
    check_asset_name_set,
    expected_archive_names,
    expected_asset_names,
    formula_source,
    is_canonical_tag,
    payload_problems,
    parse_checksum_manifest,
    release_asset_names,
    release_problems,
    tag_version,
    update_decision,
    validate_release_archive,
    verify_asset_payloads,
    version_key,
)


class UpdaterError(RuntimeError):
    """Raised when the tap cannot be updated safely."""


def run_git(args: list[str], repo_root: Path) -> str:
    """Run a git command in the repository, failing fast on errors.

    Raises:
        UpdaterError: when git exits nonzero, with the last stderr line.
    """
    try:
        completed = subprocess.run(
            ["git", "-C", str(repo_root), *args],
            check=True,
            capture_output=True,
            text=True,
        )
    except subprocess.CalledProcessError as error:
        stderr_lines = (error.stderr or "").strip().splitlines()
        detail = stderr_lines[-1] if stderr_lines else "<no stderr output>"
        raise UpdaterError(
            f"git {' '.join(args)} failed with exit {error.returncode}: {detail}"
        ) from error
    return completed.stdout


def resolve_trigger_tag(args: argparse.Namespace) -> str | None:
    """Extract the tag hint for the trigger, or None to reconcile latest.

    The dispatch payload is validated against the enrolled contract and
    used only as a hint; the release itself is re-fetched and re-verified
    from the authoritative source afterwards.

    Raises:
        UpdaterError: when the payload violates the enrolled contract.
    """
    if args.trigger == "repository_dispatch":
        event_path = os.environ.get("GITHUB_EVENT_PATH")
        if not event_path:
            raise UpdaterError("GITHUB_EVENT_PATH is required for repository_dispatch")
        event = json.loads(Path(event_path).read_text(encoding="utf-8"))
        payload = event.get("client_payload")
        if not isinstance(payload, dict):
            payload = {}
        problems = payload_problems(str(event.get("action", "")), payload)
        if problems:
            raise UpdaterError("dispatch payload rejected: " + "; ".join(problems))
        return str(payload["tag"])
    if args.trigger == "workflow_dispatch":
        return args.tag
    return None


def fetch_release(transport: GitHubTransport, tag: str) -> dict | None:
    """Look up the upstream release by tag; None means none exists."""
    status, release = transport.request_json(
        "GET", f"/repos/{ENROLLED_SOURCE}/releases/tags/{tag}"
    )
    if status == 404:
        return None
    if status != 200 or not isinstance(release, dict):
        raise UpdaterError(f"release lookup for {tag!r} failed with HTTP {status}")
    return release


def download_release_assets(
    transport: GitHubTransport, release: dict, tag: str
) -> dict[str, bytes]:
    """Download every release asset through bounded API endpoints.

    The asset set must match the tag's contract exactly: four Unix archives
    plus the manifest for v0.1.0, plus the Windows ZIP for v0.1.1 and later.
    """
    names = release_asset_names(release)
    problems = check_asset_name_set(names, expected_asset_names(tag))
    if problems:
        raise UpdaterError("release assets rejected: " + "; ".join(problems))
    urls = {asset["name"]: asset["url"] for asset in release.get("assets", [])}
    return {name: transport.download(urls[name]) for name in names}


def fetch_and_verify_bundle(transport: GitHubTransport, tag: str) -> ReleaseBundle:
    """Fetch and fully verify a release; anything unusual fails unchanged.

    Every asset is downloaded and verified, including the Windows ZIP for
    versions that ship one, but only the four Unix archive digests reach
    the rendered formula.

    Raises:
        UpdaterError: when the release, manifest, checksums, or archive
            structure violates the contract.
    """
    release = fetch_release(transport, tag)
    if release is None:
        raise UpdaterError(f"no release exists for {tag!r} in {ENROLLED_SOURCE}")
    problems = release_problems(release, tag)
    if problems:
        raise UpdaterError("release rejected: " + "; ".join(problems))
    payloads = download_release_assets(transport, release, tag)
    manifest = parse_checksum_manifest(
        payloads[MANIFEST_NAME].decode("ascii"), expected_archive_names(tag)
    )
    problems = verify_asset_payloads(manifest, payloads)
    for archive_name in expected_archive_names(tag):
        problems.extend(validate_release_archive(archive_name, payloads[archive_name]))
    if problems:
        raise UpdaterError("release bytes rejected: " + "; ".join(problems))
    return bundle_from_payloads(tag, payloads)


def pick_latest_stable_tag(transport: GitHubTransport) -> str | None:
    """Return the newest stable published tag, or None when there is none."""
    candidates: list[str] = []
    for page in range(1, 11):
        status, releases = transport.request_json(
            "GET", f"/repos/{ENROLLED_SOURCE}/releases?per_page=100&page={page}"
        )
        if status != 200 or not isinstance(releases, list):
            raise UpdaterError(f"listing releases page {page} failed with HTTP {status}")
        for release in releases:
            if (
                not isinstance(release, dict)
                or release.get("draft")
                or release.get("prerelease")
            ):
                continue
            tag = release.get("tag_name")
            if isinstance(tag, str) and is_canonical_tag(tag):
                candidates.append(tag)
        if len(releases) < 100:
            break
    else:
        raise UpdaterError("listing releases exceeded the 10-page safety limit")
    if not candidates:
        return None
    return max(candidates, key=lambda tag: version_key(tag_version(tag)))


def read_formula(repo_root: Path) -> str | None:
    """Return current formula text, or None when the tap has no formula."""
    path = repo_root / FORMULA_PATH
    if not path.is_file():
        return None
    return path.read_text(encoding="utf-8")


def _write_tmp(tmp: Path, content: str) -> None:
    """Write the staging file for an atomic replace (failure-injection seam)."""
    tmp.write_text(content, encoding="utf-8")
    os.chmod(tmp, 0o644)


def atomic_replace(path: Path, content: str) -> None:
    """Replace the formula via temp file plus atomic rename.

    A failed write or replace leaves the previous file untouched. This is
    atomic-rename semantics, not a power-loss durability guarantee.

    Raises:
        OSError: when writing or replacing fails; the original survives.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    try:
        _write_tmp(tmp, content)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def current_commit(repo_root: Path) -> str:
    """Return the repository's current HEAD commit SHA."""
    return run_git(["rev-parse", "HEAD"], repo_root).strip()


def commit_and_push(repo_root: Path, tag: str) -> None:
    """Commit only the allowlisted formula and push without force.

    Raises:
        UpdaterError: on unrelated working-tree changes, commit failure,
            or a rejected (stale) non-fast-forward push.
    """
    status_lines = run_git(["status", "--porcelain", "-uall"], repo_root).splitlines()
    changed = {line[3:].strip() for line in status_lines if line.strip()}
    unexpected = changed - {FORMULA_PATH}
    if unexpected:
        raise UpdaterError(
            f"refusing to commit unrelated changes: {sorted(unexpected)}"
        )
    run_git(["add", "--", FORMULA_PATH], repo_root)
    run_git(
        [
            "-c", "user.name=github-actions[bot]",
            "-c", "user.email=41898282+github-actions[bot]@users.noreply.github.com",
            "commit", "-m", f"dattobcdr-mcp {tag}",
        ],
        repo_root,
    )
    # Plain push only; never force. A rejected non-fast-forward push means
    # this checkout went stale and the whole run must be retried fresh.
    run_git(["push", "origin", "main"], repo_root)


def write_outputs(committed: bool, commit: str, tag: str) -> None:
    """Emit committed=/commit=/tag= lines to $GITHUB_OUTPUT when set."""
    output_path = os.environ.get("GITHUB_OUTPUT")
    lines = [f"committed={'true' if committed else 'false'}", f"commit={commit}", f"tag={tag}"]
    if not output_path:
        print("\n".join(lines))
        return
    with open(output_path, "a", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")


def main() -> int:
    """Verify the release and update the tap formula, or fail unchanged."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--trigger",
        required=True,
        choices=("repository_dispatch", "workflow_dispatch", "schedule"),
        help="entry point that started this run",
    )
    parser.add_argument(
        "--tag", help="release tag for workflow_dispatch replay (optional)"
    )
    parser.add_argument("--repo-root", type=Path, default=Path("."), help="tap checkout")
    args = parser.parse_args()

    try:
        transport = GitHubTransport.from_environment()
        tag_hint = resolve_trigger_tag(args)
        tag = tag_hint if tag_hint is not None else pick_latest_stable_tag(transport)
        if tag is None:
            print(
                f"no stable published upstream release in {ENROLLED_SOURCE}; "
                "nothing to do (bootstrap)"
            )
            write_outputs(committed=False, commit=current_commit(args.repo_root), tag="")
            return 0
        bundle = fetch_and_verify_bundle(transport, tag)
        current_text = read_formula(args.repo_root)
        decision = update_decision(current_text, bundle)
        if decision == "noop":
            print(f"formula already matches {bundle.tag}; no-op replay")
            write_outputs(
                committed=False, commit=current_commit(args.repo_root), tag=bundle.tag
            )
            return 0
        if decision == "reject":
            raise UpdaterError(
                f"update rejected for {bundle.tag}: older version, same-version "
                "divergence, or malformed existing formula; formula left unchanged"
            )
        atomic_replace(args.repo_root / FORMULA_PATH, formula_source(bundle))
        commit_and_push(args.repo_root, bundle.tag)
        commit = current_commit(args.repo_root)
        verb = "created" if decision == "create" else "updated"
        print(f"formula {verb} for {bundle.tag}; pushed commit {commit}")
        write_outputs(committed=True, commit=commit, tag=bundle.tag)
        return 0
    except (UpdaterError, TapContractError, GitHubApiError, OSError) as error:
        print(f"tap update failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
