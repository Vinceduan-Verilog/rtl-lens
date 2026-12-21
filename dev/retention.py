"""Keep two verified RTL Lens distributions in one local publication folder."""

import hashlib
import os
import re
import stat
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile

_NUMBER = r"(?:0|[1-9][0-9]*)"
_VERSION = rf"{_NUMBER}\.{_NUMBER}\.{_NUMBER}"
_NAME = re.compile(
    rf"(?:rtl-lens-({_VERSION})-offline\.zip|rtl_lens-({_VERSION})-py3-none-any\.whl)"
    r"(\.sha256)?"
)
_REPARSE = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


def _link(info):
    return stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & _REPARSE


def _directory(folder, create=False):
    # Check components before traversing them. A resolved path would hide links.
    for part in (*reversed(folder.parents), folder):
        try:
            info = part.lstat()
        except FileNotFoundError:
            if not create:
                raise
            part.mkdir()
            info = part.lstat()
        if _link(info) or not stat.S_ISDIR(info.st_mode):
            raise ValueError("Use an ordinary publication directory: " + str(part))
    return info


def prepare_directory(folder):
    """Create missing components only below a verified ordinary parent."""
    folder = Path(folder).absolute()
    _directory(folder, create=True)
    return folder


def _regular(info):
    return not _link(info) and stat.S_ISREG(info.st_mode) and info.st_nlink == 1


def _inventory(folder, version):
    current = tuple(map(int, version.split(".")))
    files = {}
    versions = {}
    releases = {}
    for entry in folder.iterdir():
        match = _NAME.fullmatch(entry.name)
        if not match:
            continue
        info = entry.lstat()
        if not _regular(info):
            continue
        text = match[1] or match[2]
        number = tuple(map(int, text.split(".")))
        if number > current:
            if not match[3]:
                raise ValueError("Refuse downgrade from " + text)
            continue
        files[entry.name] = info
        versions[entry.name] = number
        if not match[3]:
            releases[number] = text
    return files, versions, releases, current


def _same(expected, actual):
    if (
        not os.path.samestat(expected, actual)
        or (expected.st_size, expected.st_mtime_ns, expected.st_nlink)
        != (actual.st_size, actual.st_mtime_ns, actual.st_nlink)
        or _link(actual)
    ):
        raise ValueError("Publication changed during retention check")


def _verify(folder, files, name, *, snapshot=False):
    side = name + ".sha256"
    if name not in files or side not in files or files[side].st_size > 512:
        raise ValueError("Missing package or invalid checksum file: " + name)
    digest = hashlib.sha256()
    with (folder / name).open("rb") as f:
        _same(files[name], os.fstat(f.fileno()))
        # Only stage the two new artifacts in memory. Pruning continues to
        # stream existing packages without keeping them resident.
        data = f
        if snapshot:
            payload = f.read(files[name].st_size + 1)
            _same(files[name], os.fstat(f.fileno()))
            if len(payload) != files[name].st_size:
                raise ValueError(f"Incomplete staged artifact {name}")
            data = BytesIO(payload)
        for block in iter(lambda: data.read(1024 * 1024), b""):
            digest.update(block)
        with (folder / side).open("rb") as check:
            _same(files[side], os.fstat(check.fileno()))
            expected = f"{digest.hexdigest()}  {name}".encode("ascii")
            checksum = check.read(513)
            _same(files[side], os.fstat(check.fileno()))
            if len(checksum) != files[side].st_size or checksum.rstrip(b"\r\n") != expected:
                raise ValueError("Checksum mismatch: " + name)
        try:
            with ZipFile(data) as package:
                if not package.namelist() or package.testzip() is not None:
                    raise ValueError("Damaged distribution: " + name)
        except BadZipFile as e:
            raise ValueError("Invalid archive: " + name) from e
    if snapshot:
        return {name: payload, side: checksum}


def publish(staged, folder, version):
    """Copy verified release artifacts, refusing collisions. No pruning on failed copies."""
    if not re.fullmatch(_VERSION, version):
        raise ValueError("Expected x.y.z")
    names = [f"rtl-lens-{version}-offline.zip", f"rtl_lens-{version}-py3-none-any.whl"]
    artifacts = [name + ext for name in names for ext in ("", ".sha256")]
    staged = Path(staged).absolute()
    _directory(staged)
    try:
        files = {name: (staged / name).lstat() for name in artifacts}
    except FileNotFoundError as exc:
        raise ValueError(f"Missing staged artifact {exc.filename}") from exc
    if not all(_regular(info) for info in files.values()):
        raise ValueError("Use ordinary staged files")
    verified = {}
    for name in names:
        verified.update(_verify(staged, files, name, snapshot=True))
    folder = prepare_directory(folder)
    _inventory(folder, version)
    missing = []
    for name in artifacts:
        path = folder / name
        try:
            info = path.lstat()
        except FileNotFoundError:
            missing.append(name)
            continue
        if not _regular(info):
            raise ValueError("Refuse non-regular artifact: " + name)
        if info.st_size != len(verified[name]) or path.read_bytes() != verified[name]:
            raise ValueError("Conflicting artifact: " + name)
    if missing:
        with TemporaryDirectory(dir=folder) as tmp:
            # Finish all writes before exposing any file under its release name.
            for name in missing:
                data = verified[name]
                ready = Path(tmp) / name
                if ready.write_bytes(data) != len(data) or ready.read_bytes() != data:
                    raise OSError("Incomplete publication write: " + name)
            installed = []
            for name in missing:
                ready = Path(tmp) / name
                # Both operations fail if the destination appeared after preflight.
                try:
                    if os.name == "nt":
                        ready.rename(folder / name)
                    else:
                        os.link(ready, folder / name)
                    installed.append(name)
                    if os.name != "nt":
                        ready.unlink()
                except OSError as exc:
                    done = "Added " + ", ".join(installed) if installed else "Added no files"
                    raise OSError(
                        f"Publication failed at {name} ({exc}). {done}. "
                        "No pruning. Check the destination and retry."
                    ) from exc
    return prune(folder, version)


def prune(folder, version):
    """Remove only older regular release files after checking two generations.

    A checksum alone is not a release. A newer publication is never a target.
    The caller must serialize publishers in this directory.
    """
    if not re.fullmatch(_VERSION, version):
        raise ValueError("Expected x.y.z")
    folder = Path(folder).absolute()
    identity = _directory(folder)
    files, versions, releases, current = _inventory(folder, version)
    _verify(folder, files, f"rtl-lens-{version}-offline.zip")
    _verify(folder, files, f"rtl_lens-{version}-py3-none-any.whl")
    previous = max((v for v in releases if v < current), default=None)
    if previous is None:
        return []
    prior = releases[previous]
    _verify(folder, files, f"rtl-lens-{prior}-offline.zip")
    wheel = f"rtl_lens-{prior}-py3-none-any.whl"
    if wheel in files or wheel + ".sha256" in files:
        _verify(folder, files, wheel)

    victims = sorted(name for name, v in versions.items() if v not in (current, previous))
    if not os.path.samestat(identity, _directory(folder)):
        raise ValueError("Publication directory changed")
    for name, info in files.items():
        _same(info, (folder / name).lstat())
    for name in victims:
        path = folder / name
        _same(files[name], path.lstat())
        path.unlink()
    return victims
