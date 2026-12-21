# SPDX-License-Identifier: Apache-2.0
# Copyright © 2026 Norvitex OÜ (AltaStor.com)

"""A Windows machine's file backup opened for file-level restore.

The archive the agent sent is a pax tar whose members are named after the machine's paths, the drive letter first:
C/Users/a.txt is C:\\Users\\a.txt. An incremental or differential is read with the backups it builds on, each laid over the
ones before it (chain.py). ArchiveWorker reads their members once and answers what an FLR worker answers
(flr_worker.FlrWorker): the drives as volumes, folder pages, entries, searches, selection sizes and archives of a
selection. A session of such a point needs neither nbdkit nor libguestfs, and opens as fast as its archive is read.
"""

from __future__ import annotations

import collections
import contextlib
import posixpath
import tarfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping

from python.srv.flr.worker import (
    FIND_RESULTS,
    FIND_RESULTS_MAX,
    FIND_SECONDS,
    FIND_SECONDS_MAX,
    PAGE_LIMIT,
    READ_BLOCK,
    SELECTION_MAX,
    SIZE_SECONDS,
    SIZE_SECONDS_MAX,
    ArchiveTally,
    TarWriter,
    ZipWriter,
    name_matcher,
    normalize,
    sort_key,
)
from python.srv.services.flr_worker import FlrWorkerError

from . import chain
from .points import FilePoint, archive_files


@dataclass
class Node:
    name: str
    folder: bool
    info: tarfile.TarInfo | None = None
    # The archive that holds the file: the full's, or that of a later backup that changed it
    tar: tarfile.TarFile | None = None
    children: dict[str, Node] = field(default_factory=dict)
    _sorted: list[str] | None = None

    def names(self) -> list[str]:
        if self._sorted is None:
            self._sorted = sorted(self.children, key=sort_key)
        return self._sorted

    @property
    def size(self) -> int:
        return int(self.info.size) if self.info is not None and not self.folder else 0

    @property
    def mtime(self) -> float:
        if self.info is None:
            return 0.0
        exact = self.info.pax_headers.get("mtime")
        with contextlib.suppress(TypeError, ValueError):
            if exact:
                return float(exact)
        return float(self.info.mtime)


def _summary(node: Node) -> dict[str, Any]:
    mtime_ns = int(node.mtime * 1_000_000_000)
    return {
        "name": node.name,
        "type": "folder" if node.folder else "file",
        "size": node.size,
        "mode": (node.info.mode & 0o7777) if node.info is not None else 0o755,
        "uid": 0,
        "gid": 0,
        "mtime_ns": mtime_ns,
        "atime_ns": mtime_ns,
        "ctime_ns": mtime_ns,
    }


def _bounded(value: Any, default: int, maximum: int, name: str) -> int:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise FlrWorkerError("bad_request", f"{name} is a whole number from 1")
    return min(value, maximum)


class _Sink:
    """What TarWriter and ZipWriter write to: the caller's sink, counted."""

    def __init__(self, sink: Callable[[bytes], Any]) -> None:
        self.sink = sink
        self.written = 0

    def write(self, data: bytes) -> int:
        if data:
            self.sink(bytes(data))
            self.written += len(data)
        return len(data)

    def tell(self) -> int:
        return self.written

    def flush(self) -> None:
        pass


class ArchiveWorker:
    """The FLR worker of a file-backup point: its archive read once, answered from memory and the file."""

    def __init__(self, point: FilePoint) -> None:
        self.point = point
        self._stack = contextlib.ExitStack()
        self._lock = threading.Lock()
        self.volumes_found: dict[str, Node] = {}
        self.alive = True
        self.end_message: str | None = None

    # ---- opening and closing ---------------------------------------------------------------------------------

    @classmethod
    def open(cls, point: FilePoint) -> ArchiveWorker:
        worker = cls(point)
        try:
            for path in worker._stack.enter_context(archive_files(point)):
                worker._index(path)
        except BaseException:
            worker.close()
            raise
        return worker

    def _index(self, path: Path) -> None:
        """Lay an archive over what the ones before it hold: take out what it says is gone, then put in its own."""
        try:
            tar = self._stack.enter_context(
                tarfile.open(path, mode="r:", encoding="utf-8", errors="surrogateescape")
            )
            members = tar.getmembers()
            changes = next((info for info in members if info.name == chain.CHANGES_MEMBER), None)
            removed = chain.read_changes(tar, changes)[0] if changes is not None else []
        except (tarfile.TarError, OSError) as exc:
            raise FlrWorkerError("io_error", f"The archive {path.name} cannot be read: {exc}") from None
        # The deepest first: a folder goes when nothing is left in it
        for name in sorted(removed, key=lambda name: name.count("/"), reverse=True):
            self._take_out(name)
        for info in members:
            parts = [part for part in info.name.split("/") if part not in ("", ".", "..")]
            if not parts or info is changes or not (info.isdir() or info.isreg()):
                continue
            volume = self.volumes_found.setdefault(parts[0], Node(parts[0], True))
            if len(parts) == 1:
                volume.info = info
                continue
            node = volume
            for part in parts[1:-1]:
                node = node.children.setdefault(part, Node(part, True))
                node.folder = True
            leaf = node.children.setdefault(parts[-1], Node(parts[-1], info.isdir()))
            leaf.info, leaf.tar, leaf.folder = info, tar, info.isdir()
            if not leaf.folder:
                leaf.children.clear()

    def _take_out(self, name: str) -> None:
        parts = [part for part in name.split("/") if part]
        node = self.volumes_found.get(parts[0]) if len(parts) > 1 else None
        for part in parts[1:-1]:
            node = node.children.get(part) if node is not None else None
        if node is None:
            return
        gone = node.children.get(parts[-1])
        if gone is not None and not gone.children:
            del node.children[parts[-1]]

    def close(self, timeout: float = 0) -> None:
        self.alive = False
        self._stack.close()

    def kill(self) -> None:
        self.close()

    def log_tail(self, limit: int = 4000) -> str:
        return ""

    # ---- what the session shows ------------------------------------------------------------------------------

    def _volume_view(self, volume_id: str, root: Node) -> dict[str, Any]:
        used = 0
        waiting = [root]
        while waiting:
            node = waiting.pop()
            used += node.size
            waiting.extend(node.children.values())
        drive = volume_id.upper() if len(volume_id) == 1 and volume_id.isalpha() else ""
        found = {
            "id": volume_id,
            "device": f"{drive}:" if drive else volume_id,
            "type": "ntfs" if drive else None,
            "label": "",
            "size": None,
            "used": used,
            "state": "mounted",
        }
        if drive:
            found["drive"] = drive
        return found

    def opened(self) -> dict[str, Any]:
        """What FlrWorker.open answers: the operating system and the volumes found."""
        return {
            "kvm": None,
            "os": [{"id": "windows", "type": "windows", "product": None, "hostname": self.point.agent_name}],
            "volumes": [self._volume_view(key, node) for key, node in sorted(self.volumes_found.items())],
        }

    def volumes(self) -> dict[str, Any]:
        return {"volumes": self.opened()["volumes"]}

    def _volume(self, volume: Any) -> Node:
        root = self.volumes_found.get(str(volume or ""))
        if root is None:
            raise FlrWorkerError("unknown_volume", f"Volume {volume} is not in this backup")
        return root

    def _node(self, volume: Any, path: Any) -> tuple[Node, str]:
        root = self._volume(volume)
        try:
            norm = normalize(path if path is not None else "/")
        except Exception as exc:  # noqa: BLE001 - the worker's bad_request
            raise FlrWorkerError("bad_request", str(getattr(exc, "message", exc))) from None
        node = root
        for part in [part for part in norm.split("/") if part]:
            child = node.children.get(part) if node.folder else None
            if child is None:
                raise FlrWorkerError("not_found", f"{volume}:{norm}: No such file or directory")
            node = child
        return node, norm

    def _folder(self, volume: Any, path: Any) -> tuple[Node, str]:
        node, norm = self._node(volume, path)
        if not node.folder:
            raise FlrWorkerError("not_a_folder", f"{volume}:{norm}: Not a directory")
        return node, norm

    def list(self, volume: str, path: str, *, cursor: str | None = None, limit: int = 1000) -> dict[str, Any]:
        import bisect

        node, norm = self._folder(volume, path)
        limit = _bounded(limit, PAGE_LIMIT, PAGE_LIMIT, "limit")
        names = node.names()
        keys = [sort_key(name) for name in names]
        start = bisect.bisect_right(keys, sort_key(cursor)) if cursor else 0
        page = names[start:start + limit]
        more = start + limit < len(names)
        return {
            "volume": volume,
            "path": norm,
            "total": len(names),
            "entries": [_summary(node.children[name]) for name in page],
            "next_cursor": page[-1] if more and page else None,
        }

    def entry(self, volume: str, path: str) -> dict[str, Any]:
        node, norm = self._node(volume, path)
        details = _summary(node)
        details["name"] = posixpath.basename(norm) or "/"
        details.update(volume=volume, path=norm, nlink=1, inode=None, xattrs=[])
        if node.folder:
            details["entries"] = len(node.children)
        return details

    def find(self, volume: str, path: str, pattern: str, **limits: Any) -> dict[str, Any]:
        node, norm = self._folder(volume, path)
        try:
            matches_name = name_matcher(pattern, bool(limits.get("case_sensitive", False)))
        except Exception as exc:  # noqa: BLE001 - the worker's bad_request
            raise FlrWorkerError("bad_request", str(getattr(exc, "message", exc))) from None
        limit = _bounded(limits.get("limit"), FIND_RESULTS, FIND_RESULTS_MAX, "limit")
        seconds = _bounded(limits.get("seconds"), FIND_SECONDS, FIND_SECONDS_MAX, "seconds")
        started = time.monotonic()
        waiting = collections.deque([(node, norm)])
        matches: list[dict[str, Any]] = []
        folders = 0
        truncated = None
        while waiting:
            if time.monotonic() - started > seconds:
                truncated = "time"
                break
            folder, shown = waiting.popleft()
            folders += 1
            for name in folder.names():
                child = folder.children[name]
                child_path = posixpath.join(shown, name)
                if child.folder:
                    waiting.append((child, child_path))
                if matches_name(name):
                    matches.append({**_summary(child), "path": child_path})
            if len(matches) >= limit:
                truncated = "results" if waiting or len(matches) > limit else None
                matches = matches[:limit]
                break
        return {
            "volume": volume,
            "path": norm,
            "matches": matches,
            "truncated": truncated,
            "folders": folders,
            "unreadable": 0,
            "seconds": round(time.monotonic() - started, 2),
        }

    def _selection(self, items: list[Mapping[str, str]]) -> list[tuple[str, str, Node]]:
        if not isinstance(items, list) or not items:
            raise FlrWorkerError("bad_request", "A selection lists items, each a volume and a path")
        if len(items) > SELECTION_MAX:
            raise FlrWorkerError("bad_request", f"A selection holds at most {SELECTION_MAX} items")
        found = []
        for item in items:
            node, norm = self._node(item.get("volume"), item.get("path", "/"))
            found.append((str(item.get("volume")), norm, node))
        # Without what a selected folder already holds, and without repeats.
        found.sort(key=lambda entry: (entry[0], entry[1]))
        kept: list[tuple[str, str, Node]] = []
        for volume, path, node in found:
            inside = any(
                volume == other and (path == other_path or other_path == "/" or path.startswith(other_path + "/"))
                for other, other_path, _ in kept
            )
            if not inside:
                kept.append((volume, path, node))
        return kept

    def size(self, items: list[Mapping[str, str]], **limits: Any) -> dict[str, Any]:
        started = time.monotonic()
        _bounded(limits.get("seconds"), SIZE_SECONDS, SIZE_SECONDS_MAX, "seconds")
        files = folders = 0
        data = 0
        for _, _, node in self._selection(items):
            waiting = [node]
            while waiting:
                current = waiting.pop()
                if current.folder:
                    folders += 1
                    waiting.extend(current.children.values())
                else:
                    files += 1
                    data += current.size
        return {
            "files": files,
            "folders": folders,
            "links": 0,
            "others": 0,
            "bytes": data,
            "unreadable": 0,
            "complete": True,
            "seconds": round(time.monotonic() - started, 2),
        }

    def walk(self, items: list[Mapping[str, str]]) -> Iterator[tuple[str, Node]]:
        """The selection's entries in the archive's order of names: C/Users, C/Users/a.txt ..., each folder before
        what it holds."""
        for volume, path, node in self._selection(items):
            name = volume if path == "/" else f"{volume}{path}"
            waiting = [(name, node)]
            while waiting:
                current_name, current = waiting.pop()
                yield current_name, current
                if current.folder:
                    waiting.extend(
                        (f"{current_name}/{child}", current.children[child]) for child in reversed(current.names())
                    )

    def _member(self, name: str, node: Node) -> tarfile.TarInfo:
        info = tarfile.TarInfo(name)
        info.mtime = int(node.mtime)
        if node.info is not None and node.info.pax_headers.get("mtime"):
            info.pax_headers["mtime"] = node.info.pax_headers["mtime"]
        if node.folder:
            info.type, info.mode = tarfile.DIRTYPE, 0o755
        else:
            info.type, info.mode, info.size = tarfile.REGTYPE, 0o644, node.size
        return info

    def write(self, writer: Any, items: list[Mapping[str, str]], tally: ArchiveTally) -> None:
        """Writes the selection's members to a TarWriter, a ZipWriter or a plain tarfile.TarFile."""
        for name, node in self.walk(items):
            info = self._member(name, node)
            if node.folder or node.info is None or node.tar is None:
                add = writer.addfile if isinstance(writer, tarfile.TarFile) else writer.add
                add(info, None)
                tally.count(info)
                continue
            with self._lock:
                try:
                    data = node.tar.extractfile(node.info)
                    if isinstance(writer, tarfile.TarFile):
                        writer.addfile(info, data)
                    else:
                        writer.add(info, data)
                except (tarfile.TarError, OSError) as exc:
                    tally.error(name, str(exc))
                    continue
            tally.count(info)

    def archive(
        self,
        items: list[Mapping[str, str]],
        archive_format: str,
        sink: Callable[[bytes], Any],
        *,
        compression: str = "deflate",
        timeout: float | None = None,
    ) -> dict[str, Any]:
        if archive_format not in (TarWriter.format, ZipWriter.format):
            raise FlrWorkerError("bad_request", "An archive is tar.gz or zip")
        if compression not in ("deflate", "store"):
            raise FlrWorkerError("bad_request", "A zip's compression is deflate or store")
        self._selection(items)
        out = _Sink(sink)
        writer: Any = TarWriter(out) if archive_format == TarWriter.format else ZipWriter(out, compression)  # type: ignore[arg-type]
        tally = ArchiveTally()
        self.write(writer, items, tally)
        writer.close()
        return {
            "format": archive_format,
            "files": tally.files,
            "folders": tally.folders,
            "links": tally.links,
            "data_bytes": tally.data_bytes,
            "archive_bytes": out.written,
            "skipped": tally.skipped,
            "skipped_count": tally.skipped_count,
            "errors": tally.errors,
            "error_count": tally.error_count,
        }

    def plain_tar(self, items: list[Mapping[str, str]], target: Path) -> ArchiveTally:
        """The selection as a plain pax tar, with the archive's own names, for the agent to restore."""
        tally = ArchiveTally()
        with tarfile.open(target, mode="w", format=tarfile.PAX_FORMAT, encoding="utf-8") as out:
            out.copybufsize = READ_BLOCK
            self.write(out, items, tally)
        return tally

    def cancel(self) -> dict[str, Any]:
        return {}
