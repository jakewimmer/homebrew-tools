"""Shared test doubles and fixtures for the tap updater suites."""

from __future__ import annotations

import gzip
import io
import subprocess
import tarfile
import zipfile
from pathlib import Path

import _support  # noqa: F401

from tap_core import (  # noqa: E402
    ARCHIVE_NAMES,
    MANIFEST_NAME,
    TARGETS,
    WINDOWS_ARCHIVE_NAME,
    WINDOWS_BINARY_NAME,
    bundle_from_payloads,
    expected_asset_names,
    formula_source,
    sha256_hex,
)

FAKE_BINARY = b"\x7fELF-fake-dattobcdr-mcp-binary"
FAKE_WINDOWS_BINARY = b"MZ-fake-dattobcdr-mcp-windows-binary"


class FakeTransport:
    """Scriptable stand-in for github_transport.GitHubTransport.

    Unhandled calls raise AssertionError so tests fail loudly on any
    unexpected network activity.
    """

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.json_handlers: dict[tuple[str, str], object] = {}
        self.downloads: dict[str, bytes] = {}

    def on_json(self, method: str, path: str, responder: object) -> None:
        self.json_handlers[(method, path)] = responder

    def on_download(self, url: str, payload: bytes) -> None:
        self.downloads[url] = payload

    def request_json(
        self, method: str, path: str, *, json_body: object | None = None
    ) -> tuple[int, object | None]:
        self.calls.append(("json", method, path, json_body))
        responder = self.json_handlers.get((method, path))
        if responder is None:
            raise AssertionError(f"unexpected request: {method} {path}")
        if callable(responder):
            return responder(json_body)
        return responder

    def download(self, url: str, max_bytes: int | None = None) -> bytes:
        self.calls.append(("download", url))
        if url not in self.downloads:
            raise AssertionError(f"unexpected download: {url}")
        return self.downloads[url]


def build_archive_bytes(payload: bytes) -> bytes:
    """Encode a fixture archive the same way the producer packages binaries."""
    member = tarfile.TarInfo(name="dattobcdr-mcp")
    member.size = len(payload)
    member.mode = 0o755
    member.mtime = 0
    member.uid = 0
    member.gid = 0
    member.uname = ""
    member.gname = ""
    buffer = io.BytesIO()
    with gzip.GzipFile(fileobj=buffer, mode="wb", mtime=0, compresslevel=9) as compressed:
        with tarfile.open(fileobj=compressed, mode="w", format=tarfile.USTAR_FORMAT) as archive:
            archive.addfile(member, io.BytesIO(payload))
    return buffer.getvalue()


def build_zip_archive_bytes(payload: bytes) -> bytes:
    """Encode a fixture Windows ZIP the same way the producer packages exes."""
    info = zipfile.ZipInfo(filename=WINDOWS_BINARY_NAME, date_time=(1980, 1, 1, 0, 0, 0))
    info.compress_type = zipfile.ZIP_DEFLATED
    info.create_system = 0
    info.external_attr = (0o100000 | 0o755) << 16 | 0x20
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(info, payload)
    return buffer.getvalue()


def manifest_bytes(payloads: dict[str, bytes]) -> bytes:
    lines = [
        f"{sha256_hex(payloads[name])}  {name}"
        for name in sorted(name for name in payloads if name != MANIFEST_NAME)
    ]
    return ("\n".join(lines) + "\n").encode("ascii")


def release_payloads(
    binary_payload: bytes = FAKE_BINARY,
    tag: str = "v0.1.0",
) -> dict[str, bytes]:
    """Build the verified asset set for a tag's contract.

    v0.1.0 builds the four Unix archives plus a matching manifest; v0.1.1
    and later also build the Windows ZIP.
    """
    payloads = {name: build_archive_bytes(binary_payload) for name in ARCHIVE_NAMES}
    if WINDOWS_ARCHIVE_NAME in expected_asset_names(tag):
        payloads[WINDOWS_ARCHIVE_NAME] = build_zip_archive_bytes(FAKE_WINDOWS_BINARY)
    payloads[MANIFEST_NAME] = manifest_bytes(payloads)
    return payloads


def release_json(
    payloads: dict[str, bytes],
    tag: str = "v0.1.0",
    *,
    draft: bool = False,
    prerelease: bool = False,
) -> dict:
    """Build a release API object serving the given payloads."""
    return {
        "tag_name": tag,
        "draft": draft,
        "prerelease": prerelease,
        "assets": [
            {"name": name, "url": f"https://api.example/assets/{name}"}
            for name in payloads
        ],
    }


def serve_release(transport: FakeTransport, payloads: dict[str, bytes], tag: str = "v0.1.0", **flags: bool) -> None:
    """Wire a fake transport to serve one complete release."""
    transport.on_json(
        "GET", f"/repos/jakewimmer/dattobcdr-mcp/releases/tags/{tag}",
        (200, release_json(payloads, tag, **flags)),
    )
    for name, payload in payloads.items():
        transport.on_download(f"https://api.example/assets/{name}", payload)


def bundle_for(payloads: dict[str, bytes], tag: str = "v0.1.0"):
    """Build a ReleaseBundle from fixture payloads."""
    return bundle_from_payloads(tag, payloads)


def formula_for(payloads: dict[str, bytes], tag: str = "v0.1.0") -> str:
    """Render the formula text for fixture payloads."""
    return formula_source(bundle_for(payloads, tag))


def git(*args: str, cwd: Path) -> str:
    completed = subprocess.run(
        ["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True
    )
    return completed.stdout


def init_bare_remote(path: Path) -> None:
    """Create a bare remote whose HEAD points at main (clones check out main)."""
    git("init", "-q", "--bare", str(path), cwd=path.parent)
    git("symbolic-ref", "HEAD", "refs/heads/main", cwd=path)


def init_tap_repo(path: Path, formula_text: str | None = None, with_origin: bool = True) -> Path:
    """Create a throwaway tap repository, optionally seeded with a formula.

    With with_origin=True a sibling bare remote is created and seeded so
    the updater's push step has a real destination.
    """
    path.mkdir(parents=True, exist_ok=True)
    git("init", "-q", "-b", "main", cwd=path)
    git("config", "user.email", "test@example.com", cwd=path)
    git("config", "user.name", "tap-test", cwd=path)
    (path / "README.md").write_text("# fixture tap\n", encoding="utf-8")
    git("add", "README.md", cwd=path)
    git("commit", "-q", "-m", "init", cwd=path)
    if formula_text is not None:
        (path / "Formula").mkdir(exist_ok=True)
        (path / "Formula" / "dattobcdr-mcp.rb").write_text(formula_text, encoding="utf-8")
        git("add", "Formula/dattobcdr-mcp.rb", cwd=path)
        git("commit", "-q", "-m", "formula", cwd=path)
    if with_origin:
        remote = path.parent / f"{path.name}-origin.git"
        init_bare_remote(remote)
        git("remote", "add", "origin", str(remote), cwd=path)
        git("push", "-q", "origin", "main", cwd=path)
    return path


def target_digests(payloads: dict[str, bytes]) -> dict[str, str]:
    """Map target triples to their archive digests from fixture payloads."""
    return {
        target: sha256_hex(payloads[archive_name])
        for target, archive_name in zip(TARGETS, ARCHIVE_NAMES, strict=True)
    }


def run_updater(argv: list[str], transport: FakeTransport, env: dict[str, str] | None = None) -> int:
    """Run scripts/update_formula.py main() with a faked transport.

    GITHUB_OUTPUT is cleared unless the caller supplies it, so output
    handling stays deterministic in tests.
    """
    import os
    import sys
    from unittest import mock

    import update_formula

    extra_env = dict(env or {})
    sentinel = object()
    saved_output = os.environ.get("GITHUB_OUTPUT", sentinel)
    if "GITHUB_OUTPUT" not in extra_env:
        os.environ.pop("GITHUB_OUTPUT", None)
    try:
        with (
            mock.patch.dict(os.environ, extra_env),
            mock.patch.object(sys, "argv", ["update_formula.py", *argv]),
            mock.patch.object(update_formula, "GitHubTransport") as transport_cls,
        ):
            transport_cls.from_environment.return_value = transport
            return update_formula.main()
    finally:
        if saved_output is sentinel:
            os.environ.pop("GITHUB_OUTPUT", None)
        else:
            os.environ["GITHUB_OUTPUT"] = saved_output
