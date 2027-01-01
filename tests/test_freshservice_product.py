# noqa: E402
"""Freshservice tap contract tests through the real updater boundary.

These exercise the freshservice product contract end to end with the real
updater flow over a fake transport (the same harness the winhost tests
use); nothing here performs network writes or assumes a real publication.
A fixture pass is evidence about the contract logic only.
"""

from __future__ import annotations

import gzip
import io
import json
import os
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import _support  # noqa: F401
import fakes  # noqa: F401
import update_formula  # noqa: E402
from test_winhost_product import run_winhost_dispatch  # noqa: F401  (pattern reference)

from tap_core import (  # noqa: E402
    FRESHSERVICE_CONTRACT,
    MANIFEST_NAME,
    WINHOST_CONTRACT,
    bundle_from_payloads,
    contract_for_source,
    formula_source,
    parse_formula_version,
)

FRESHSERVICE_LINUX_ARCHIVE = "freshservice-mcp-x86_64-unknown-linux-gnu.tar.gz"
FRESHSERVICE_DARWIN_ARCHIVE = "freshservice-mcp-aarch64-apple-darwin.tar.gz"
FRESHSERVICE_WINDOWS_ARCHIVE = "freshservice-mcp-x86_64-pc-windows-msvc.zip"
FRESHSERVICE_BINARY = b"\x7fELF-fake-freshservice-mcp-binary"
FRESHSERVICE_EXE = b"MZ-fake-freshservice-mcp-windows-binary"


def freshservice_tar_bytes(
    payload: bytes = FRESHSERVICE_BINARY, name: str = "freshservice-mcp"
) -> bytes:
    member = tarfile.TarInfo(name=name)
    member.size = len(payload)
    member.mode = 0o755
    member.mtime = 0
    member.uid = 0
    member.gid = 0
    member.uname = ""
    member.gname = ""
    buffer = io.BytesIO()
    with gzip.GzipFile(fileobj=buffer, mode="wb", mtime=0, compresslevel=9) as compressed:
        with tarfile.open(
            fileobj=compressed, mode="w", format=tarfile.USTAR_FORMAT
        ) as archive:
            archive.addfile(member, io.BytesIO(payload))
    return buffer.getvalue()


def freshservice_zip_bytes(payload: bytes = FRESHSERVICE_EXE) -> bytes:
    info = zipfile.ZipInfo(
        filename=FRESHSERVICE_CONTRACT.windows_binary_name,
        date_time=(1980, 1, 1, 0, 0, 0),
    )
    info.compress_type = zipfile.ZIP_DEFLATED
    info.create_system = 0
    info.external_attr = (0o100000 | 0o755) << 16 | 0x20
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(info, payload)
    return buffer.getvalue()


def freshservice_payloads(tag: str = "v0.1.0") -> dict[str, bytes]:
    payloads = {
        FRESHSERVICE_LINUX_ARCHIVE: freshservice_tar_bytes(),
        FRESHSERVICE_DARWIN_ARCHIVE: freshservice_tar_bytes(name="freshservice-mcp"),
        FRESHSERVICE_WINDOWS_ARCHIVE: freshservice_zip_bytes(),
    }
    payloads[MANIFEST_NAME] = fakes.manifest_bytes(payloads)
    return payloads


def serve_freshservice_release(
    transport: fakes.FakeTransport, payloads: dict[str, bytes], tag: str
) -> None:
    transport.on_json(
        "GET",
        f"/repos/{FRESHSERVICE_CONTRACT.source}/releases/tags/{tag}",
        (200, fakes.release_json(payloads, tag)),
    )
    for name, payload in payloads.items():
        transport.on_download(f"https://api.example/assets/{name}", payload)


def run_freshservice_dispatch(repo: Path, tag: str = "v0.1.0") -> tuple[int, fakes.FakeTransport]:
    """Run the real updater with a freshservice repository_dispatch event."""
    if not (repo / ".git").exists():
        fakes.init_tap_repo(repo)
    transport = fakes.FakeTransport()
    serve_freshservice_release(transport, freshservice_payloads(tag), tag)
    event = {
        "action": "homebrew-tools-release",
        "client_payload": {"repository": FRESHSERVICE_CONTRACT.source, "tag": tag},
    }
    event_file = repo.parent / f"{repo.name}-event.json"
    event_file.write_text(json.dumps(event), encoding="utf-8")
    try:
        with mock.patch.dict(
            os.environ,
            {
                "GITHUB_EVENT_PATH": str(event_file),
                "TRIGGER_EVENT": "repository_dispatch",
            },
        ):
            code = fakes.run_updater(
                ["--trigger", "repository_dispatch", "--repo-root", str(repo)],
                transport,
                env={"GITHUB_EVENT_PATH": str(event_file)},
            )
    finally:
        event_file.unlink(missing_ok=True)
    return code, transport


class FreshserviceUpdaterBoundaryTests(unittest.TestCase):
    """The real updater must create exactly the contract-shaped formula."""

    def test_v010_dispatch_creates_the_formula(self):
        with tempfile.TemporaryDirectory() as workdir:
            repo = Path(workdir) / "tap"
            repo.mkdir()
            code, _ = run_freshservice_dispatch(repo, "v0.1.0")
            self.assertEqual(code, 0, "the eligible v0.1.0 release must update")
            formula = repo / "Formula" / "freshservice-mcp.rb"
            self.assertTrue(formula.exists(), "the updater creates the formula")
            text = formula.read_text(encoding="utf-8")
            self.assertIn('version "0.1.0"', text)
            self.assertIn("on_linux do", text)
            self.assertIn("on_macos do", text)

    def test_formula_renders_exactly_the_two_contract_targets(self):
        with tempfile.TemporaryDirectory() as workdir:
            repo = Path(workdir) / "tap"
            repo.mkdir()
            code, _ = run_freshservice_dispatch(repo, "v0.1.0")
            self.assertEqual(code, 0)
            text = (repo / "Formula" / "freshservice-mcp.rb").read_text(encoding="utf-8")
            # The exact URL set is the rendered target set: Linux x86_64 and
            # Apple Silicon only — no Intel macOS, no Linux ARM, no other
            # product's assets.
            self.assertIn(
                "freshservice-mcp-x86_64-unknown-linux-gnu.tar.gz", text
            )
            self.assertIn(
                "freshservice-mcp-aarch64-apple-darwin.tar.gz", text
            )
            for absent in (
                "x86_64-apple-darwin",
                "aarch64-unknown-linux-gnu",
                "dattobcdr-mcp",
                "winhost-mcp",
            ):
                self.assertNotIn(absent, text, f"{absent} must not render")
            self.assertNotIn("patchelf", text)
            self.assertIn('ENV["FRESHSERVICE_DOMAIN"] = "acme.freshservice.com"', text)
            self.assertIn('assert_equal "freshservice-mcp"', text)

    def test_replay_of_the_same_version_is_a_noop(self):
        with tempfile.TemporaryDirectory() as workdir:
            repo = Path(workdir) / "tap"
            repo.mkdir()
            code, _ = run_freshservice_dispatch(repo, "v0.1.0")
            self.assertEqual(code, 0)
            before = (repo / "Formula" / "freshservice-mcp.rb").read_text(encoding="utf-8")
            code, _ = run_freshservice_dispatch(repo, "v0.1.0")
            self.assertEqual(code, 0, "a same-version replay is a noop, not an error")
            self.assertEqual(
                before, (repo / "Formula" / "freshservice-mcp.rb").read_text(encoding="utf-8")
            )

    def test_downgrade_is_rejected(self):
        with tempfile.TemporaryDirectory() as workdir:
            repo = Path(workdir) / "tap"
            repo.mkdir()
            code, _ = run_freshservice_dispatch(repo, "v0.2.0")
            self.assertEqual(code, 0)
            code, _ = run_freshservice_dispatch(repo, "v0.1.0")
            self.assertNotEqual(code, 0, "a downgrade must be refused")
            self.assertEqual(
                parse_formula_version(
                    (repo / "Formula" / "freshservice-mcp.rb").read_text(encoding="utf-8")
                ),
                "0.2.0",
                "a refused downgrade leaves the formula untouched",
            )

    def test_upgrade_moves_the_version(self):
        with tempfile.TemporaryDirectory() as workdir:
            repo = Path(workdir) / "tap"
            repo.mkdir()
            code, _ = run_freshservice_dispatch(repo, "v0.1.0")
            self.assertEqual(code, 0)
            code, _ = run_freshservice_dispatch(repo, "v0.1.1")
            self.assertEqual(code, 0)
            self.assertEqual(
                parse_formula_version(
                    (repo / "Formula" / "freshservice-mcp.rb").read_text(encoding="utf-8")
                ),
                "0.1.1",
            )

    def test_cross_product_release_is_refused_before_any_write(self):
        # A genuine WINHOST release payload arriving under the freshservice
        # source is an unenrolled pairing: the updater must refuse it.
        with tempfile.TemporaryDirectory() as workdir:
            repo = Path(workdir) / "tap"
            repo.mkdir()
            transport = fakes.FakeTransport()
            from test_winhost_product import winhost_payloads as real_winhost_payloads
            winhost_assets = real_winhost_payloads("v0.1.1")
            transport.on_json(
                "GET",
                f"/repos/{FRESHSERVICE_CONTRACT.source}/releases/tags/v0.1.1",
                (200, fakes.release_json(winhost_assets, "v0.1.1")),
            )
            for name, payload in winhost_assets.items():
                transport.on_download(f"https://api.example/assets/{name}", payload)
            event = {
                "action": "homebrew-tools-release",
                "client_payload": {"repository": FRESHSERVICE_CONTRACT.source, "tag": "v0.1.1"},
            }
            event_file = repo.parent / f"{repo.name}-event.json"
            event_file.write_text(json.dumps(event), encoding="utf-8")
            with mock.patch.dict(
                os.environ,
                {"GITHUB_EVENT_PATH": str(event_file), "TRIGGER_EVENT": "repository_dispatch"},
            ):
                code = fakes.run_updater(
                    ["--trigger", "repository_dispatch", "--repo-root", str(repo)],
                    transport,
                    env={"GITHUB_EVENT_PATH": str(event_file)},
                )
            self.assertNotEqual(code, 0, "cross-product assets must be refused")
            self.assertFalse((repo / "Formula" / "freshservice-mcp.rb").exists())

    def test_v010_requires_the_full_asset_inventory(self):
        # v0.1.0 is the first release: both tarballs, the Windows ZIP, and
        # the manifest are required from the start.
        self.assertEqual(
            FRESHSERVICE_CONTRACT.expected_asset_names("v0.1.0"),
            frozenset(
                {
                    FRESHSERVICE_LINUX_ARCHIVE,
                    FRESHSERVICE_DARWIN_ARCHIVE,
                    FRESHSERVICE_WINDOWS_ARCHIVE,
                    MANIFEST_NAME,
                }
            ),
        )

    def _run_refused_release(self, repo: Path, payloads: dict[str, bytes], tag: str) -> int:
        transport = fakes.FakeTransport()
        serve_freshservice_release(transport, payloads, tag)
        event_file = repo.parent / f"{repo.name}-event.json"
        event_file.write_text(json.dumps({
            "action": "homebrew-tools-release",
            "client_payload": {"repository": FRESHSERVICE_CONTRACT.source, "tag": tag},
        }), encoding="utf-8")
        return fakes.run_updater(
            ["--trigger", "repository_dispatch", "--repo-root", str(repo)],
            transport,
            env={"GITHUB_EVENT_PATH": str(event_file), "TRIGGER_EVENT": "repository_dispatch"},
        )

    def test_missing_windows_zip_is_refused_by_the_updater(self):
        with tempfile.TemporaryDirectory() as workdir:
            repo = Path(workdir) / "tap"
            payloads = freshservice_payloads()
            del payloads[FRESHSERVICE_WINDOWS_ARCHIVE]
            code = self._run_refused_release(repo, payloads, "v0.1.0")
            self.assertNotEqual(code, 0, "a missing Windows ZIP must be refused at v0.1.0")
            self.assertFalse((repo / "Formula" / "freshservice-mcp.rb").exists())

    def test_missing_manifest_is_refused_by_the_updater(self):
        with tempfile.TemporaryDirectory() as workdir:
            repo = Path(workdir) / "tap"
            payloads = freshservice_payloads()
            del payloads[MANIFEST_NAME]
            code = self._run_refused_release(repo, payloads, "v0.1.0")
            self.assertNotEqual(code, 0, "a missing SHA256SUMS must be refused")
            self.assertFalse((repo / "Formula" / "freshservice-mcp.rb").exists())


if __name__ == "__main__":
    unittest.main()
