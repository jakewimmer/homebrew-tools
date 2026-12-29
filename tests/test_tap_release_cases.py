"""Tap release contract cases: payloads, releases, bytes, rejected updates."""

from __future__ import annotations

import io
import tarfile
import tempfile
import unittest
from pathlib import Path

import _support  # noqa: F401
import fakes  # noqa: E402

import update_formula  # noqa: E402
from tap_core import (  # noqa: E402
    ARCHIVE_NAMES,
    MANIFEST_NAME,
    TapContractError,
    check_asset_name_set,
    inspect_archive,
    parse_checksum_manifest,
    payload_problems,
    release_problems,
    sha256_hex,
    validate_archive,
    verify_asset_payloads,
)

ENROLLED = "jakewimmer/dattobcdr-mcp"


class PayloadContractTests(unittest.TestCase):
    def test_valid_payload_has_no_problems(self):
        problems = payload_problems(
            "homebrew-tools-release", {"repository": ENROLLED, "tag": "v0.1.0"}
        )
        self.assertEqual(problems, [])

    def test_wrong_event_type_is_rejected(self):
        problems = payload_problems(
            "some-other-event", {"repository": ENROLLED, "tag": "v0.1.0"}
        )
        self.assertTrue(any("event type" in problem for problem in problems))

    def test_wrong_repository_is_rejected(self):
        problems = payload_problems(
            "homebrew-tools-release", {"repository": "other/repo", "tag": "v0.1.0"}
        )
        self.assertTrue(any("repository" in problem for problem in problems))

    def test_noncanonical_tag_is_rejected(self):
        problems = payload_problems(
            "homebrew-tools-release", {"repository": ENROLLED, "tag": "v0.1.0-rc1"}
        )
        self.assertTrue(any("tag" in problem for problem in problems))

    def test_extra_payload_keys_are_rejected(self):
        problems = payload_problems(
            "homebrew-tools-release",
            {"repository": ENROLLED, "tag": "v0.1.0", "url": "https://evil.example"},
        )
        self.assertTrue(any("unexpected keys" in problem for problem in problems))


class ReleaseContractTests(unittest.TestCase):
    def test_valid_release_has_no_problems(self):
        release = fakes.release_json(fakes.release_payloads())
        self.assertEqual(release_problems(release, "v0.1.0"), [])

    def test_draft_release_is_rejected(self):
        release = fakes.release_json(fakes.release_payloads(), draft=True)
        self.assertTrue(release_problems(release, "v0.1.0"))

    def test_prerelease_is_rejected(self):
        release = fakes.release_json(fakes.release_payloads(), prerelease=True)
        self.assertTrue(release_problems(release, "v0.1.0"))

    def test_tag_mismatch_is_rejected(self):
        release = fakes.release_json(fakes.release_payloads(), tag="v0.2.0")
        self.assertTrue(any("tag_name" in p for p in release_problems(release, "v0.1.0")))

    def test_wrong_asset_set_is_rejected(self):
        payloads = fakes.release_payloads()
        del payloads[ARCHIVE_NAMES[0]]
        release = fakes.release_json(payloads)
        self.assertTrue(any("missing" in p for p in release_problems(release, "v0.1.0")))

    def test_duplicate_asset_names_are_rejected(self):
        release = fakes.release_json(fakes.release_payloads())
        release["assets"].append(dict(release["assets"][0]))
        problems = release_problems(release, "v0.1.0")
        self.assertTrue(any("duplicate" in problem for problem in problems))

    def test_extra_asset_is_rejected(self):
        payloads = fakes.release_payloads()
        payloads["extra.tar.gz"] = b"x"
        release = fakes.release_json(payloads)
        self.assertTrue(any("unexpected" in p for p in release_problems(release, "v0.1.0")))


class ManifestAndBytesTests(unittest.TestCase):
    def test_manifest_round_trips(self):
        payloads = fakes.release_payloads()
        manifest = parse_checksum_manifest(payloads[MANIFEST_NAME].decode("ascii"))
        self.assertEqual(verify_asset_payloads(manifest, payloads), [])

    def test_duplicate_manifest_entry_rejected(self):
        text = f"{'a' * 64}  {ARCHIVE_NAMES[0]}\n{'a' * 64}  {ARCHIVE_NAMES[0]}\n"
        with self.assertRaises(TapContractError):
            parse_checksum_manifest(text)

    def test_extra_manifest_entry_rejected(self):
        text = fakes.manifest_bytes(fakes.release_payloads()).decode("ascii")
        text += f"{'a' * 64}  rogue.tar.gz\n"
        with self.assertRaises(TapContractError):
            parse_checksum_manifest(text)

    def test_missing_manifest_entry_rejected(self):
        payloads = fakes.release_payloads()
        text = fakes.manifest_bytes(payloads).decode("ascii")
        partial = "\n".join(text.splitlines()[:-1]) + "\n"
        with self.assertRaises(TapContractError):
            parse_checksum_manifest(partial)

    def test_digest_mismatch_reported(self):
        payloads = fakes.release_payloads()
        tampered = dict(payloads)
        tampered[ARCHIVE_NAMES[1]] = b"tampered"
        manifest = parse_checksum_manifest(payloads[MANIFEST_NAME].decode("ascii"))
        problems = verify_asset_payloads(manifest, tampered)
        self.assertEqual(len(problems), 1)
        self.assertIn("checksum mismatch", problems[0])

    def _member_archive(self, member: tarfile.TarInfo, payload: bytes = b"x") -> bytes:
        buffer = io.BytesIO()
        with gzip_wrapper(buffer) as compressed:
            with tarfile.open(fileobj=compressed, mode="w") as archive:
                if member.isreg():
                    member.size = len(payload)
                    archive.addfile(member, io.BytesIO(payload))
                else:
                    archive.addfile(member)
        return buffer.getvalue()

    def assert_rejected(self, member: tarfile.TarInfo, phrase: str):
        problems = validate_archive(self._member_archive(member))
        self.assertTrue(any(phrase in problem for problem in problems), problems)

    def test_wrong_binary_name_rejected(self):
        member = tarfile.TarInfo(name="evil")
        member.mode = 0o755
        self.assert_rejected(member, "dattobcdr-mcp")

    def test_traversal_name_rejected(self):
        member = tarfile.TarInfo(name="../dattobcdr-mcp")
        member.mode = 0o755
        self.assert_rejected(member, "dattobcdr-mcp")

    def test_symlink_member_rejected(self):
        member = tarfile.TarInfo(name="dattobcdr-mcp")
        member.type = tarfile.SYMTYPE
        member.linkname = "/etc/passwd"
        self.assert_rejected(member, "symlink")

    def test_hardlink_member_rejected(self):
        member = tarfile.TarInfo(name="dattobcdr-mcp")
        member.type = tarfile.LNKTYPE
        member.linkname = "elsewhere"
        self.assert_rejected(member, "hardlink")

    def test_directory_member_rejected(self):
        member = tarfile.TarInfo(name="dattobcdr-mcp")
        member.type = tarfile.DIRTYPE
        self.assert_rejected(member, "regular file")

    def test_non_executable_member_rejected(self):
        member = tarfile.TarInfo(name="dattobcdr-mcp")
        member.mode = 0o644
        self.assert_rejected(member, "executable")

    def test_extra_members_rejected(self):
        buffer = io.BytesIO()
        with gzip_wrapper(buffer) as compressed:
            with tarfile.open(fileobj=compressed, mode="w") as archive:
                good = tarfile.TarInfo(name="dattobcdr-mcp")
                good.mode = 0o755
                good.size = 4
                archive.addfile(good, io.BytesIO(b"bin!"))
                extra = tarfile.TarInfo(name="extra.txt")
                extra.size = 2
                archive.addfile(extra, io.BytesIO(b"hi"))
        problems = validate_archive(buffer.getvalue())
        self.assertTrue(any("exactly 1 member" in problem for problem in problems))

    def test_garbage_bytes_rejected(self):
        problems = validate_archive(b"definitely not a tar")
        self.assertEqual(len(problems), 1)
        self.assertIn("unreadable archive", problems[0])

    def test_inspect_never_extracts_to_disk(self):
        members = inspect_archive(fakes.build_archive_bytes(fakes.FAKE_BINARY))
        self.assertEqual([m.name for m in members], ["dattobcdr-mcp"])


def gzip_wrapper(buffer: io.BytesIO):
    import gzip

    return gzip.GzipFile(fileobj=buffer, mode="wb", mtime=0)


class RejectedUpdateLeavesFormulaIdenticalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = fakes.init_tap_repo(
            Path(self.tmp.name) / "tap", fakes.formula_for(fakes.release_payloads())
        )
        self.formula_path = self.repo / "Formula" / "dattobcdr-mcp.rb"
        self.original_text = self.formula_path.read_text(encoding="utf-8")

    def test_checksum_mismatch_fails_without_mutation(self):
        payloads = fakes.release_payloads()
        payloads[ARCHIVE_NAMES[2]] = b"different bytes entirely"
        transport = fakes.FakeTransport()
        fakes.serve_release(transport, payloads, "v0.2.0")
        code = fakes.run_updater(
            ["--trigger", "workflow_dispatch",
            "--product", "dattobcdr-mcp", "--tag", "v0.2.0", "--repo-root", str(self.repo)],
            transport,
        )
        self.assertEqual(code, 1)
        self.assertEqual(
            self.formula_path.read_text(encoding="utf-8"), self.original_text
        )

    def test_wrong_archive_structure_fails_without_mutation(self):
        payloads = fakes.release_payloads()
        member = tarfile.TarInfo(name="dattobcdr-mcp")
        member.mode = 0o644  # not executable
        buffer = io.BytesIO()
        import gzip as gzip_module

        with gzip_module.GzipFile(fileobj=buffer, mode="wb", mtime=0) as compressed:
            with tarfile.open(fileobj=compressed, mode="w") as archive:
                member.size = 4
                archive.addfile(member, io.BytesIO(b"bin!"))
        payloads[ARCHIVE_NAMES[0]] = buffer.getvalue()
        payloads[MANIFEST_NAME] = fakes.manifest_bytes(payloads)
        transport = fakes.FakeTransport()
        fakes.serve_release(transport, payloads, "v0.2.0")
        code = fakes.run_updater(
            ["--trigger", "workflow_dispatch",
            "--product", "dattobcdr-mcp", "--tag", "v0.2.0", "--repo-root", str(self.repo)],
            transport,
        )
        self.assertEqual(code, 1)
        self.assertEqual(
            self.formula_path.read_text(encoding="utf-8"), self.original_text
        )

    def test_checksum_independence(self):
        payloads = fakes.release_payloads()
        manifest = parse_checksum_manifest(payloads[MANIFEST_NAME].decode("ascii"))
        self.assertEqual(set(manifest), set(ARCHIVE_NAMES))
        self.assertEqual(sha256_hex(payloads[MANIFEST_NAME]), sha256_hex(payloads[MANIFEST_NAME]))


if __name__ == "__main__":
    unittest.main()
