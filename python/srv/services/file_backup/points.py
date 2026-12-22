# SPDX-License-Identifier: Apache-2.0
# Copyright © 2026 Norvitex OÜ (AltaStor.com)

"""The stored backups of a Windows machine, as restore points of its files.

Every archive a file-backup job keeps in its repository is one point: its ID is files:<repository ID>:<name>, the name
being <job ID>_<time> as the job stored it. A point opens in a file-level restore session (browse.py), and its files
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

from . import job as file_backup_job
from .job_settings import is_file_backup_job, settings_of

POINT_PREFIX = "files:"
# The time to fetch an archive from an S3 repository: a quarter of an hour, and a minute more for each 1 GiB
LOAD_TIMEOUT_SECONDS = 900
LOAD_SECONDS_PER_GIB = 60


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
        last = settings_of(self.job).get("last_result")
        if isinstance(last, dict) and last.get("name") == self.name:
            with contextlib.suppress(TypeError, ValueError):
                return int(last.get("size_bytes"))
        return None

    def view(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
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


def _agent_name(agent_id: str, settings: dict[str, Any]) -> str:
    from python.srv.core.mongo_db_wrapper import AGENTS

    agent = AGENTS.get(agent_id)
    return str((agent or {}).get("hostname") or settings.get("agent_name") or agent_id)


def _file_backup_jobs(agent_id: str | None = None) -> list[dict[str, Any]]:
    from python.srv.core.mongo_db_wrapper import JOBS

    jobs = [job for job in JOBS.values() if isinstance(job, dict) and is_file_backup_job(job)]
    if agent_id is not None:
        jobs = [job for job in jobs if str(settings_of(job).get("agent_id") or "") == agent_id]
    return jobs


def points_of_agent(agent_id: str) -> tuple[list[FilePoint], list[str]]:
    """The machine's stored backups, newest first, and why a repository could not be listed."""
    from python.srv.core.mongo_db_wrapper import REPOSITORIES

    found: list[FilePoint] = []
    problems: list[str] = []
    for job in _file_backup_jobs(agent_id):
        settings = settings_of(job)
        repository = REPOSITORIES.get(str(settings.get("repository_id") or ""))
        if not isinstance(repository, dict):
            continue
        try:
            names = file_backup_job.stored_names(repository, str(job.get("id") or ""))
        except (StorageToolError, OSError) as exc:
            problems.append(f"The backups of job {job.get('name')} in repository {repository.get('name')} cannot be "
                            f"listed: {exc}")
            continue
        name = _agent_name(agent_id, settings)
        found.extend(
            FilePoint(point_id(str(repository.get("id")), entry), entry, job, repository, agent_id, name)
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
    job_id = match.group("job")
    job = next((job for job in _file_backup_jobs() if str(job.get("id") or "") == job_id), None)
    if job is None:
        raise api_error(404, "restore_point_not_found",
                        f"The file-backup job of restore point {text} is no longer in the catalog",
                        restore_point_id=text)
    agent_id = str(settings_of(job).get("agent_id") or "")
    return FilePoint(text, name, job, repository, agent_id, _agent_name(agent_id, settings_of(job)))


@contextlib.contextmanager
def archive_file(point: FilePoint) -> Iterator[Path]:
    """The point's archive as a file of the server's: the repository's own file, or a copy fetched from S3 that goes
    when the block ends. Raises api errors when it is gone or cannot be read."""
    from python.srv.services.share_mount import ensure_share_mounted

    if file_backup_job._in_folder(point.repository):
        ensure_share_mounted(point.repository)
        path = Path(file_backup_folder(point.repository)) / f"{point.name}{file_backup_job.ARCHIVE_SUFFIX}"
        if not path.is_file():
            raise api_error(404, "restore_point_not_found",
                            f"The archive of restore point {point.id} is no longer in repository "
                            f"{point.repository.get('name')}", restore_point_id=point.id)
        yield path
        return
    folder = Path(tempfile.mkdtemp(prefix="abr-file-point-"))
    try:
        target = folder / f"{point.name}{file_backup_job.ARCHIVE_SUFFIX}"
        size = point.size_bytes() or 0
        try:
            load_metadata_to_file(
                point.repository, file_backup_folder(point.repository), point.name, target,
                timeout=LOAD_TIMEOUT_SECONDS + LOAD_SECONDS_PER_GIB * (size // (1024**3)),
            )
        except StorageToolError as exc:
            raise api_error(502, "restore_point_unreadable",
                            f"The archive of restore point {point.id} could not be read from repository "
                            f"{point.repository.get('name')}: {exc}", restore_point_id=point.id) from None
        yield target
    finally:
        shutil.rmtree(folder, ignore_errors=True)
