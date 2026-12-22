# SPDX-License-Identifier: Apache-2.0
# Copyright © 2026 Norvitex OÜ (AltaStor.com)

"""The settings of a file-backup job, apart from running it: what the job records, views and edits need.

Like the inventory-backup job's settings, this module imports nothing of the engine, so that the engine's job modules
can import it at the top.
"""

from __future__ import annotations

import re
from typing import Any, Callable

from python.srv.services.api_errors import api_error

JOB_TYPE = "file-backup"
TASK_TYPE = "file-backup"
WORKER_MODE = "file-backup"
DEFAULT_SCHEDULE = {"type": "daily", "time": "22:00"}
DEFAULT_KEEP = 14
MAX_KEEP = 3650
# A job makes a full backup every time unless told otherwise, which is what jobs from before the choice do
BACKUP_MODES = ("full", "incremental", "differential")
DEFAULT_BACKUP_MODE = "full"
MAX_FULL_EVERY_DAYS = 3650
MAX_PATHS = 64
MAX_EXCLUDES = 256
MAX_PATH_LENGTH = 1024
MAX_PATTERN_LENGTH = 260
# A folder on one of the machine's drives: C:\, D:\Data. Shares are left out: the agent runs as LocalSystem, which
# reaches a share only as the machine's account.
WINDOWS_PATH = re.compile(r"^[A-Za-z]:\\(?:[^<>:\"/\\|?*\x00-\x1f]+\\?)*$")
# What a pattern may hold: a name or path with * and ?, matched as Windows matches file names
PATTERN = re.compile(r"^[^<>\"|\x00-\x1f]+$")
# What abr job edit may change on a file-backup job; the agent is chosen when the job is made
EDITABLE_FIELDS = frozenset(
    {"name", "schedule", "enabled", "description", "repo", "repo_id", "paths", "excludes", "keep", "backup_mode", "full_every_days"}
)


def is_file_backup_job(job: dict[str, Any] | None) -> bool:
    return isinstance(job, dict) and str(job.get("job_type") or "") == JOB_TYPE


def is_file_backup_task(task: dict[str, Any]) -> bool:
    return str(task.get("task_type") or "") == TASK_TYPE


def settings_of(job: dict[str, Any]) -> dict[str, Any]:
    settings = job.get("file_backup")
    return settings if isinstance(settings, dict) else {}


def _keep_of(settings: dict[str, Any]) -> int:
    try:
        return max(1, int(settings.get("keep") or DEFAULT_KEEP))
    except (TypeError, ValueError):
        return DEFAULT_KEEP


def backup_mode_of(settings: dict[str, Any]) -> str:
    mode = str(settings.get("backup_mode") or "")
    return mode if mode in BACKUP_MODES else DEFAULT_BACKUP_MODE


def full_every_days_of(settings: dict[str, Any]) -> int:
    """After how many days an incremental or differential job makes a new full backup; 0: only the first is one."""
    try:
        return max(0, int(settings.get("full_every_days") or 0))
    except (TypeError, ValueError):
        return 0


def normalize_file_backup_fields(
    item: dict[str, Any], repository_name: Callable[[str], str], agent_name: Callable[[str], str]
) -> None:
    """The settings of a file-backup job with the current names of its repository and agent.

    repository_name and agent_name give the current name, or an empty text for one that is gone.
    """
    settings = settings_of(item)
    agent_id = str(settings.get("agent_id") or "")
    repository_id = str(settings.get("repository_id") or item.get("repo_id") or "")
    item["file_backup"] = {
        "agent_id": agent_id,
        "agent_name": agent_name(agent_id) or str(settings.get("agent_name") or ""),
        "repository_id": repository_id,
        "repository_name": repository_name(repository_id) or str(settings.get("repository_name") or ""),
        "paths": [str(value) for value in settings.get("paths") or []],
        "excludes": [str(value) for value in settings.get("excludes") or []],
        "backup_mode": backup_mode_of(settings),
        "full_every_days": full_every_days_of(settings),
        "keep": _keep_of(settings),
        "last_result": settings.get("last_result") if isinstance(settings.get("last_result"), dict) else None,
    }
    item["repo_id"] = repository_id
    item["repo_name"] = item["file_backup"]["repository_name"]
    item["inventory_id"] = ""
    item["inventory_name"] = item["file_backup"]["agent_name"]


def file_backup_view(job: dict[str, Any]) -> dict[str, Any]:
    settings = settings_of(job)
    return {
        "agent": {"id": settings.get("agent_id") or None, "name": settings.get("agent_name") or None},
        "repository": {"id": settings.get("repository_id") or None, "name": settings.get("repository_name") or None},
        "paths": list(settings.get("paths") or []),
        "excludes": list(settings.get("excludes") or []),
        "backup_mode": backup_mode_of(settings),
        "full_every_days": full_every_days_of(settings),
        "keep": _keep_of(settings),
        "last_result": settings.get("last_result") if isinstance(settings.get("last_result"), dict) else None,
    }


def _text_list(value: Any, field: str) -> list[str]:
    if isinstance(value, str):
        # One per line, or separated by semicolons, as a form or a command line gives them
        value = re.split(r"[;\r\n]+", value)
    if not isinstance(value, list):
        raise api_error(422, "invalid_job", f"{field} is a list of texts")
    found: list[str] = []
    for entry in value:
        text = str(entry or "").strip()
        if text and text not in found:
            found.append(text)
    return found


def normalize_paths(value: Any) -> list[str]:
    paths = _text_list(value, "paths")
    if not paths:
        raise api_error(422, "invalid_job", "A file-backup job needs at least one folder to back up, such as C:\\Users")
    if len(paths) > MAX_PATHS:
        raise api_error(422, "invalid_job", f"A file-backup job backs up at most {MAX_PATHS} folders")
    normalized: list[str] = []
    for path in paths:
        path = path.replace("/", "\\")
        if len(path) == 2 and path[1] == ":":
            path += "\\"
        if len(path) > MAX_PATH_LENGTH or not WINDOWS_PATH.match(path) or "\\..\\" in f"{path}\\":
            raise api_error(
                422,
                "invalid_job",
                f"{path} is not a folder on one of the machine's drives: give a full path such as C:\\Users or D:\\Data",
            )
        if len(path) > 3:
            path = path.rstrip("\\")
        path = path[0].upper() + path[1:]
        if path.lower() not in (known.lower() for known in normalized):
            normalized.append(path)
    return normalized


def normalize_excludes(value: Any) -> list[str]:
    patterns = _text_list(value, "excludes")
    if len(patterns) > MAX_EXCLUDES:
        raise api_error(422, "invalid_job", f"A file-backup job takes at most {MAX_EXCLUDES} exclusions")
    for pattern in patterns:
        if len(pattern) > MAX_PATTERN_LENGTH or not PATTERN.match(pattern):
            raise api_error(
                422,
                "invalid_job",
                f"{pattern} is not an exclusion: give a name or path, with * and ? as wildcards, such as *.tmp or "
                "C:\\Users\\*\\AppData",
            )
    return [pattern.replace("/", "\\") for pattern in patterns]


def apply_settings(
    job: dict[str, Any],
    payload: dict[str, Any],
    *,
    agent: dict[str, Any] | None,
    repository: dict[str, Any] | None,
    creating: bool,
) -> bool:
    """Take the agent (on creation), the repository (resolved by the caller, None when the request names none), the
    folders, the exclusions, the backup mode and the count of a request into the job. Answers whether any changed."""
    settings = dict(settings_of(job))
    changed = False
    if agent is not None:
        settings["agent_id"] = str(agent["id"])
        settings["agent_name"] = str(agent.get("hostname") or "")
        changed = True
    if repository is not None:
        settings["repository_id"] = str(repository["id"])
        settings["repository_name"] = str(repository.get("name") or "")
        changed = True
    if payload.get("paths") is not None:
        settings["paths"] = normalize_paths(payload["paths"])
        changed = True
    if payload.get("excludes") is not None:
        settings["excludes"] = normalize_excludes(payload["excludes"])
        changed = True
    if payload.get("backup_mode") not in (None, ""):
        mode = str(payload["backup_mode"]).strip().lower()
        if mode not in BACKUP_MODES:
            raise api_error(422, "invalid_job", f"backup_mode must be one of {', '.join(BACKUP_MODES)}", backup_mode=mode)
        settings["backup_mode"] = mode
        changed = True
    if payload.get("full_every_days") is not None:
        try:
            days = int(payload["full_every_days"])
        except (TypeError, ValueError):
            days = -1
        if not 0 <= days <= MAX_FULL_EVERY_DAYS:
            raise api_error(
                422,
                "invalid_job",
                f"full_every_days is the number of days between full backups, from 1 to {MAX_FULL_EVERY_DAYS}, or 0 for "
                "none after the first",
            )
        settings["full_every_days"] = days
        changed = True
    if payload.get("keep") is not None:
        try:
            keep = int(payload["keep"])
        except (TypeError, ValueError):
            keep = 0
        if not 1 <= keep <= MAX_KEEP:
            raise api_error(422, "invalid_job", f"keep is the number of backups to keep, from 1 to {MAX_KEEP}")
        settings["keep"] = keep
        changed = True
    elif creating:
        settings["keep"] = DEFAULT_KEEP
    if creating:
        if not settings.get("agent_id"):
            raise api_error(422, "invalid_job", "A file-backup job needs the Windows machine it backs up (agent_id)")
        if not settings.get("repository_id"):
            raise api_error(422, "invalid_job", "A file-backup job needs the repository its backups go into (--repo)")
        if not settings.get("paths"):
            settings["paths"] = normalize_paths([])
        settings.setdefault("excludes", [])
    job["file_backup"] = settings
    return changed
