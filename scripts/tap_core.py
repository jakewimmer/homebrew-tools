# pattern: Functional Core
"""Pure contracts for the jakewimmer/tools tap updater.

Release validation, version monotonicity, and formula rendering live here
as plain functions over data. The updater script performs all network,
filesystem, and git I/O and passes bytes, text, and parsed JSON in, so
every rule is unit-testable without network access or a real tap.
"""

from __future__ import annotations

import hashlib
import io
import re
import tarfile
import zlib
import zipfile
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

ENROLLED_SOURCE = "jakewimmer/dattobcdr-mcp"
TAP_REPOSITORY = "jakewimmer/homebrew-tools"
EVENT_TYPE = "homebrew-tools-release"
FORMULA_NAME = "dattobcdr-mcp"
FORMULA_PATH = "Formula/dattobcdr-mcp.rb"
MANIFEST_NAME = "SHA256SUMS"
BINARY_NAME = "dattobcdr-mcp"

TARGETS = (
    "aarch64-apple-darwin",
    "x86_64-apple-darwin",
    "aarch64-unknown-linux-gnu",
    "x86_64-unknown-linux-gnu",
)
ARCHIVE_NAMES = tuple(f"{FORMULA_NAME}-{target}.tar.gz" for target in TARGETS)
UNIX_ONLY_ASSET_NAMES = frozenset({*ARCHIVE_NAMES, MANIFEST_NAME})

WINDOWS_TARGET = "x86_64-pc-windows-msvc"
WINDOWS_BINARY_NAME = "dattobcdr-mcp.exe"
WINDOWS_ARCHIVE_NAME = f"{FORMULA_NAME}-{WINDOWS_TARGET}.zip"
FULL_ASSET_NAMES = frozenset({*ARCHIVE_NAMES, WINDOWS_ARCHIVE_NAME, MANIFEST_NAME})

# The asset contract is bound to the release version: v0.1.0 ships exactly
# the four Unix archives plus the manifest, and v0.1.1 and later add the
# Windows ZIP. No contract exists before v0.1.0, so older versions fail
# instead of silently matching either shape. The formula keeps rendering
# exactly the four Unix targets for every version.
FIRST_RELEASED_VERSION = (0, 1, 0)
WINDOWS_INTRODUCED_VERSION = (0, 1, 1)

_TAG_PATTERN = re.compile(r"^v(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")
_VERSION_PATTERN = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
_SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")

DOWNLOAD_LIMIT_BYTES = 64 * 1024 * 1024

# Upper bound for the decompressed size of a single ZIP member, matching the
# per-asset download bound; declared and actual member sizes both obey it.
ZIP_MEMBER_LIMIT_BYTES = 64 * 1024 * 1024

_ZIP_FILE_TYPE_MASK = 0o170000
_ZIP_REGULAR_FILE_TYPE = 0o100000
_ZIP_SYMLINK_FILE_TYPE = 0o120000


class TapContractError(ValueError):
    """Raised when an input is structurally invalid, not merely rejected."""


def is_canonical_tag(tag: str) -> bool:
    """Return True for canonical stable tags of the form vX.Y.Z."""
    return bool(_TAG_PATTERN.match(tag))


def tag_version(tag: str) -> str:
    """Return the bare version for a canonical tag.

    Raises:
        TapContractError: when the tag is not canonical.
    """
    if not is_canonical_tag(tag):
        raise TapContractError(f"tag {tag!r} is not a canonical vX.Y.Z release tag")
    return tag[1:]


def version_key(version: str) -> tuple[int, int, int]:
    """Parse a semantic version into a comparable integer tuple.

    Raises:
        TapContractError: when the version is not X.Y.Z with integer parts.
    """
    match = _VERSION_PATTERN.match(version)
    if match is None:
        raise TapContractError(f"version {version!r} is not a numeric X.Y.Z version")
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)))


def expected_asset_names(tag: str) -> frozenset[str]:
    """Return the exact published asset set required for a release tag.

    v0.1.0 must contain exactly the four Unix archives plus SHA256SUMS,
    and v0.1.1 and later additionally require the Windows ZIP. Versions
    older than v0.1.0 have no defined contract and raise, so unknown
    historic tags fail instead of silently matching either shape.

    Raises:
        TapContractError: when the tag is not canonical or predates the
            first released contract.
    """
    version = version_key(tag_version(tag))
    if version < FIRST_RELEASED_VERSION:
        raise TapContractError(
            f"tag {tag!r} predates the first released contract v0.1.0; "
            "no asset contract is defined for it"
        )
    if version < WINDOWS_INTRODUCED_VERSION:
        return UNIX_ONLY_ASSET_NAMES
    return FULL_ASSET_NAMES


def expected_archive_names(tag: str) -> tuple[str, ...]:
    """Return the archive names (without the manifest) required for a tag.

    Raises:
        TapContractError: via expected_asset_names for unsupported tags.
    """
    return tuple(sorted(expected_asset_names(tag) - {MANIFEST_NAME}))


def payload_problems(event_type: str, payload: Mapping[str, object]) -> list[str]:
    """Validate a dispatch payload against the single enrolled contract.

    The payload is a hint only: every accepted value must name the one
    enrolled producer and a canonical tag, and no other keys are allowed.
    """
    problems: list[str] = []
    if event_type != EVENT_TYPE:
        problems.append(f"event type must be {EVENT_TYPE!r}, got {event_type!r}")
    allowed = {"repository", "tag"}
    unexpected = sorted(set(payload) - allowed)
    if unexpected:
        problems.append(f"payload has unexpected keys: {unexpected}")
    if payload.get("repository") != ENROLLED_SOURCE:
        problems.append(
            f"payload repository must be {ENROLLED_SOURCE!r}, "
            f"got {payload.get('repository')!r}"
        )
    tag = payload.get("tag")
    if not isinstance(tag, str) or not is_canonical_tag(tag):
        problems.append(f"payload tag {tag!r} is not a canonical vX.Y.Z release tag")
    return problems


def sha256_hex(data: bytes) -> str:
    """Return the lowercase SHA-256 hex digest of a byte string."""
    return hashlib.sha256(data).hexdigest()


def release_asset_names(release: Mapping[str, object]) -> list[str]:
    """Extract asset names from a GitHub release object.

    Raises:
        TapContractError: when the release has no assets list or an entry
            lacks a name.
    """
    assets = release.get("assets")
    if not isinstance(assets, list):
        raise TapContractError("release response has no assets list")
    names: list[str] = []
    for asset in assets:
        if not isinstance(asset, dict) or not isinstance(asset.get("name"), str):
            raise TapContractError("release asset entry is missing a name")
        names.append(asset["name"])
    return names


def check_asset_name_set(
    names: Iterable[str], expected: Iterable[str] = UNIX_ONLY_ASSET_NAMES
) -> list[str]:
    """Validate that asset names are exactly the expected release set.

    The expected set is spelled out from the tag-derived contract; the
    default covers only the v0.1.0 four-archive shape, so every caller
    handling a real release passes expected_asset_names(tag) explicitly.
    """
    required = frozenset(expected)
    problems: list[str] = []
    seen: dict[str, int] = {}
    for name in names:
        seen[name] = seen.get(name, 0) + 1
    for name, count in sorted(seen.items()):
        if count > 1:
            problems.append(f"duplicate asset name {name!r} appears {count} times")
    for name in sorted(set(seen) - required):
        problems.append(f"unexpected asset name {name!r}")
    for name in sorted(required - set(seen)):
        problems.append(f"missing asset {name!r}")
    return problems


def release_problems(release: Mapping[str, object], tag: str) -> list[str]:
    """Validate that a release is a published, non-prerelease, matching match."""
    problems: list[str] = []
    if release.get("draft"):
        problems.append("release is still a draft")
    if release.get("prerelease"):
        problems.append("release is marked prerelease")
    if release.get("tag_name") != tag:
        problems.append(
            f"release tag_name {release.get('tag_name')!r} does not match {tag!r}"
        )
    try:
        names = release_asset_names(release)
    except TapContractError as error:
        problems.append(str(error))
        return problems
    problems.extend(check_asset_name_set(names, expected_asset_names(tag)))
    return problems


def parse_checksum_manifest(
    manifest_text: str, expected_archives: Iterable[str] = ARCHIVE_NAMES
) -> dict[str, str]:
    """Parse a SHA256SUMS manifest into name -> digest.

    Args:
        manifest_text: text of the manifest; one "<digest>  <name>" per line.
        expected_archives: the archive names the manifest must cover exactly,
            spelled out from the tag-derived contract (four for v0.1.0, five
            for v0.1.1 and later).

    Returns:
        Mapping from archive name to lowercase digest.

    Raises:
        TapContractError: on malformed lines, duplicate entries, malformed
            digests, unexpected names, missing names, or a wrong count.
    """
    expected = tuple(expected_archives)
    entries: dict[str, str] = {}
    for line_number, raw_line in enumerate(manifest_text.splitlines(), start=1):
        line = raw_line.rstrip("\r")
        if not line.strip():
            continue
        digest, separator, name = line.partition("  ")
        digest = digest.strip()
        name = name.strip()
        if not separator or not digest or not name:
            raise TapContractError(
                f"manifest line {line_number} is malformed: expected '<digest>  <name>'"
            )
        if not _SHA256_PATTERN.match(digest):
            raise TapContractError(
                f"manifest line {line_number} has a malformed SHA-256 digest"
            )
        if name in entries:
            raise TapContractError(
                f"manifest line {line_number} duplicates entry {name!r}"
            )
        entries[name] = digest
    unexpected = sorted(set(entries) - set(expected))
    missing = sorted(set(expected) - set(entries))
    if unexpected:
        raise TapContractError(f"manifest has unexpected entries: {unexpected}")
    if missing:
        raise TapContractError(f"manifest is missing entries: {missing}")
    if len(entries) != len(expected):
        raise TapContractError(
            f"manifest must contain exactly {len(expected)} entries"
        )
    return entries


def validate_checksums(
    manifest: Mapping[str, str], payloads: Mapping[str, bytes]
) -> list[str]:
    """Compare recorded digests against actual bytes; report any divergence."""
    problems: list[str] = []
    for name in sorted(manifest):
        payload = payloads.get(name)
        if payload is None:
            problems.append(f"no bytes available to verify {name!r}")
            continue
        actual = sha256_hex(payload)
        if actual != manifest[name]:
            problems.append(
                f"checksum mismatch for {name!r}: manifest {manifest[name]}, actual {actual}"
            )
    for name in sorted(set(payloads) - set(manifest)):
        problems.append(f"bytes present for {name!r} but manifest has no entry")
    return problems


def verify_asset_payloads(
    manifest: Mapping[str, str], payloads: Mapping[str, bytes]
) -> list[str]:
    """Validate archive payloads, ignoring the manifest's own bytes."""
    archive_payloads = {
        name: data for name, data in payloads.items() if name != MANIFEST_NAME
    }
    return validate_checksums(manifest, archive_payloads)


@dataclass(frozen=True)
class ArchiveMember:
    """One member of a release archive, reduced to contract-relevant facts."""

    name: str
    kind: str  # "file", "dir", "symlink", "hardlink", or "other"
    executable: bool
    size: int


def _member_kind(member: tarfile.TarInfo) -> str:
    if member.isreg():
        return "file"
    if member.isdir():
        return "dir"
    if member.issym():
        return "symlink"
    if member.islnk():
        return "hardlink"
    return "other"


def inspect_archive(data: bytes) -> list[ArchiveMember]:
    """Read archive bytes and describe members without extracting anything.

    The updater never extracts or executes downloaded archives; inspection
    is metadata-only over in-memory bytes.

    Raises:
        TapContractError: when the bytes are not a readable gzip tar.
    """
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
            return [
                ArchiveMember(
                    name=member.name,
                    kind=_member_kind(member),
                    executable=bool(member.mode & 0o111),
                    size=member.size,
                )
                for member in archive.getmembers()
            ]
    except (tarfile.TarError, OSError, EOFError) as error:
        raise TapContractError(f"unreadable archive: {error}") from error


def validate_archive(data: bytes) -> list[str]:
    """Require exactly one regular executable root member named dattobcdr-mcp."""
    problems: list[str] = []
    try:
        members = inspect_archive(data)
    except TapContractError as error:
        return [str(error)]
    if len(members) != 1:
        names = [member.name for member in members]
        problems.append(
            f"archive must contain exactly 1 member, found {len(members)}: {names}"
        )
        return problems
    member = members[0]
    if member.name != BINARY_NAME:
        problems.append(
            f"archive member must be named {BINARY_NAME!r} at the root, "
            f"found {member.name!r}"
        )
    if member.kind != "file":
        problems.append(f"archive member must be a regular file, found {member.kind}")
    if not member.executable:
        problems.append("archive member must be executable")
    if member.size <= 0:
        problems.append("archive member must not be empty")
    return problems


@dataclass(frozen=True)
class ZipMember:
    """One member of a release ZIP archive, reduced to contract facts."""

    name: str
    kind: str  # "file", "dir", "symlink", or "other"
    size: int


def _zip_member_kind(info: zipfile.ZipInfo) -> str:
    if info.is_dir() or info.external_attr & 0x10:
        return "dir"
    file_type = (info.external_attr >> 16) & _ZIP_FILE_TYPE_MASK
    if file_type == _ZIP_SYMLINK_FILE_TYPE:
        return "symlink"
    if file_type not in (0, _ZIP_REGULAR_FILE_TYPE):
        # Anything else encoded in the high bits (device, FIFO, socket) is
        # not a plain file and must never pass as the packaged binary.
        return "other"
    return "file"


def inspect_zip_archive(data: bytes) -> list[ZipMember]:
    """Read ZIP archive bytes and describe members without extracting.

    The updater never extracts or executes downloaded archives; inspection
    and the bounded read below operate over in-memory bytes only.

    Raises:
        TapContractError: when the bytes are not a readable ZIP archive.
    """
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            return [
                ZipMember(
                    name=info.filename,
                    kind=_zip_member_kind(info),
                    size=info.file_size,
                )
                for info in archive.infolist()
            ]
    except (zipfile.BadZipFile, OSError, EOFError) as error:
        raise TapContractError(f"unreadable archive: {error}") from error


def _read_zip_member_bounded(data: bytes, info: zipfile.ZipInfo) -> bytes:
    """Read and validate a member without trusting central size limits.

    Args:
        data: complete ZIP archive bytes.
        info: member metadata parsed from the central directory.

    Raises:
        TapContractError: when the local header, compressed span, payload
            length, terminal block, CRC, or size bound is invalid.
    """
    header_offset = info.header_offset
    if header_offset < 0 or header_offset + 30 > len(data):
        raise TapContractError(
            f"zip member {info.filename!r} has a short local header"
        )
    header = data[header_offset : header_offset + 30]
    if header[:4] != b"PK\x03\x04":
        raise TapContractError(
            f"zip member {info.filename!r} has an invalid local header"
        )
    name_length = int.from_bytes(header[26:28], "little")
    local_name_bytes = data[header_offset + 30 : header_offset + 30 + name_length]
    try:
        local_name = local_name_bytes.decode("utf-8")
    except UnicodeDecodeError as error:
        raise TapContractError(
            f"local ZIP filename {local_name_bytes!r} is not valid UTF-8; "
            f"central-directory filename is {info.orig_filename!r}"
        ) from error
    if local_name_bytes != info.orig_filename.encode("utf-8"):
        raise TapContractError(
            f"local ZIP filename {local_name!r} does not match central-directory "
            f"filename {info.orig_filename!r}"
        )
    extra_length = int.from_bytes(header[28:30], "little")
    data_offset = header_offset + 30 + name_length + extra_length
    data_end = data_offset + info.compress_size
    if data_offset > len(data) or data_end > len(data):
        raise TapContractError(
            f"zip member {info.filename!r} has a short compressed span"
        )
    span = data[data_offset:data_end]

    if info.compress_type == zipfile.ZIP_STORED:
        payload = span
    else:
        decompressor = zlib.decompressobj(wbits=-15)
        chunks: list[bytes] = []
        total = 0
        for offset in range(0, len(span), 64 * 1024):
            pending = span[offset : offset + 64 * 1024]
            while pending:
                chunk = decompressor.decompress(
                    pending, max_length=ZIP_MEMBER_LIMIT_BYTES - total + 1
                )
                total += len(chunk)
                if total > ZIP_MEMBER_LIMIT_BYTES:
                    raise TapContractError(
                        f"zip member {info.filename!r} expands beyond the "
                        f"{ZIP_MEMBER_LIMIT_BYTES}-byte bound"
                    )
                chunks.append(chunk)
                pending = decompressor.unconsumed_tail
        while not decompressor.eof:
            chunk = decompressor.decompress(
                b"", max_length=ZIP_MEMBER_LIMIT_BYTES - total + 1
            )
            if not chunk:
                break
            total += len(chunk)
            if total > ZIP_MEMBER_LIMIT_BYTES:
                raise TapContractError(
                    f"zip member {info.filename!r} expands beyond the "
                    f"{ZIP_MEMBER_LIMIT_BYTES}-byte bound"
                )
            chunks.append(chunk)
        if not decompressor.eof:
            raise TapContractError(
                f"zip member {info.filename!r} lacks a terminal block"
            )
        if decompressor.unused_data:
            raise TapContractError(
                f"zip member {info.filename!r} has data after its deflate stream"
            )
        payload = b"".join(chunks)

    if len(payload) != info.file_size:
        raise TapContractError(
            f"zip member {info.filename!r} size mismatch: declared {info.file_size}, "
            f"actual {len(payload)}"
        )
    if len(payload) > ZIP_MEMBER_LIMIT_BYTES:
        raise TapContractError(
            f"zip member {info.filename!r} expands beyond the "
            f"{ZIP_MEMBER_LIMIT_BYTES}-byte bound"
        )
    if zlib.crc32(payload) & 0xFFFFFFFF != info.CRC:
        raise TapContractError(f"zip member {info.filename!r} has a CRC mismatch")
    return payload


def validate_zip_archive(data: bytes) -> list[str]:
    """Validate that a ZIP archive holds exactly one root dattobcdr-mcp.exe.

    The Windows release contract is exactly one member named
    dattobcdr-mcp.exe at the archive root with nonempty readable bytes.
    Windows archives carry no Unix executable bit, so external attributes
    are accepted in any Windows-style form; directories, symlinks, special
    entries, extra members, encryption, and unsupported compression methods
    are all rejected. The member is read back in bounded chunks so declared
    and actual sizes and the stored CRC are validated, not just metadata.

    Args:
        data: full archive bytes.

    Returns:
        Problems; empty when the archive satisfies the contract.
    """
    problems: list[str] = []
    try:
        members = inspect_zip_archive(data)
    except TapContractError as error:
        return [str(error)]
    if len(members) != 1:
        names = [member.name for member in members]
        problems.append(
            f"archive must contain exactly 1 member, found {len(members)}: {names}"
        )
        return problems
    member = members[0]
    if member.name != WINDOWS_BINARY_NAME:
        problems.append(
            f"archive member must be named {WINDOWS_BINARY_NAME!r} at the root, "
            f"found {member.name!r}"
        )
    if member.kind != "file":
        problems.append(f"archive member must be a regular file, found {member.kind}")
    if member.size <= 0:
        problems.append("archive member must not be empty")
    if member.size > ZIP_MEMBER_LIMIT_BYTES:
        problems.append(
            f"archive member declares {member.size} bytes, above the "
            f"{ZIP_MEMBER_LIMIT_BYTES}-byte bound"
        )
    if problems:
        return problems
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            info = archive.getinfo(member.name)
            if info.flag_bits & 0x1:
                problems.append(f"zip member {member.name!r} is encrypted")
                return problems
            if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                problems.append(
                    f"zip member {member.name!r} uses unsupported compression "
                    f"method {info.compress_type}"
                )
                return problems
            _read_zip_member_bounded(data, info)
    except TapContractError as error:
        problems.append(str(error))
    except (
        zipfile.BadZipFile,
        NotImplementedError,
        OSError,
        EOFError,
        zlib.error,
    ) as error:
        problems.append(f"unreadable archive: {error}")
    return problems


def validate_release_archive(name: str, data: bytes) -> list[str]:
    """Validate one release archive against its known format contract.

    Dispatch is by the expected archive name, never by an attacker-supplied
    suffix: the four Unix archives are gzip tars, the Windows archive is a
    ZIP, and any other name is rejected outright.
    """
    if name == WINDOWS_ARCHIVE_NAME:
        return validate_zip_archive(data)
    if name in ARCHIVE_NAMES:
        return validate_archive(data)
    return [f"unknown release archive name {name!r}"]


def archive_download_url(tag: str, archive_name: str) -> str:
    """Return the fixed release-download URL for one archive."""
    return f"https://github.com/{ENROLLED_SOURCE}/releases/download/{tag}/{archive_name}"


@dataclass(frozen=True)
class ReleaseBundle:
    """A fully verified release: tag plus per-target archive digests."""

    tag: str
    version: str
    target_digests: Mapping[str, str]

    def digest_for(self, target: str) -> str:
        """Return the verified digest for one target triple.

        Raises:
            TapContractError: when the target is not part of the contract.
        """
        digest = self.target_digests.get(target)
        if digest is None:
            raise TapContractError(f"release bundle is missing target {target!r}")
        return digest


def bundle_from_payloads(tag: str, payloads: Mapping[str, bytes]) -> ReleaseBundle:
    """Build a release bundle from already-validated archive bytes.

    Args:
        tag: the release tag (canonical).
        payloads: asset name -> verified bytes, including the manifest.

    Returns:
        A ReleaseBundle with digests computed from the actual bytes.

    Raises:
        TapContractError: when any expected archive is missing.
    """
    digests: dict[str, str] = {}
    for target, archive_name in zip(TARGETS, ARCHIVE_NAMES, strict=True):
        payload = payloads.get(archive_name)
        if payload is None:
            raise TapContractError(f"archive {archive_name!r} is missing from payloads")
        digests[target] = sha256_hex(payload)
    return ReleaseBundle(tag=tag, version=tag_version(tag), target_digests=digests)


def _target_block(target: str, condition: str, bundle: ReleaseBundle) -> str:
    base = archive_download_url(bundle.tag, f"{FORMULA_NAME}-{target}.tar.gz")
    return (
        f"    {condition}\n"
        f'      url "{base}"\n'
        f'      sha256 "{bundle.digest_for(target)}"\n'
        f"    end"
    )


def formula_source(bundle: ReleaseBundle) -> str:
    """Render the formula Ruby source for a verified release.

    The rendering is deterministic: identical inputs always produce
    byte-identical formulas, which the updater uses to detect no-op
    replays and same-version divergence.
    """
    class_name = "".join(part.capitalize() for part in FORMULA_NAME.split("-"))
    lines = [
        "# frozen_string_literal: true",
        "",
        f"# {FORMULA_NAME} formula maintained by the {TAP_REPOSITORY} tap.",
        "# Generated by scripts/update_formula.py from the verified upstream",
        "# release; do not edit by hand, the next verified release overwrites it.",
        f"class {class_name} < Formula",
        '  desc "Read-only MCP server for inspecting Datto BCDR appliances"',
        f'  homepage "https://github.com/{ENROLLED_SOURCE}"',
        f'  version "{bundle.version}"',
        '  license any_of: ["MIT", "Apache-2.0"]',
        "",
        "  on_macos do",
        _target_block("aarch64-apple-darwin", "on_arm do", bundle),
        _target_block("x86_64-apple-darwin", "on_intel do", bundle),
        "  end",
        "",
        "  on_linux do",
        _target_block("aarch64-unknown-linux-gnu", "on_arm do", bundle),
        _target_block("x86_64-unknown-linux-gnu", "on_intel do", bundle),
        "  end",
        "",
        "  def install",
        f'    bin.install "{BINARY_NAME}"',
        "  end",
        "",
        "  test do",
        f'    binary = bin/"{BINARY_NAME}"',
        '    assert_match version.to_s, shell_output("#{binary} --version")',
        '    system binary, "--help"',
        "  end",
        "end",
        "",
    ]
    return "\n".join(lines)


def parse_formula_version(formula_text: str) -> str | None:
    """Extract the version from rendered formula text, or None when absent."""
    match = re.search(r'(?m)^  version "([^"]+)"$', formula_text)
    return match.group(1) if match else None


def update_decision(formula_text: str | None, bundle: ReleaseBundle) -> str:
    """Decide what the updater should do with a verified release.

    Args:
        formula_text: current formula text, or None when the tap has no
            formula yet (bootstrap).

    Returns:
        "create" for the first formula, "update" for a strictly newer
        version, "noop" when the formula already matches the release
        exactly, and "reject" for downgrades, same-version divergence, or
        a malformed existing formula. Rejecting never mutates the tap.

    Raises:
        TapContractError: when the bundle version is not comparable.
    """
    if formula_text is None:
        return "create"
    current = parse_formula_version(formula_text)
    if current is None:
        return "reject"
    if version_key(bundle.version) > version_key(current):
        return "update"
    if version_key(bundle.version) < version_key(current):
        return "reject"
    if formula_source(bundle) == formula_text:
        return "noop"
    return "reject"
