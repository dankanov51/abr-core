# SPDX-License-Identifier: Apache-2.0
# Copyright © 2026 Norvitex OÜ (AltaStor.com)

"""The stored backups of a Windows machine, as restore points of its files.

Every archive a file-backup job keeps in its repository is one point: its ID is files:<repository ID>:<name>, the name
being <set ID>_<time> as the job stored it (job_settings.py: a job has a set ID for each machine), with the backup it builds on for an incremental or differential (chain.py). A point opens in a file-level restore session (browse.py), and its files
go back to the machine through the agent (restores.py).
"""

from __future__ import annotations

import contextlib
import shutil
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from python.srv.core.storage_tool import StorageToolError, file_backup_folder, load_metadata_to_file
from python.srv.services.api_errors import api_error

from . import chain
from . import job as file_backup_job
from .job_settings import backs_up_files, members_of, settings_of

POINT_PREFIX = "files:"
# The time to fetch an archive from an S3 repository: a quarter of an hour, and a minute more for each 1 GiB
LOAD_TIMEOUT_SECONDS = 900
LOAD_SECONDS_PER_GIB = 60
LAYER_TIMEOUT_SECONDS = 24 * 3600


def is_point_id(value: Any) -> bool:
    return isinstance(value, str) and value.startswith(POINT_PREFIX)


def point_id(repository_id: str, name: str) -> str:
    return f"{POINT_PREFIX}{repository_id}:{name}"


def _created_at(name: str) -> str | None:
    match = file_backup_job.OBJECT_NAME.match(name)
    if not match:
        return None
    moment = datetime.strptime(match.group("time"), "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
    return moment.isoformat().replace("+00:00", "Z")


@dataclass(frozen=True)
class FilePoint:
    id: str
    name: str
    job: dict[str, Any]
    repository: dict[str, Any]
    agent_id: str
    agent_name: str
    # Which of the job's machines it is of, as the names in the repository say it, and that machine's last result
    set_id: str
    last_result: dict[str, Any] | None = None
    # False when a backup that this one builds on is known to be gone
    restorable: bool = True

    @property
    def type(self) -> str:
        entry = chain.parse(self.name)
        return entry.kind if entry is not None else chain.FULL

    @property
    def job_id(self) -> str:
        return str(self.job.get("id") or "")

    @property
    def created_at(self) -> str | None:
        return _created_at(self.name)

    def size_bytes(self) -> int | None:
        if file_backup_job._in_folder(self.repository):
            with contextlib.suppress(OSError):
                return (Path(file_backup_folder(self.repository)) / f"{self.name}{file_backup_job.ARCHIVE_SUFFIX}").stat().st_size
            return None
        last = self.last_result
        if isinstance(last, dict) and last.get("name") == self.name:
            with contextlib.suppress(TypeError, ValueError):
                return int(last.get("size_bytes"))
        return None

    def view(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "type": self.type,
            "restorable": self.restorable,
            "created_at": self.created_at,
            "size_bytes": self.size_bytes(),
            "agent_id": self.agent_id,
            "agent_name": self.agent_name,
            "job_id": self.job_id,
            "job_name": self.job.get("name"),
            "repository_id": self.repository.get("id"),
            "repository_name": self.repository.get("name"),
            "paths": list(settings_of(self.job).get("paths") or []),
        }


def _agent_name(member: dict[str, Any]) -> str:
    from python.srv.core.mongo_db_wrapper import AGENTS

    agent = AGENTS.get(member["id"])
    return str((agent or {}).get("hostname") or member["name"] or member["id"])


def _machines_of_jobs() -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """Every job that backs up files with each machine it has or had: the backups of one taken out can be restored."""
    from python.srv.core.mongo_db_wrapper import JOBS

    return [(job, member) for job in list(JOBS.values()) if backs_up_files(job) for member in members_of(job, former=True)]


def _repository_id(job: dict[str, Any]) -> str:
    return str(settings_of(job).get("repository_id") or job.get("repo_id") or "")


def points_of_agent(agent_id: str) -> tuple[list[FilePoint], list[str]]:
    """The machine's stored backups, newest first, and why a repository could not be listed."""
    from python.srv.core.mongo_db_wrapper import REPOSITORIES

    found: list[FilePoint] = []
    problems: list[str] = []
    for job, member in _machines_of_jobs():
        if member["id"] != agent_id:
            continue
        repository = REPOSITORIES.get(_repository_id(job))
        if not isinstance(repository, dict):
            continue
        try:
            names = file_backup_job.stored_names(repository, member["set_id"])
        except (StorageToolError, OSError) as exc:
            problems.append(f"The backups of job {job.get('name')} in repository {repository.get('name')} cannot be "
                            f"listed: {exc}")
            continue
        name = _agent_name(member)
        found.extend(
            FilePoint(
                point_id(str(repository.get("id")), entry), entry, job, repository, agent_id, name,
                set_id=member["set_id"], last_result=member["last_result"],
                restorable=chain.layers(entry, names) is not None,
            )
            for entry in names
        )
    found.sort(key=lambda point: point.created_at or "", reverse=True)
    return found, problems


def resolve_point(value: Any) -> FilePoint:
    """The point of an ID; 404 when its job, repository or archive is gone."""
    from python.srv.core.mongo_db_wrapper import REPOSITORIES

    text = str(value or "")
    repository_id, _, name = text[len(POINT_PREFIX):].partition(":")
    match = file_backup_job.OBJECT_NAME.match(name)
    repository = REPOSITORIES.get(repository_id)
    if not is_point_id(text) or not match or not isinstance(repository, dict):
        raise api_error(404, "restore_point_not_found", f"Restore point {text} not found", restore_point_id=text)
    set_id = match.group("job")
    job, member = next((found for found in _machines_of_jobs() if found[1]["set_id"] == set_id), (None, None))
    if job is None or member is None:
        raise api_error(404, "restore_point_not_found",
                        f"The file-backup job of restore point {text} is no longer in the catalog",
                        restore_point_id=text)
    return FilePoint(
        text, name, job, repository, member["id"], _agent_name(member), set_id=set_id, last_result=member["last_result"]
    )


def _layer_names(point: FilePoint) -> list[str]:
    """The backups that make up the point, its full first and itself last."""
    if point.type == chain.FULL:
        return [point.name]
    try:
        names = chain.layers(point.name, file_backup_job.stored_names(point.repository, point.set_id))
    except (StorageToolError, OSError) as exc:
        raise api_error(502, "restore_point_unreadable",
                        f"The backups of repository {point.repository.get('name')} cannot be listed: {exc}",
                        restore_point_id=point.id) from None
    if names is None:
        raise api_error(409, "restore_point_incomplete",
                        f"A backup that restore point {point.id} builds on is no longer in repository "
                        f"{point.repository.get('name')}, so its files cannot be restored", restore_point_id=point.id)
    return names


@contextlib.contextmanager
def archive_files(point: FilePoint) -> Iterator[list[Path]]:
    """The archives that make up the point, its full first and its own last, as files of the server's: the repository's
    own files, or copies fetched from S3 that go when the block ends. Raises api errors when one is gone or cannot be
    read."""
    from python.srv.services.share_mount import ensure_share_mounted

    if file_backup_job._in_folder(point.repository):
        ensure_share_mounted(point.repository)
        paths = [Path(file_backup_folder(point.repository)) / f"{name}{file_backup_job.ARCHIVE_SUFFIX}"
                 for name in _layer_names(point)]
        for path in paths:
            if not path.is_file():
                raise api_error(404, "restore_point_not_found",
                                f"The archive {path.name} of restore point {point.id} is no longer in repository "
                                f"{point.repository.get('name')}", restore_point_id=point.id)
        yield paths
        return
    folder = Path(tempfile.mkdtemp(prefix="abr-file-point-"))
    try:
        targets = []
        size = point.size_bytes() or 0
        for name in _layer_names(point):
            target = folder / f"{name}{file_backup_job.ARCHIVE_SUFFIX}"
            try:
                load_metadata_to_file(
                    point.repository, file_backup_folder(point.repository), name, target,
                    # The size is known of the last backup alone; an earlier one gets a day
                    timeout=LOAD_TIMEOUT_SECONDS + LOAD_SECONDS_PER_GIB * (size // (1024**3))
                    if name == point.name else LAYER_TIMEOUT_SECONDS,
                )
            except StorageToolError as exc:
                raise api_error(502, "restore_point_unreadable",
                                f"The archive {name} of restore point {point.id} could not be read from repository "
                                f"{point.repository.get('name')}: {exc}", restore_point_id=point.id) from None
            targets.append(target)
        yield targets
    finally:
        shutil.rmtree(folder, ignore_errors=True)
