# SPDX-License-Identifier: Apache-2.0
# Copyright © 2026 Norvitex OÜ (AltaStor.com)

"""The backups of a file-backup job as chains: their names, what each builds on, and which files a chain holds.

A full backup is stored as <job ID>_<time>. An incremental or differential names the backup it builds on by that
backup's time: <job ID>_<time>_inc_<parent time> holds what changed since the newest backup before it,
<job ID>_<time>_diff_<parent time> what changed since the last full. So a repository's listing alone says what belongs
together.

Beside each backup of a job that is not in full mode lies its index: every file and folder the machine had at that
backup with size and time, from which the agent tells what changed since. The archive of an incremental or differential
holds the new and changed files, every folder, and as its last member CHANGES_MEMBER, one line for each entry that is
gone (R) and each file whose copy is not whole (I). A backup without its index is still restored; the next run after it
is a full one.
"""

from __future__ import annotations

import gzip
import hashlib
import re
import tarfile
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

FULL = "full"
INCREMENTAL = "incremental"
DIFFERENTIAL = "differential"
KINDS = {"inc": INCREMENTAL, "diff": DIFFERENTIAL}
MARKS = {kind: mark for mark, kind in KINDS.items()}

OBJECT_NAME = re.compile(
    r"^(?P<job>[0-9a-f-]{36})_(?P<time>\d{8}T\d{6}Z)(?:_(?P<kind>inc|diff)_(?P<parent>\d{8}T\d{6}Z))?$"
)
INDEX_SUFFIX = ".index"
CHANGES_MEMBER = ".abr-changes"
CHANGES_MAX_BYTES = 1 << 30
# The time of a file whose copy is not whole: it never equals the machine's, so the next backup takes the file again
INCOMPLETE = "?"


@dataclass(frozen=True)
class Name:
    text: str
    job_id: str
    time: str
    kind: str
    parent_time: str | None


def parse(text: str) -> Name | None:
    match = OBJECT_NAME.match(text)
    if not match:
        return None
    mark = match.group("kind")
    return Name(text, match.group("job"), match.group("time"), KINDS[mark] if mark else FULL, match.group("parent"))


def compose(job_id: str, time: str, kind: str, parent: str | None) -> str:
    """The name of a backup taken at time; parent is the name of the backup it builds on."""
    base = parse(parent) if parent and kind != FULL else None
    return f"{job_id}_{time}" + (f"_{MARKS[kind]}_{base.time}" if base else "")


def layers(name: str, names: Iterable[str]) -> list[str] | None:
    """The backups a restore of name reads, its full first and itself last; None when one of them is gone."""
    by_time = {(entry.job_id, entry.time): entry for entry in map(parse, names) if entry is not None}
    current = parse(name)
    found: list[str] = []
    while current is not None:
        if current.text in found:
            return None
        found.append(current.text)
        if current.kind == FULL:
            return found[::-1]
        current = by_time.get((current.job_id, str(current.parent_time)))
    return None


def kept(names: list[str], keep: int) -> set[str]:
    """The newest keep of names (newest first) and every backup these build on."""
    found = set(names[:keep])
    for name in names[:keep]:
        found.update(layers(name, names) or ())
    return found


# ---- the index -------------------------------------------------------------------------------------------------


def member_name(info: tarfile.TarInfo) -> str:
    return "/".join(part for part in info.name.split("/") if part not in ("", ".", ".."))


def read_changes(tar: tarfile.TarFile, info: tarfile.TarInfo) -> tuple[list[str], list[str]]:
    """The entries that are gone and the files whose copy is not whole, as the archive's last member names them."""
    if info.size > CHANGES_MAX_BYTES:
        raise tarfile.TarError(f"{CHANGES_MEMBER} is larger than any list of changes")
    stream = tar.extractfile(info)
    removed: list[str] = []
    incomplete: list[str] = []
    for line in (stream.read() if stream is not None else b"").decode("utf-8", "surrogateescape").split("\n"):
        mark, _, name = line.partition("\t")
        if name and mark == "R":
            removed.append(name)
        elif name and mark == "I":
            incomplete.append(name)
    return removed, incomplete


def build_index(archive: Path, base: dict[str, str] | None) -> dict[str, str]:
    """What the machine held at this backup: the base's index with the archive's changes, or the archive alone for a
    full one. Each name with "f<tab>size<tab>time", or "d<tab><tab>" for a folder."""
    fresh: dict[str, str] = {}
    removed: list[str] = []
    incomplete: list[str] = []
    with tarfile.open(archive, mode="r:", encoding="utf-8", errors="surrogateescape") as tar:
        for info in tar:
            tar.members = []  # not kept: an archive holds millions of them
            name = member_name(info)
            if info.name == CHANGES_MEMBER:
                removed, incomplete = read_changes(tar, info)
            elif not name or "\n" in name or "\t" in name:
                continue
            elif info.isdir():
                fresh[name] = "d\t\t"
            elif info.isreg():
                fresh[name] = f"f\t{info.size}\t{info.pax_headers.get('mtime') or int(info.mtime)}"
    index = dict(base or {})
    for name in removed:
        index.pop(name, None)
    index.update(fresh)
    for name in incomplete:
        if index.get(name, "").startswith("f"):
            index[name] = f"f\t0\t{INCOMPLETE}"
    return index


def write_index(index: dict[str, str], target: Path) -> None:
    with gzip.open(target, "wb", compresslevel=6) as out:
        for name in sorted(index):
            out.write(f"{index[name]}\t{name}\n".encode("utf-8", "surrogateescape"))


def read_plain_index(source: Path) -> dict[str, str]:
    """An index as unpack_index left it."""
    index: dict[str, str] = {}
    with source.open("rb") as lines:
        for line in lines:
            kind, size, time, name = line.decode("utf-8", "surrogateescape").rstrip("\n").split("\t", 3)
            index[name] = f"{kind}\t{size}\t{time}"
    return index


def unpack_index(source: Path, target: Path) -> tuple[int, str]:
    """The index as the agent reads it: uncompressed in target. Answers its size and SHA-256."""
    digest = hashlib.sha256()
    size = 0
    with gzip.open(source, "rb") as packed, target.open("wb") as out:
        while block := packed.read(1 << 20):
            out.write(block)
            digest.update(block)
            size += len(block)
    return size, digest.hexdigest()
