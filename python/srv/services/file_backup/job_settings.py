# SPDX-License-Identifier: Apache-2.0
# Copyright © 2026 Norvitex OÜ (AltaStor.com)

"""The settings of a file-backup job, apart from running it: what the job records, views and edits need.

Like the inventory-backup job's settings, this module imports nothing of the engine, so that the engine's job modules
can import it at the top.
"""

from __future__ import annotations

import re
from typing import Any, Callable
from uuid import UUID, uuid5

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
MAX_AGENTS = 500
MAX_PATHS = 64
MAX_EXCLUDES = 256
MAX_PATH_LENGTH = 1024
MAX_PATTERN_LENGTH = 260
# A folder on one of the machine's drives: C:\, D:\Data. Shares are left out: the agent runs as LocalSystem, which
# reaches a share only as the machine's account.
WINDOWS_PATH = re.compile(r"^[A-Za-z]:\\(?:[^<>:\"/\\|?*\x00-\x1f]+\\?)*$")
# What a pattern may hold: a name or path with * and ?, matched as Windows matches file names
PATTERN = re.compile(r"^[^<>\"|\x00-\x1f]+$")
# What an edit may change on a file-backup job
EDITABLE_FIELDS = frozenset(
    {
        "name", "schedule", "enabled", "description", "repo", "repo_id", "agent_ids", "paths", "excludes", "keep",
        "backup_mode", "full_every_days",
    }
)
# What the file_backup of a backup job may hold: its repository, mode and schedule are the job's own
GROUP_FIELDS = frozenset({"agent_ids", "paths", "excludes", "keep", "full_every_days"})


def is_file_backup_job(job: dict[str, Any] | None) -> bool:
    return isinstance(job, dict) and str(job.get("job_type") or "") == JOB_TYPE


def is_file_backup_task(task: dict[str, Any]) -> bool:
    return str(task.get("task_type") or "") == TASK_TYPE


def settings_of(job: dict[str, Any]) -> dict[str, Any]:
    settings = job.get("file_backup")
    return settings if isinstance(settings, dict) else {}


def backs_up_files(job: dict[str, Any] | None) -> bool:
    """Whether a job has settings for Windows machines: a file-backup job, or a backup job that has machines beside
    its VMs, or had some."""
    if not isinstance(job, dict):
        return False
    return is_file_backup_job(job) or (str(job.get("job_type") or "backup") == "backup" and bool(settings_of(job)))


# ---- the machines ----------------------------------------------------------------------------------------------
#
# A job backs up any number of machines, also none. Each has backups of its own in the repository, under a set ID that
# their names start with in place of the job's. The first machine a job ever had uses the job's own ID, as every job
# did when it had one machine alone. A machine taken out of the job is kept in former_agents: its backups stay, can be
# restored, and are built on when it comes back.


def _member(entry: dict[str, Any]) -> dict[str, Any]:
    last = entry.get("last_result")
    return {
        "id": str(entry.get("id") or ""),
        "name": str(entry.get("name") or ""),
        "set_id": str(entry.get("set_id") or ""),
        "last_result": last if isinstance(last, dict) else None,
    }


def members_of(job: dict[str, Any], *, former: bool = False) -> list[dict[str, Any]]:
    """The machines of a job, each with id, name, set_id and last_result; with former also those it no longer has."""
    settings = settings_of(job)
    entries = settings.get("agents")
    if not isinstance(entries, list):
        # A job from when it had one machine
        entries = [
            {
                "id": settings.get("agent_id"),
                "name": settings.get("agent_name"),
                "set_id": job.get("id"),
                "last_result": settings.get("last_result"),
            }
        ]
    if former and isinstance(settings.get("former_agents"), list):
        entries = [*entries, *settings["former_agents"]]
    return [_member(entry) for entry in entries if isinstance(entry, dict) and entry.get("id")]


def _set_agents(job: dict[str, Any], settings: dict[str, Any], agents: list[dict[str, Any]]) -> None:
    known = {entry["id"]: entry for entry in members_of(job, former=True)}
    taken = {entry["set_id"] for entry in known.values()}
    chosen: list[dict[str, Any]] = []
    for agent in agents:
        agent_id = str(agent["id"])
        entry = known.pop(agent_id, None)
        if entry is None:
            job_id = str(job["id"])
            set_id = job_id if job_id not in taken else str(uuid5(UUID(job_id), agent_id))
            taken.add(set_id)
            entry = _member({"id": agent_id, "set_id": set_id})
        chosen.append({**entry, "name": str(agent.get("hostname") or entry["name"])})
    settings["agents"] = chosen
    settings["former_agents"] = list(known.values())
    for key in ("agent_id", "agent_name", "last_result"):
        settings.pop(key, None)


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
    group = not is_file_backup_job(item)
    repository_id = str((None if group else settings.get("repository_id")) or item.get("repo_id") or "")
    members = members_of(item)
    current = {entry["id"] for entry in members}
    former = [entry for entry in members_of(item, former=True) if entry["id"] not in current]
    for entry in (*members, *former):
        entry["name"] = agent_name(entry["id"]) or entry["name"]
    item["file_backup"] = {
        "agents": members,
        "former_agents": former,
        "repository_id": repository_id,
        "repository_name": repository_name(repository_id) or str(settings.get("repository_name") or ""),
        "paths": [str(value) for value in settings.get("paths") or []],
        "excludes": [str(value) for value in settings.get("excludes") or []],
        "backup_mode": backup_mode_of(settings),
        "full_every_days": full_every_days_of(settings),
        "keep": _keep_of(settings),
    }
    if group:
        return
    item["repo_id"] = repository_id
    item["repo_name"] = item["file_backup"]["repository_name"]
    item["inventory_id"] = ""
    item["inventory_name"] = ", ".join(entry["name"] or entry["id"] for entry in members)


def _newest_result(members: list[dict[str, Any]]) -> dict[str, Any] | None:
    results = [entry["last_result"] for entry in members if entry["last_result"]]
    return max(results, key=lambda result: str(result.get("at") or ""), default=None)


def file_backup_view(job: dict[str, Any]) -> dict[str, Any]:
    settings = settings_of(job)
    members = members_of(job)
    first = members[0] if members else {"id": None, "name": None}
    return {
        "agents": [
            {"id": entry["id"], "name": entry["name"] or None, "last_result": entry["last_result"]} for entry in members
        ],
        # The first machine, for clients from when a job had one
        "agent": {"id": first["id"], "name": first["name"] or None},
        "repository": {"id": settings.get("repository_id") or None, "name": settings.get("repository_name") or None},
        "paths": list(settings.get("paths") or []),
        "excludes": list(settings.get("excludes") or []),
        "backup_mode": backup_mode_of(settings),
        "full_every_days": full_every_days_of(settings),
        "keep": _keep_of(settings),
        "last_result": _newest_result(members),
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
    agents: list[dict[str, Any]] | None,
    repository: dict[str, Any] | None,
    creating: bool,
) -> bool:
    """Take the machines (None when the request names none), the repository (resolved by the caller, None when the request names none), the
    folders, the exclusions, the backup mode and the count of a request into the job. Answers whether any changed."""
    settings = dict(settings_of(job))
    changed = False
    if agents is not None:
        _set_agents(job, settings, agents)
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
        settings.setdefault("agents", [])
        if not settings.get("repository_id"):
            raise api_error(422, "invalid_job", "A file-backup job needs the repository its backups go into (--repo)")
        if not settings.get("paths"):
            settings["paths"] = normalize_paths([])
        settings.setdefault("excludes", [])
    job["file_backup"] = settings
    return changed
