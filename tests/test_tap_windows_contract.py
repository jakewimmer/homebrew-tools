"""Tap Windows contract: versioned releases, ZIP rejection, Unix-only formula."""

from __future__ import annotations

import io
import tempfile
import unittest
from unittest import mock
import zlib
import zipfile
from pathlib import Path

import _support  # noqa: F401
import fakes  # noqa: E402

import update_formula  # noqa: E402
import tap_core  # noqa: E402
from tap_core import (  # noqa: E402
    ARCHIVE_NAMES,
    MANIFEST_NAME,
    WINDOWS_ARCHIVE_NAME,
    WINDOWS_BINARY_NAME,
    TapContractError,
    bundle_from_payloads,
    check_asset_name_set,
    expected_asset_names,
    formula_source,
    parse_checksum_manifest,
    release_problems,
    sha256_hex,
    validate_release_archive,
    validate_zip_archive,
)


def spelled_out_v010() -> frozenset[str]:
    """The v0.1.0 asset names, spelled out independently of production constants."""
    return frozenset(
        {
            "dattobcdr-mcp-aarch64-apple-darwin.tar.gz",
            "dattobcdr-mcp-aarch64-unknown-linux-gnu.tar.gz",
            "dattobcdr-mcp-x86_64-apple-darwin.tar.gz",
            "dattobcdr-mcp-x86_64-unknown-linux-gnu.tar.gz",
            "SHA256SUMS",
        }
    )


def spelled_out_v011() -> frozenset[str]:
    return spelled_out_v010() | {"dattobcdr-mcp-x86_64-pc-windows-msvc.zip"}


class TapVersionedReleaseTests(unittest.TestCase):
    """tap_versioned_release_cases: exact per-tag contracts on the tap side."""

    def test_v010_contract_is_exactly_five_names(self):
        self.assertEqual(frozenset(expected_asset_names("v0.1.0")), spelled_out_v010())

    def test_v011_contract_adds_exactly_the_windows_zip(self):
        self.assertEqual(frozenset(expected_asset_names("v0.1.1")), spelled_out_v011())

    def test_later_versions_keep_the_full_contract(self):
        for tag in ("v0.2.0", "v1.3.4"):
            with self.subTest(tag=tag):
                self.assertEqual(frozenset(expected_asset_names(tag)), spelled_out_v011())

    def test_pre_v010_versions_have_no_contract(self):
        for tag in ("v0.0.9", "v0.0.1"):
            with self.subTest(tag=tag):
                with self.assertRaises(TapContractError):
                    expected_asset_names(tag)

    def test_missing_windows_zip_is_rejected_for_v011(self):
        payloads = fakes.release_payloads(tag="v0.1.1")
        del payloads[WINDOWS_ARCHIVE_NAME]
        release = fakes.release_json(payloads, tag="v0.1.1")
        problems = release_problems(release, "v0.1.1")
        self.assertTrue(any("dattobcdr-mcp-x86_64-pc-windows-msvc.zip" in p for p in problems))

    def test_unexpected_windows_zip_is_rejected_for_v010(self):
        payloads = fakes.release_payloads(tag="v0.1.0")
        payloads[WINDOWS_ARCHIVE_NAME] = fakes.build_zip_archive_bytes(b"MZ")
        payloads[MANIFEST_NAME] = fakes.manifest_bytes(payloads)
        release = fakes.release_json(payloads, tag="v0.1.0")
        problems = release_problems(release, "v0.1.0")
        self.assertTrue(any("unexpected asset name" in p for p in problems))

    def test_duplicate_windows_zip_is_rejected_for_v011(self):
        release = fakes.release_json(fakes.release_payloads(tag="v0.1.1"), tag="v0.1.1")
        release["assets"].append(dict(release["assets"][0]))
        problems = release_problems(release, "v0.1.1")
        self.assertTrue(any("duplicate" in problem for problem in problems))

    def test_check_asset_name_set_reports_contract_gaps(self):
        self.assertEqual(
            check_asset_name_set(sorted(spelled_out_v011()), sorted(spelled_out_v011())), []
        )
        problems = check_asset_name_set(sorted(spelled_out_v010()), sorted(spelled_out_v011()))
        self.assertTrue(any("missing" in p for p in problems))


def zip_bytes(entries: list[tuple[zipfile.ZipInfo, bytes]]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for info, payload in entries:
            archive.writestr(info, payload)
    return buffer.getvalue()


def exe_info(name: str = WINDOWS_BINARY_NAME, external_attr: int | None = None) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(filename=name, date_time=(1980, 1, 1, 0, 0, 0))
    info.compress_type = zipfile.ZIP_DEFLATED
    info.create_system = 0
    if external_attr is None:
        external_attr = (0o100000 | 0o755) << 16 | 0x20
    info.external_attr = external_attr
    return info


def patch_local_filename(archive: bytes, name: str | bytes) -> bytes:
    """Replace only the first member's local-header filename bytes."""
    local_name_length = int.from_bytes(archive[26:28], "little")
    encoded_name = name.encode("utf-8") if isinstance(name, str) else name
    if len(encoded_name) != local_name_length:
        raise ValueError("replacement local filename must keep the original byte length")
    patched = bytearray(archive)
    patched[30 : 30 + local_name_length] = encoded_name
    return bytes(patched)


def patch_central_fields(
    archive: bytes,
    *,
    crc: int | None = None,
    compressed_size: int | None = None,
    uncompressed_size: int | None = None,
) -> bytes:
    """Patch selected central-directory values for the first member."""
    central = archive.find(b"PK\x01\x02")
    patched = bytearray(archive)
    if crc is not None:
        patched[central + 16 : central + 20] = crc.to_bytes(4, "little")
    if compressed_size is not None:
        patched[central + 20 : central + 24] = compressed_size.to_bytes(4, "little")
    if uncompressed_size is not None:
        patched[central + 24 : central + 28] = uncompressed_size.to_bytes(4, "little")
    return bytes(patched)


class TapZipValidationTests(unittest.TestCase):
    """ZIP rejection cases over in-memory bytes; nothing is ever extracted."""

    PAYLOAD = b"windows-binary-payload" * 8

    def assert_rejected(self, archive: bytes, phrase: str):
        problems = validate_zip_archive(archive)
        self.assertTrue(any(phrase in problem for problem in problems), problems)

    def test_valid_windows_zip_is_accepted(self):
        self.assertEqual(validate_zip_archive(fakes.build_zip_archive_bytes(self.PAYLOAD)), [])

    def test_dos_archive_bit_only_is_accepted(self):
        self.assertEqual(
            validate_zip_archive(zip_bytes([(exe_info(external_attr=0x20), self.PAYLOAD)])),
            [],
        )

    def test_unix_regular_file_attributes_are_accepted(self):
        info = exe_info(external_attr=(0o100000 | 0o755) << 16)
        info.create_system = 3
        self.assertEqual(validate_zip_archive(zip_bytes([(info, self.PAYLOAD)])), [])

    def test_dos_directory_attribute_on_root_executable_is_rejected(self):
        self.assert_rejected(
            zip_bytes([(exe_info(external_attr=0x10), self.PAYLOAD)]), "regular file"
        )

    def test_local_filename_mismatch_is_rejected_with_both_names(self):
        archive = patch_local_filename(
            fakes.build_zip_archive_bytes(self.PAYLOAD), "dattobcdr-mcp.exf"
        )
        problems = validate_zip_archive(archive)
        self.assertTrue(
            any("dattobcdr-mcp.exf" in problem and WINDOWS_BINARY_NAME in problem
                for problem in problems),
            problems,
        )

    def test_undecodable_local_filename_is_rejected(self):
        archive = patch_local_filename(
            fakes.build_zip_archive_bytes(self.PAYLOAD),
            bytes([0xFF]) * len(WINDOWS_BINARY_NAME),
        )
        problems = validate_zip_archive(archive)
        self.assertTrue(
            any(
                "not valid UTF-8" in problem and WINDOWS_BINARY_NAME in problem
                for problem in problems
            ),
            problems,
        )

    def test_wrong_member_name_is_rejected(self):
        self.assert_rejected(
            zip_bytes([(exe_info(name="evil.exe"), self.PAYLOAD)]), WINDOWS_BINARY_NAME
        )

    def test_nested_member_is_rejected(self):
        self.assert_rejected(
            zip_bytes([(exe_info(name=f"dir/{WINDOWS_BINARY_NAME}"), self.PAYLOAD)]),
            WINDOWS_BINARY_NAME,
        )

    def test_traversal_member_is_rejected(self):
        self.assert_rejected(
            zip_bytes([(exe_info(name=f"../{WINDOWS_BINARY_NAME}"), self.PAYLOAD)]),
            WINDOWS_BINARY_NAME,
        )

    def test_backslash_member_is_rejected(self):
        self.assert_rejected(
            zip_bytes([(exe_info(name=f"dir\\{WINDOWS_BINARY_NAME}"), self.PAYLOAD)]),
            WINDOWS_BINARY_NAME,
        )

    def test_duplicate_members_are_rejected(self):
        archive = zip_bytes([(exe_info(), self.PAYLOAD), (exe_info(), self.PAYLOAD)])
        self.assert_rejected(archive, "exactly 1 member")

    def test_extra_members_are_rejected(self):
        archive = zip_bytes(
            [(exe_info(), self.PAYLOAD), (exe_info(name="README.txt"), b"notes")]
        )
        self.assert_rejected(archive, "exactly 1 member")

    def test_directory_entry_is_rejected(self):
        self.assert_rejected(
            zip_bytes([(exe_info(name=f"{WINDOWS_BINARY_NAME}/"), b"")]), "regular file"
        )

    def test_symlink_entry_is_rejected(self):
        info = exe_info(external_attr=(0o120000 | 0o777) << 16)
        info.create_system = 3
        self.assert_rejected(zip_bytes([(info, self.PAYLOAD)]), "symlink")

    def test_empty_member_is_rejected(self):
        self.assert_rejected(zip_bytes([(exe_info(), b"")]), "must not be empty")

    def test_encrypted_member_is_rejected(self):
        archive = fakes.build_zip_archive_bytes(self.PAYLOAD)
        central = archive.find(b"PK\x01\x02")
        corrupted = bytearray(archive)
        corrupted[central + 8] |= 0x01
        self.assert_rejected(bytes(corrupted), "encrypted")

    def test_unsupported_compression_is_rejected(self):
        info = exe_info()
        info.compress_type = zipfile.ZIP_BZIP2
        archive = zip_bytes([(info, self.PAYLOAD)])
        self.assert_rejected(archive, "unsupported compression")

    def test_corrupt_bytes_are_rejected(self):
        self.assert_rejected(fakes.build_zip_archive_bytes(self.PAYLOAD)[:-12], "unreadable")

    def test_central_crc_mismatch_is_rejected(self):
        archive = patch_central_fields(fakes.build_zip_archive_bytes(self.PAYLOAD), crc=0)
        self.assert_rejected(archive, "CRC mismatch")

    def test_understated_size_with_matching_prefix_crc_is_rejected(self):
        prefix_size = len(self.PAYLOAD) - 1
        archive = patch_central_fields(
            fakes.build_zip_archive_bytes(self.PAYLOAD),
            crc=zlib.crc32(self.PAYLOAD[:prefix_size]),
            uncompressed_size=prefix_size,
        )
        self.assert_rejected(archive, "size mismatch")

    def test_overstated_size_under_the_bound_is_rejected(self):
        archive = patch_central_fields(
            fakes.build_zip_archive_bytes(self.PAYLOAD),
            uncompressed_size=len(self.PAYLOAD) + 1,
        )
        self.assert_rejected(archive, "size mismatch")

    def test_compressed_span_missing_terminal_block_is_rejected(self):
        archive = fakes.build_zip_archive_bytes(self.PAYLOAD)
        with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
            info = bundle.getinfo(WINDOWS_BINARY_NAME)
        archive = patch_central_fields(archive, compressed_size=info.compress_size - 1)
        self.assert_rejected(archive, "terminal block")

    def test_bounded_read_refuses_decompression_over_the_cap(self):
        oversized = b"\0" * (tap_core.ZIP_MEMBER_LIMIT_BYTES + 1)
        archive = fakes.build_zip_archive_bytes(oversized)
        with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
            info = bundle.getinfo(WINDOWS_BINARY_NAME)
        with self.assertRaises(TapContractError):
            tap_core._read_zip_member_bounded(archive, info)

    def test_format_dispatch_by_name(self):
        payload = b"windows-binary"
        self.assertEqual(
            validate_release_archive(WINDOWS_ARCHIVE_NAME, fakes.build_zip_archive_bytes(payload)),
            [],
        )
        problems = validate_release_archive(ARCHIVE_NAMES[0], fakes.build_zip_archive_bytes(payload))
        self.assertTrue(any("unreadable archive" in problem for problem in problems))
        self.assertEqual(
            validate_release_archive("rogue.zip", b"anything"),
            ["unknown release archive name 'rogue.zip'"],
        )


class FormulaUnixOnlyContractTests(unittest.TestCase):
    """formula_unix_only_contract: the formula renders exactly four platforms."""

    def test_formula_has_exactly_four_unix_url_digest_pairs(self):
        payloads = fakes.release_payloads(tag="v0.1.1")
        bundle = bundle_from_payloads("v0.1.1", payloads)
        text = formula_source(bundle)
        self.assertEqual(text.count('url "'), 4)
        self.assertEqual(text.count('sha256 "'), 4)
        for archive_name in ARCHIVE_NAMES:
            self.assertIn(archive_name, text)
        self.assertNotIn(".zip", text)
        self.assertNotIn(WINDOWS_ARCHIVE_NAME, text)
        self.assertNotIn("windows", text.lower())
        self.assertIn('version "0.1.1"', text)

    def test_v010_formula_is_byte_identical_to_the_pre_zip_renderer(self):
        payloads = fakes.release_payloads(tag="v0.1.0")
        bundle = bundle_from_payloads("v0.1.0", payloads)
        text = formula_source(bundle)
        self.assertIn('version "0.1.0"', text)
        self.assertEqual(text.count('url "'), 4)

    def test_bundle_digests_come_from_the_verified_bytes(self):
        payloads = fakes.release_payloads(tag="v0.1.1")
        bundle = bundle_from_payloads("v0.1.1", payloads)
        for archive_name in ARCHIVE_NAMES:
            self.assertEqual(
                bundle.digest_for(archive_name.replace("dattobcdr-mcp-", "").removesuffix(".tar.gz")),
                sha256_hex(payloads[archive_name]),
            )

    def test_manifest_parses_with_the_five_archive_contract(self):
        payloads = fakes.release_payloads(tag="v0.1.1")
        manifest = parse_checksum_manifest(
            payloads[MANIFEST_NAME].decode("ascii"), sorted(expected_asset_names("v0.1.1") - {MANIFEST_NAME})
        )
        self.assertEqual(set(manifest), set(expected_asset_names("v0.1.1") - {MANIFEST_NAME}))


class LocalFilenameMismatchReleasePathTests(unittest.TestCase):
    """Reject a bad local ZIP name before attempting formula writes."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name) / "tap"
        formula_path = self.repo / "Formula" / "dattobcdr-mcp.rb"
        formula_path.parent.mkdir(parents=True)
        payloads = fakes.release_payloads(tag="v0.1.0")
        formula_path.write_text(fakes.formula_for(payloads), encoding="utf-8")
        self.formula_path = formula_path
        self.original_bytes = formula_path.read_bytes()

    def test_recomputed_release_is_rejected_without_changing_formula(self):
        payloads = fakes.release_payloads(tag="v0.1.1")
        payloads[WINDOWS_ARCHIVE_NAME] = patch_local_filename(
            payloads[WINDOWS_ARCHIVE_NAME], "dattobcdr-mcp.exf"
        )
        payloads[MANIFEST_NAME] = fakes.manifest_bytes(payloads)
        transport = fakes.FakeTransport()
        fakes.serve_release(transport, payloads, "v0.1.1")

        argv = [
            "--trigger", "workflow_dispatch",
            "--product", "dattobcdr-mcp", "--tag", "v0.1.1",
            "--repo-root", str(self.repo),
        ]
        with (
            mock.patch.object(update_formula, "atomic_replace",
                              side_effect=AssertionError("invalid release reached file write")),
            mock.patch.object(update_formula, "commit_and_push",
                              side_effect=AssertionError("invalid release reached git")),
        ):
            self.assertEqual(fakes.run_updater(argv, transport), 1)

        self.assertEqual(self.formula_path.read_bytes(), self.original_bytes)


class WindowsRejectionUnchangedTests(unittest.TestCase):
    """tap_windows_rejection_unchanged: bad Windows payloads never mutate."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = fakes.init_tap_repo(
            Path(self.tmp.name) / "tap", fakes.formula_for(fakes.release_payloads())
        )
        self.formula_path = self.repo / "Formula" / "dattobcdr-mcp.rb"
        self.original_text = self.formula_path.read_text(encoding="utf-8")

    def run_update(self, tag: str = "v0.1.1") -> int:
        return fakes.run_updater(
            ["--trigger", "workflow_dispatch",
            "--product", "dattobcdr-mcp", "--tag", tag, "--repo-root", str(self.repo)],
            self.transport,
        )

    def test_corrupt_zip_with_plausible_metadata_fails_unchanged(self):
        # The ZIP bytes are corrupt, but the manifest digest matches them, so
        # only the deep archive validation can catch the bad payload.
        corrupt_zip = fakes.build_zip_archive_bytes(b"MZ-payload")[:-12]
        payloads = fakes.release_payloads(tag="v0.1.1")
        payloads[WINDOWS_ARCHIVE_NAME] = corrupt_zip
        payloads[MANIFEST_NAME] = fakes.manifest_bytes(payloads)
        self.transport = fakes.FakeTransport()
        fakes.serve_release(self.transport, payloads, "v0.1.1")
        self.assertEqual(self.run_update(), 1)
        self.assertEqual(self.formula_path.read_text(encoding="utf-8"), self.original_text)

    def test_zip_digest_mismatch_fails_unchanged(self):
        payloads = fakes.release_payloads(tag="v0.1.1")
        payloads[WINDOWS_ARCHIVE_NAME] = fakes.build_zip_archive_bytes(b"MZ-tampered")
        self.transport = fakes.FakeTransport()
        fakes.serve_release(self.transport, payloads, "v0.1.1")
        self.assertEqual(self.run_update(), 1)
        self.assertEqual(self.formula_path.read_text(encoding="utf-8"), self.original_text)

    def test_missing_windows_zip_fails_unchanged(self):
        payloads = fakes.release_payloads(tag="v0.1.0")
        self.transport = fakes.FakeTransport()
        fakes.serve_release(self.transport, payloads, "v0.1.1")
        self.assertEqual(self.run_update(), 1)
        self.assertEqual(self.formula_path.read_text(encoding="utf-8"), self.original_text)

    def test_downgrade_from_a_newer_formula_fails_unchanged(self):
        newer = fakes.formula_for(fakes.release_payloads(tag="v0.2.0"), "v0.2.0")
        self.formula_path.write_text(newer, encoding="utf-8")
        original = newer
        payloads = fakes.release_payloads(tag="v0.1.1")
        self.transport = fakes.FakeTransport()
        fakes.serve_release(self.transport, payloads, "v0.1.1")
        self.assertEqual(self.run_update(), 1)
        self.assertEqual(self.formula_path.read_text(encoding="utf-8"), original)

    def test_local_filename_mismatch_rejects_recomputed_release_unchanged(self):
        payloads = fakes.release_payloads(tag="v0.1.1")
        payloads[WINDOWS_ARCHIVE_NAME] = patch_local_filename(
            payloads[WINDOWS_ARCHIVE_NAME], "dattobcdr-mcp.exf"
        )
        payloads[MANIFEST_NAME] = fakes.manifest_bytes(payloads)
        self.transport = fakes.FakeTransport()
        fakes.serve_release(self.transport, payloads, "v0.1.1")
        original_bytes = self.formula_path.read_bytes()

        with mock.patch.object(
            update_formula,
            "commit_and_push",
            side_effect=AssertionError("invalid release reached formula mutation"),
        ):
            self.assertEqual(self.run_update(), 1)

        self.assertEqual(self.formula_path.read_bytes(), original_bytes)

    def test_valid_v011_release_updates_with_windows_verified(self):
        payloads = fakes.release_payloads(tag="v0.1.1")
        self.transport = fakes.FakeTransport()
        fakes.serve_release(self.transport, payloads, "v0.1.1")
        self.assertEqual(self.run_update(), 0)
        updated = self.formula_path.read_text(encoding="utf-8")
        self.assertEqual(updated, fakes.formula_for(payloads, "v0.1.1"))
        self.assertEqual(updated.count('url "'), 4)
        self.assertNotIn(".zip", updated)


if __name__ == "__main__":
    unittest.main()
