# noqa: E402
"""Winhost tap contract tests: product isolation, asset contract, formula
shape, interleaved versioning, and explicit platform rejection.

These exercise the winhost product contract end to end against synthetic
release fixtures; nothing here performs network writes or assumes a real
publication. A fixture pass is evidence about the contract logic only.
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
import fakes  # noqa: E402
import update_formula  # noqa: E402

from tap_core import (  # noqa: E402
    DATTO_CONTRACT,
    MANIFEST_NAME,
    WINHOST_CONTRACT,
    ReleaseBundle,
    TapContractError,
    bundle_from_payloads,
    contract_for_source,
    expected_asset_names,
    formula_source,
    parse_checksum_manifest,
    payload_problems,
    release_problems,
    update_decision,
    validate_release_archive,
    version_key,
)

WINHOST_LINUX_ARCHIVE = "winhost-mcp-x86_64-unknown-linux-gnu.tar.gz"
WINHOST_WINDOWS_ARCHIVE = "winhost-mcp-x86_64-pc-windows-msvc.zip"
WINHOST_BINARY = b"\x7fELF-fake-winhost-mcp-binary"
WINHOST_EXE = b"MZ-fake-winhost-mcp-windows-binary"


def winhost_tar_bytes(payload: bytes = WINHOST_BINARY) -> bytes:
    member = tarfile.TarInfo(name="winhost-mcp")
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


def winhost_zip_bytes(payload: bytes = WINHOST_EXE) -> bytes:
    info = zipfile.ZipInfo(
        filename=WINHOST_CONTRACT.windows_binary_name, date_time=(1980, 1, 1, 0, 0, 0)
    )
    info.compress_type = zipfile.ZIP_DEFLATED
    info.create_system = 0
    info.external_attr = (0o100000 | 0o755) << 16 | 0x20
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(info, payload)
    return buffer.getvalue()


def winhost_payloads(tag: str = "v0.1.0") -> dict[str, bytes]:
    payloads = {
        WINHOST_LINUX_ARCHIVE: winhost_tar_bytes(),
        WINHOST_WINDOWS_ARCHIVE: winhost_zip_bytes(),
    }
    payloads[MANIFEST_NAME] = fakes.manifest_bytes(payloads)
    return payloads


def serve_winhost_release(
    transport: fakes.FakeTransport, payloads: dict[str, bytes], tag: str
) -> None:
    """Wire a fake transport to serve one winhost release."""
    transport.on_json(
        "GET",
        f"/repos/{WINHOST_CONTRACT.source}/releases/tags/{tag}",
        (200, fakes.release_json(payloads, tag)),
    )
    for name, payload in payloads.items():
        transport.on_download(f"https://api.example/assets/{name}", payload)


def run_winhost_dispatch(repo: Path, tag: str = "v0.1.0") -> tuple[int, fakes.FakeTransport]:
    """Run the updater with a winhost repository_dispatch event.

    The event file lives outside the tap checkout, as it does on a runner.
    """
    transport = fakes.FakeTransport()
    serve_winhost_release(transport, winhost_payloads(tag), tag)
    event = {
        "action": "homebrew-tools-release",
        "client_payload": {"repository": WINHOST_CONTRACT.source, "tag": tag},
    }
    event_file = repo.parent / f"{repo.name}-event.json"
    event_file.write_text(json.dumps(event), encoding="utf-8")
    sentinel = object()
    saved_event_path = os.environ.get("GITHUB_EVENT_PATH", sentinel)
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
        if saved_event_path is sentinel:
            os.environ.pop("GITHUB_EVENT_PATH", None)
        else:
            os.environ["GITHUB_EVENT_PATH"] = saved_event_path
        event_file.unlink(missing_ok=True)
    return code, transport


class WinhostAssetContractTests(unittest.TestCase):
    """tap_winhost_asset_contract: exact release set and archive shapes."""

    def test_v010_contract_is_exactly_three_names(self):
        self.assertEqual(
            frozenset(WINHOST_CONTRACT.expected_asset_names("v0.1.0")),
            frozenset({WINHOST_LINUX_ARCHIVE, WINHOST_WINDOWS_ARCHIVE, MANIFEST_NAME}),
        )

    def test_datto_contract_is_unchanged_for_the_same_tag(self):
        # The two products' contracts stay independent: v0.1.0 for Datto is
        # the four-Unix-archive shape without any winhost assets.
        self.assertNotIn(WINHOST_WINDOWS_ARCHIVE, expected_asset_names("v0.1.0"))
        self.assertIn(
            "dattobcdr-mcp-aarch64-apple-darwin.tar.gz", expected_asset_names("v0.1.0")
        )

    def test_missing_windows_zip_is_rejected(self):
        payloads = winhost_payloads()
        del payloads[WINHOST_WINDOWS_ARCHIVE]
        payloads[MANIFEST_NAME] = fakes.manifest_bytes(payloads)
        release = fakes.release_json(payloads)
        problems = release_problems(release, "v0.1.0", WINHOST_CONTRACT)
        self.assertTrue(
            any(WINHOST_WINDOWS_ARCHIVE in problem for problem in problems), problems
        )

    def test_extra_datto_asset_is_rejected_for_winhost(self):
        payloads = winhost_payloads()
        datto_archive = "dattobcdr-mcp-x86_64-unknown-linux-gnu.tar.gz"
        payloads[datto_archive] = fakes.build_archive_bytes(b"ELF")
        payloads[MANIFEST_NAME] = fakes.manifest_bytes(payloads)
        release = fakes.release_json(payloads)
        problems = release_problems(release, "v0.1.0", WINHOST_CONTRACT)
        self.assertTrue(any(datto_archive in p for p in problems), problems)

    def test_archive_validation_dispatches_by_contract(self):
        payloads = winhost_payloads()
        self.assertEqual(
            validate_release_archive(
                WINHOST_LINUX_ARCHIVE, payloads[WINHOST_LINUX_ARCHIVE], WINHOST_CONTRACT
            ),
            [],
        )
        self.assertEqual(
            validate_release_archive(
                WINHOST_WINDOWS_ARCHIVE,
                payloads[WINHOST_WINDOWS_ARCHIVE],
                WINHOST_CONTRACT,
            ),
            [],
        )
        # The Datto Windows archive name is unknown to the winhost contract.
        problems = validate_release_archive(
            "dattobcdr-mcp-x86_64-pc-windows-msvc.zip",
            winhost_zip_bytes(),
            WINHOST_CONTRACT,
        )
        self.assertTrue(any("unknown release archive name" in p for p in problems))

    def test_cross_product_member_name_is_rejected(self):
        # A Datto-named member inside a winhost archive fails the name check.
        member = tarfile.TarInfo(name="dattobcdr-mcp")
        payload = b"\x7fELF"
        member.size = len(payload)
        member.mode = 0o755
        buffer = io.BytesIO()
        with gzip.GzipFile(fileobj=buffer, mode="wb", mtime=0) as compressed:
            with tarfile.open(fileobj=compressed, mode="w") as archive:
                archive.addfile(member, io.BytesIO(payload))
        problems = validate_release_archive(
            WINHOST_LINUX_ARCHIVE, buffer.getvalue(), WINHOST_CONTRACT
        )
        self.assertTrue(any("winhost-mcp" in problem for problem in problems), problems)


class WinhostProductIsolationTests(unittest.TestCase):
    """tap_product_isolation: producers route to their own formula only."""

    def test_unrecognized_producer_is_rejected_before_writes(self):
        problems = payload_problems(
            "homebrew-tools-release",
            {"repository": "jakewimmer/some-other-repo", "tag": "v1.0.0"},
        )
        self.assertTrue(any("not an enrolled producer" in p for p in problems))
        with self.assertRaises(TapContractError):
            contract_for_source("jakewimmer/some-other-repo")

    def test_winhost_release_creates_winhost_formula_and_leaves_datto(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = fakes.init_tap_repo(
                Path(tmp) / "tap",
                'class DattobcdrMcp < Formula\n  version "0.1.1"\nend\n',
                with_origin=True,
            )
            datto_before = (repo / DATTO_CONTRACT.formula_path).read_text(
                encoding="utf-8"
            )
            code, transport = run_winhost_dispatch(repo, "v0.1.0")
            self.assertEqual(code, 0)
            winhost_formula = repo / WINHOST_CONTRACT.formula_path
            self.assertTrue(winhost_formula.is_file(), "winhost formula created")
            text = winhost_formula.read_text(encoding="utf-8")
            self.assertIn('version "0.1.0"', text)
            self.assertIn("class WinhostMcp < Formula", text)
            # Only the Linux x86_64 target renders.
            self.assertIn("x86_64-unknown-linux-gnu", text)
            self.assertNotIn("aarch64", text)
            self.assertNotIn("on_macos", text)
            self.assertIn('depends_on "krb5"', text)
            self.assertIn("Open3.capture3", text)
            # The Datto formula is untouched.
            self.assertEqual(
                (repo / DATTO_CONTRACT.formula_path).read_text(encoding="utf-8"),
                datto_before,
            )
            # The updater contacted only the winhost repository for API
            # calls, and downloaded exactly the winhost asset set.
            downloaded: set[str] = set()
            for call in transport.calls:
                if call[0] == "json":
                    self.assertIn("winhost-mcp", call[2])
                else:
                    downloaded.add(call[1].rsplit("/", 1)[-1])
            self.assertEqual(
                downloaded,
                {WINHOST_LINUX_ARCHIVE, WINHOST_WINDOWS_ARCHIVE, MANIFEST_NAME},
            )

    def test_winhost_formula_renders_independent_of_datto_digests(self):
        payloads = winhost_payloads()
        manifest = parse_checksum_manifest(
            payloads[MANIFEST_NAME].decode("ascii"),
            WINHOST_CONTRACT.expected_archive_names("v0.1.0"),
        )
        self.assertEqual(
            sorted(manifest), sorted([WINHOST_LINUX_ARCHIVE, WINHOST_WINDOWS_ARCHIVE])
        )
        bundle = bundle_from_payloads("v0.1.0", payloads, WINHOST_CONTRACT)
        text = formula_source(bundle)
        self.assertNotIn("dattobcdr", text)
        self.assertIn("winhost-mcp-x86_64-unknown-linux-gnu.tar.gz", text)


class WinhostVersionInterleavingTests(unittest.TestCase):
    """tap_version_interleaving: two products version independently."""

    def test_interleaved_products_track_their_own_versions(self):
        datto_payloads = fakes.release_payloads(tag="v0.1.1")
        datto_bundle = bundle_from_payloads("v0.1.1", datto_payloads, DATTO_CONTRACT)
        winhost_bundle = bundle_from_payloads(
            "v0.1.0", winhost_payloads(), WINHOST_CONTRACT
        )
        self.assertEqual(version_key(datto_bundle.version), (0, 1, 1))
        self.assertEqual(version_key(winhost_bundle.version), (0, 1, 0))
        datto_text = formula_source(datto_bundle)
        winhost_text = formula_source(winhost_bundle)
        self.assertEqual(update_decision(datto_text, datto_bundle), "noop")
        self.assertEqual(update_decision(winhost_text, winhost_bundle), "noop")

    def test_cross_product_same_version_is_divergence_rejected(self):
        # Applying a Datto bundle (v0.1.0) to a rendered winhost formula is
        # same-version divergence; the decision layer rejects it, and the
        # routing layer (per-contract formula paths) prevents it entirely.
        winhost_text = formula_source(
            bundle_from_payloads("v0.1.0", winhost_payloads(), WINHOST_CONTRACT)
        )
        datto_same_version = bundle_from_payloads(
            "v0.1.0", fakes.release_payloads(tag="v0.1.0"), DATTO_CONTRACT
        )
        self.assertEqual(
            update_decision(winhost_text, datto_same_version), "reject"
        )

    def test_same_version_divergence_rejected_for_winhost(self):
        winhost_text = formula_source(
            bundle_from_payloads("v0.1.0", winhost_payloads(), WINHOST_CONTRACT)
        )
        tampered = dict(
            bundle_from_payloads(
                "v0.1.0", winhost_payloads(), WINHOST_CONTRACT
            ).target_digests
        )
        tampered["x86_64-unknown-linux-gnu"] = "c" * 64
        divergent = ReleaseBundle(
            tag="v0.1.0",
            version="0.1.0",
            target_digests=tampered,
            contract=WINHOST_CONTRACT,
        )
        self.assertEqual(update_decision(winhost_text, divergent), "reject")


class WinhostPlatformRejectionTests(unittest.TestCase):
    """tap_unsupported_platform: only Linux x86_64 installs are rendered."""

    def test_formula_has_no_macos_or_arm_blocks(self):
        text = formula_source(
            bundle_from_payloads("v0.1.0", winhost_payloads(), WINHOST_CONTRACT)
        )
        for banned in ("on_macos", "aarch64", "x86_64-apple-darwin"):
            self.assertNotIn(banned, text)
        self.assertIn("on_linux do", text)
        self.assertIn("on_intel do", text)

    def test_formula_patches_rpath_to_homebrew_krb5(self):
        # The staged Linux artifact resolves krb5 from system paths only; the
        # formula must add a RUNPATH to Homebrew's krb5 at install time so a
        # brew-installed binary resolves its declared dependency.
        text = formula_source(
            bundle_from_payloads("v0.1.0", winhost_payloads(), WINHOST_CONTRACT)
        )
        self.assertIn('depends_on "patchelf" => :build', text)
        self.assertIn('system Formula["patchelf"].opt_bin/"patchelf"', text)
        self.assertIn('--set-rpath', text)
        self.assertIn('HOMEBREW_PREFIX/"opt/krb5/lib"', text)

    def test_verify_matrix_covers_only_linux_x86_64_for_winhost(self):
        workflow = Path(".github/workflows/update-cask.yml").read_text(encoding="utf-8")
        # The winhost verify job exists and pins exactly the Linux x86_64
        # target on a Linux runner; no macOS runners for winhost.
        self.assertIn("verify-winhost", workflow)
        winhost_section = workflow.split("verify-winhost:", 1)[1]
        winhost_section = winhost_section.split("\n  verify-datto:", 1)[0]
        winhost_section = winhost_section.split("\n  verify-freshservice:", 1)[0]
        self.assertIn("x86_64-unknown-linux-gnu", winhost_section)
        self.assertNotIn("macos-15", winhost_section)
        # The Datto contract keeps rendering all four targets.
        self.assertEqual(len(DATTO_CONTRACT.formula_targets), 4)


if __name__ == "__main__":
    unittest.main()
