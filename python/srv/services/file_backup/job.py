# SPDX-License-Identifier: Apache-2.0
# Copyright © 2026 Norvitex OÜ (AltaStor.com)

"""Making, running and storing a file-backup job.

A run opens an order for the job's agent and waits while the agent works: the session's progress shows what has come
in, and a stop of the session cancels the order, which the agent learns from the answer to its next part.
The run fails when the agent does not take the order in time, when it stops sending, or when it reports a failure.
A finished archive goes into the repository's folder .abr-files as <job ID>_<time>, and the newest keep of the job
stay there.
"""

from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timezone
from typing import Any, Callable
from uuid import uuid4

from python.srv.core.storage_tool import (
    StorageToolError,
    file_backup_folder,
    is_s3_repository,
    list_repository_names,
    remove_disk_tool_backup,
    save_metadata,
)
from python.srv.services.api_errors import api_error

from . import job_settings, orders
from .job_settings import TASK_TYPE, WORKER_MODE, settings_of

logger = logging.getLogger(__name__)

ProgressCallback = Callable[[dict[str, Any]], None] | None

# How long an order may wait for its agent to take it, and how long the agent may stay silent while it sends
PICKUP_TIMEOUT_SECONDS = 15 * 60
STALL_TIMEOUT_SECONDS = 10 * 60
WAIT_STEP_SECONDS = 5.0
LIST_TIMEOUT_SECONDS = 300
REMOVE_TIMEOUT_SECONDS = 300
# The tool's time to store an archive: a quarter of an hour, and a minute more for each 1 GiB
SAVE_TIMEOUT_SECONDS = 900
SAVE_SECONDS_PER_GIB = 60
OBJECT_NAME = re.compile(r"^(?P<job>[0-9a-f-]{36})_(?P<time>\d{8}T\d{6}Z)$")


def resolve_agent(payload: dict[str, Any]) -> dict[str, Any]:
    from python.srv.core.mongo_db_wrapper import AGENTS

    agent_id = str(payload.get("agent_id") or "").strip()
    name = str(payload.get("agent") or "").strip()
    if not agent_id and not name:
        raise api_error(422, "invalid_job", "A file-backup job needs the Windows machine it backs up (agent_id)")
    if agent_id:
        record = AGENTS.get(agent_id)
    else:
        matches = [entry for entry in AGENTS.values() if str(entry.get("hostname") or "").lower() == name.lower()]
        if len(matches) > 1:
            raise api_error(409, "agent_ambiguous", f"More than one agent is called {name}: name it by agent_id")
        record = matches[0] if matches else None
    if not isinstance(record, dict):
        raise api_error(404, "agent_not_found", f"Agent {agent_id or name} not found.", id=agent_id or None)
    return record


def resolve_repository(payload: dict[str, Any], *, required: bool) -> dict[str, Any] | None:
    from python.srv.core.storage_tool import is_abr_repository
    from python.srv.services.engine import repository_records

    repositories = repository_records.selected_repositories(payload)
    if not repositories:
        if required:
            raise api_error(422, "invalid_job", "A file-backup job needs the repository its backups go into (--repo)")
        return None
    if len(repositories) > 1:
        raise api_error(422, "invalid_job", "A file-backup job stores its backups in one repository")
    repository = repositories[0]
    if not is_abr_repository(repository):
        raise api_error(
            422,
            "invalid_job",
            f"Repository {repository.get('name')} cannot hold file backups: choose a local, SMB or S3 repository",
        )
    return repository


def apply_file_backup_settings(job: dict[str, Any], payload: dict[str, Any], *, creating: bool) -> bool:
    agent = resolve_agent(payload) if creating else None
    repository = resolve_repository(payload, required=creating)
    return job_settings.apply_settings(job, payload, agent=agent, repository=repository, creating=creating)


def create_file_backup_session(job: dict[str, Any], *, trigger: str, run_id: str) -> dict[str, Any]:
    from python.srv.core.mongo_db_wrapper import persist_task
    from python.srv.core.utils import utc_now
    from python.srv.services.engine import session_records

    settings = settings_of(job)
    now = utc_now()
    task = {
        "id": str(uuid4()),
        "job_id": str(job["id"]),
        "task_type": TASK_TYPE,
        "hypervisor_id": "",
        "resource_type": "files",
        "resource_external_id": str(settings.get("agent_id") or ""),
        "resource_name": str(settings.get("agent_name") or ""),
        "vm_name": str(settings.get("agent_name") or ""),
        "status": "queued",
        "trigger": trigger,
        "run_id": run_id,
        "parameters": {"agent_id": str(settings.get("agent_id") or ""), "repository_id": settings.get("repository_id")},
        "result": {"progress": 0, "worker_mode": WORKER_MODE},
        "created_at": now,
        "updated_at": now,
        "logs": [],
    }
    session_records._append_task_log(
        task,
        level="info",
        message=(
            f"File-backup job {job.get('name')}: {', '.join(settings.get('paths') or [])} of "
            f"{settings.get('agent_name') or 'the machine'} go into repository "
            f"{settings.get('repository_name') or settings.get('repository_id')}, trigger {trigger}"
        ),
        component="session",
    )
    persist_task(task)
    return task


# ---- a run -----------------------------------------------------------------------------------------------------


def _report(progress_callback: ProgressCallback, progress: int, message: str, **extra: Any) -> None:
    from python.srv.core.utils import utc_now

    if progress_callback is None:
        return
    progress_callback(
        {
            "stage": extra.pop("stage", "file-backup"),
            "progress": progress,
            "message": message,
            "worker_mode": WORKER_MODE,
            "updated_at": utc_now(),
            **extra,
        }
    )


def _size_text(size: int) -> str:
    value = float(size)
    for unit in ("bytes", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            return f"{int(value)} {unit}" if unit == "bytes" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{size} bytes"


def _run_context(task: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
    from python.srv.core.mongo_db_wrapper import AGENTS, JOBS, REPOSITORIES
    from python.srv.services.engine import job_records

    job = JOBS.get(str(task.get("job_id") or ""))
    if not isinstance(job, dict):
        raise RuntimeError("The file-backup job of this session is no longer in the catalog")
    normalized = job_records.normalize_job_record(job)
    settings = settings_of(normalized)
    agent = AGENTS.get(str(settings.get("agent_id") or ""))
    if not isinstance(agent, dict):
        raise RuntimeError(
            f"The Windows machine {settings.get('agent_name') or settings.get('agent_id')} is no longer in the "
            "inventory: install the agent on it again and make the job anew"
        )
    repository = REPOSITORIES.get(str(settings.get("repository_id") or ""))
    if not isinstance(repository, dict):
        raise RuntimeError(f"Repository {settings.get('repository_name') or settings.get('repository_id')} is no longer in the catalog")
    return normalized, settings, agent, repository


def _wait_for_agent(
    order: orders.Order, agent: dict[str, Any], progress_callback: ProgressCallback, clock: Callable[[], float]
) -> None:
    """Wait until the agent finished or failed the order, reporting what has come in. Raises RuntimeError when the
    agent fails it or goes silent; the progress callback raises when the session is stopped."""
    name = agent.get("hostname") or agent.get("id")
    started = clock()
    last_bytes = -1
    while True:
        state = order.state
        if state == orders.FINISHED:
            return
        if state == orders.FAILED:
            raise RuntimeError(f"The agent on {name} could not back up the files: {order.message}")
        if state == orders.CANCELLED:
            raise RuntimeError(order.message or "The order was cancelled")
        idle = time.monotonic() - order.last_activity
        if state == orders.QUEUED and order.handed_over == 0 and clock() - started > PICKUP_TIMEOUT_SECONDS:
            raise RuntimeError(
                f"The agent on {name} did not report in for {PICKUP_TIMEOUT_SECONDS // 60} minutes, so it did not "
                "take the backup: the machine is off, asleep or cannot reach this server"
            )
        if (state == orders.RECEIVING or order.handed_over) and idle > STALL_TIMEOUT_SECONDS:
            raise RuntimeError(
                f"The agent on {name} sent nothing for {STALL_TIMEOUT_SECONDS // 60} minutes: the machine was turned "
                "off or lost its connection, or the agent was restarted"
            )
        if state == orders.QUEUED:
            _report(
                progress_callback,
                1,
                f"Waiting for the agent on {name} to take the backup" if order.handed_over == 0 else f"The agent on {name} is reading the files",
                stage="waiting",
                log_entry=last_bytes < 0,
            )
            last_bytes = max(last_bytes, 0)
        else:
            # Reported on every step, also without news: the callback is where a stop of the session shows
            last_bytes = order.received_bytes
            _report(
                progress_callback,
                5,
                f"Received {_size_text(last_bytes)} from {name}",
                stage="receive",
                transferred_bytes=last_bytes,
                log_entry=False,
            )
        orders.wait(order, WAIT_STEP_SECONDS)


def _object_time() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


# A folder repository (local, SMB) holds the archive as a plain file, <job ID>_<time>.tar, which any tar reads and
# which needs no tool; an S3 repository takes it through the disk tool, as a metadata object.
ARCHIVE_SUFFIX = ".tar"


def _in_folder(repository: dict[str, Any]) -> bool:
    return not is_s3_repository(repository)


def stored_names(repository: dict[str, Any], job_id: str) -> list[str]:
    """The backups of a job in a repository, newest first. Raises StorageToolError (S3) or OSError (a folder) when it
    cannot be listed."""
    from pathlib import Path

    where = file_backup_folder(repository)
    if _in_folder(repository):
        folder = Path(where)
        entries = [path.name.removesuffix(ARCHIVE_SUFFIX) for path in folder.glob(f"*{ARCHIVE_SUFFIX}")] if folder.is_dir() else []
    else:
        _, metadata = list_repository_names(repository, where, recursive=False, timeout=LIST_TIMEOUT_SECONDS)
        entries = [name.removesuffix(".abrm") for name in metadata]
    found = []
    for name in entries:
        match = OBJECT_NAME.match(name)
        if match and match.group("job") == job_id:
            found.append((match.group("time"), name))
    return [name for _, name in sorted(found, reverse=True)]


def _save(repository: dict[str, Any], where: str, name: str, archive: Any, size: int) -> None:
    import os
    import shutil
    from pathlib import Path

    if not _in_folder(repository):
        save_metadata(
            repository,
            where,
            name,
            "",
            source=archive,
            timeout=SAVE_TIMEOUT_SECONDS + SAVE_SECONDS_PER_GIB * (size // (1024**3)),
            create_folder=True,
        )
        return
    folder = Path(where)
    if not folder.parent.is_dir():
        raise RuntimeError(f"The folder of repository {repository.get('name')}, {folder.parent}, is not there")
    folder.mkdir(mode=0o750, exist_ok=True)
    target = folder / f"{name}{ARCHIVE_SUFFIX}"
    partial = folder / f".{name}{ARCHIVE_SUFFIX}.partial"
    try:
        shutil.copyfile(archive, partial)
        os.chmod(partial, 0o640)
        os.replace(partial, target)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise


def _remove(repository: dict[str, Any], where: str, name: str) -> None:
    from pathlib import Path

    if _in_folder(repository):
        (Path(where) / f"{name}{ARCHIVE_SUFFIX}").unlink()
    else:
        remove_disk_tool_backup(repository, where, name, timeout=REMOVE_TIMEOUT_SECONDS)


def _store(
    repository: dict[str, Any], job_id: str, order: orders.Order, keep: int, warnings: list[str]
) -> dict[str, Any]:
    from python.srv.services.share_mount import ensure_share_mounted

    name = f"{job_id}_{_object_time()}"
    where = file_backup_folder(repository)
    size = order.archive.stat().st_size
    # An unmounted share would take the folder onto the server's own disk under the mount point
    ensure_share_mounted(repository)
    _save(repository, where, name, order.archive, size)
    removed: list[str] = []
    try:
        names = stored_names(repository, job_id)
    except (StorageToolError, OSError) as exc:
        warnings.append(f"The older backups of this job cannot be listed, so none is removed: {exc}")
        names = []
    if names and name not in names:
        warnings.append("The new backup is not in the repository's listing, so no older backup is removed")
        names = []
    for old in [entry for entry in names[keep:] if entry < name]:
        try:
            _remove(repository, where, old)
        except (StorageToolError, OSError) as exc:
            warnings.append(f"The older backup {old} could not be removed: {exc}")
            continue
        removed.append(old)
    return {
        "name": name,
        "folder": where,
        "file": f"{name}{ARCHIVE_SUFFIX}" if _in_folder(repository) else f"{name}.abrm",
        "size_bytes": size,
        "removed": removed,
    }


def run_file_backup(
    task: dict[str, Any], progress_callback: ProgressCallback = None, *, clock: Callable[[], float] = time.monotonic
) -> dict[str, Any]:
    """Have the job's agent back up its folders, and store the archive it sends in the job's repository."""
    from python.srv.core.utils import utc_now

    started = time.time()
    job, settings, agent, repository = _run_context(task)
    name = agent.get("hostname") or agent.get("id")
    order = orders.open_order(
        agent_id=str(agent["id"]),
        job_id=str(job["id"]),
        task_id=str(task.get("id") or ""),
        paths=list(settings.get("paths") or []),
        excludes=list(settings.get("excludes") or []),
    )
    warnings: list[str] = []
    try:
        try:
            _wait_for_agent(order, agent, progress_callback, clock)
        except BaseException as exc:
            orders.cancel_order(order, f"The session was stopped: {exc}" if not isinstance(exc, RuntimeError) else str(exc))
            raise
        report = order.report
        for entry in report.get("skipped") or []:
            line = f"Skipped {entry['path']}: {entry['message']}"
            warnings.append(line)
            _report(progress_callback, 90, line, log_level="warn", warning={"code": "file_skipped", "message": line})
        if report.get("skipped_count", 0) > len(report.get("skipped") or []):
            more = report["skipped_count"] - len(report.get("skipped") or [])
            line = f"{more} more files or folders were skipped; the agent's log on {name} names them"
            warnings.append(line)
            _report(progress_callback, 90, line, log_level="warn", warning={"code": "file_skipped", "message": line})
        _report(
            progress_callback,
            92,
            f"Storing {_size_text(order.received_bytes)} in repository {repository.get('name')}",
            stage="store",
        )
        stored = _store(repository, str(job["id"]), order, int(settings.get("keep") or job_settings.DEFAULT_KEEP), warnings)
    finally:
        orders.close_order(order)
    summary = (
        f"Backed up {report.get('files', 0)} files ({_size_text(int(report.get('bytes') or 0))}) of {name} into "
        f"repository {repository.get('name')}"
        + (f", {report.get('skipped_count')} skipped" if report.get("skipped_count") else "")
    )
    result = {
        "operation": "file-backup",
        "worker_mode": WORKER_MODE,
        "message": summary,
        "agent": {"id": agent["id"], "name": name},
        "repository": {"id": repository.get("id"), "name": repository.get("name")},
        "backup": stored,
        "files": report.get("files", 0),
        "folders": report.get("folders", 0),
        "bytes": report.get("bytes", 0),
        # What the session's counters show: the files' size, and the archive's that came over the network
        "processed_bytes": report.get("bytes", 0),
        "transferred_bytes": order.received_bytes,
        "skipped_count": report.get("skipped_count", 0),
        "warnings": warnings,
        "duration_seconds": round(time.time() - started, 3),
        "finished_at": utc_now(),
    }
    _remember_result(str(job["id"]), result)
    _report(progress_callback, 100, summary)
    return result


def _remember_result(job_id: str, result: dict[str, Any]) -> None:
    from python.srv.core.mongo_db_wrapper import CATALOG_LOCK, JOBS, persist_job

    with CATALOG_LOCK:
        stored = JOBS.get(job_id)
        if not isinstance(stored, dict):
            return
        updated = dict(stored)
        settings = dict(settings_of(updated))
        settings["last_result"] = {
            "at": result["finished_at"],
            "name": result["backup"]["name"],
            "size_bytes": result["backup"]["size_bytes"],
            "files": result["files"],
            "bytes": result["bytes"],
            "skipped_count": result["skipped_count"],
        }
        updated["file_backup"] = settings
        persist_job(updated)
