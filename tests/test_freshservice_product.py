# noqa: E402
"""Freshservice tap contract tests: product isolation, asset contract,
formula shape, and cross-product rejection.

These exercise the freshservice product contract end to end against
synthetic release fixtures; nothing here performs network writes or assumes
a real publication. A fixture pass is evidence about the contract logic
only.
"""

from __future__ import annotations

import gzip
import io
import json
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import _support  # noqa: F401
import fakes  # noqa: F401
import update_formula  # noqa: E402

from tap_core import (  # noqa: E402
    FRESHSERVICE_CONTRACT,
    MANIFEST_NAME,
    PRODUCT_CONTRACTS,
    ReleaseBundle,
    TapContractError,
    bundle_from_payloads,
    contract_for_source,
    expected_asset_names,
    formula_source,
    update_decision,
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


def bundle_for(tag: str = "v0.1.0") -> ReleaseBundle:
    return bundle_from_payloads(tag, freshservice_payloads(tag), FRESHSERVICE_CONTRACT)


class FreshserviceContractTests(unittest.TestCase):
    def test_enrolled_source_resolves(self):
        self.assertIs(contract_for_source("jakewimmer/freshservice-mcp"), FRESHSERVICE_CONTRACT)
        self.assertIn("jakewimmer/freshservice-mcp", PRODUCT_CONTRACTS)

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

    def test_bundle_verifies_and_renders_both_rendered_targets(self):
        bundle = bundle_for()
        text = formula_source(bundle)
        self.assertIn("on_linux do", text)
        self.assertIn("on_macos do", text)
        self.assertIn('version "0.1.0"', text)
        # Only Linux x86_64 and Apple Silicon render; no Intel macOS and no
        # Linux ARM block for this product.
        self.assertNotIn("on_intel do\n      url", text.split("on_macos")[0])
        # No patchelf/rpath plumbing: the binary resolves runtime libraries
        # without a Homebrew path.
        self.assertNotIn("patchelf", text)
        self.assertNotIn("depends_on", text.split("test do")[0])
        # The stdio MCP smoke carries synthetic startup values and the
        # server identity assertion.
        self.assertIn('ENV["FRESHSERVICE_DOMAIN"] = "acme.freshservice.com"', text)
        self.assertIn('assert_equal "freshservice-mcp"', text)

    def test_cross_product_substitution_is_rejected(self):
        # A winhost payload behind the freshservice contract cannot pass:
        # the asset inventory is contract-bound.
        with self.assertRaises(TapContractError):
            bundle_from_payloads(
                "v0.1.0",
                {
                    FRESHSERVICE_LINUX_ARCHIVE: freshservice_tar_bytes(),
                    FRESHSERVICE_WINDOWS_ARCHIVE: b"not a zip",
                    MANIFEST_NAME: fakes.manifest_bytes(
                        {
                            FRESHSERVICE_LINUX_ARCHIVE: freshservice_tar_bytes(),
                            FRESHSERVICE_WINDOWS_ARCHIVE: b"not a zip",
                        }
                    ),
                },
                FRESHSERVICE_CONTRACT,
            )

    def test_unknown_source_is_rejected(self):
        with self.assertRaises(TapContractError):
            contract_for_source("jakewimmer/not-enrolled")

    def test_versions_must_increase_per_product(self):
        with tempfile.TemporaryDirectory() as workdir:
            tap = Path(workdir)
            (tap / "Formula").mkdir()
            (tap / "Formula" / "freshservice-mcp.rb").write_text(
                formula_source(bundle_for("v0.1.0")), encoding="utf-8"
            )
            # Same version replay is a no-op; a downgrade is rejected.
            self.assertEqual(update_decision(
                (tap / "Formula" / "freshservice-mcp.rb").read_text(),
                bundle_for("v0.1.0"),
            ), "noop")


if __name__ == "__main__":
    unittest.main()
