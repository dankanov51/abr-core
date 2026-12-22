# SPDX-License-Identifier: Apache-2.0
# Copyright © 2026 Norvitex OÜ (AltaStor.com)

"""Files of a Windows machine's backup, written back to a machine by its agent.

From a file-level restore session of a file backup (browse.py), the selection goes to a machine with the agent: the
session writes the selection as a plain tar, and a restore order waits for the agent. The agent takes the order from
the answer to its next report, fetches the archive in parts, checks its SHA-256, and writes each file to where it was
(C/Users/a.txt to C:\\Users\\a.txt) or below a folder of the operator's choice (D:\\Restore\\C\\Users\\a.txt). A
file that is there already is replaced only when the operator said so, and is otherwise left as it is and counted.

A restore is a session of type file-restore: Activity shows it while the agent works, and a stop there cancels the
order, which the agent learns from the answer to its next request.
"""

from __future__ import annotations

import hashlib
import logging
import shutil
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping
from uuid import uuid4

from python.srv.core.mongo_db_wrapper import AGENTS, TASK_LOCK, TASKS, persist_task
from python.srv.core.utils import utc_now
from python.srv.services.api_errors import api_error

from .job_settings import WINDOWS_PATH

logger = logging.getLogger(__name__)

ORDER_TYPE = "file-restore"
TASK_TYPE = "file-restore"
PART_BYTES = 8 * 1024 * 1024
MAX_REPORTED = 200

QUEUED = "queued"
SENDING = "sending"
FINISHED = "finished"
FAILED = "failed"
CANCELLED = "cancelled"
OPEN_STATES = (QUEUED, SENDING)

PICKUP_TIMEOUT_SECONDS = 15 * 60
STALL_TIMEOUT_SECONDS = 10 * 60
WAIT_STEP_SECONDS = 5.0


@dataclass
class Restore:
    id: str
    agent_id: str
    task_id: str
    folder: Path
    size: int
    sha256: str
    target_folder: str | None
    overwrite: bool
    state: str = QUEUED
    sent_bytes: int = 0
    handed_over: int = 0
    last_activity: float = field(default_factory=time.monotonic)
    report: dict[str, Any] = field(default_factory=dict)
    message: str = ""

    @property
    def archive(self) -> Path:
        return self.folder / "restore.tar"

    def as_order(self) -> dict[str, Any]:
        """The order as the agent reads it in the answer to its report."""
        return {
            "id": self.id,
            "type": ORDER_TYPE,
            "size": self.size,
            "sha256": self.sha256,
            "target_folder": self.target_folder,
            "overwrite": self.overwrite,
            "part_bytes": PART_BYTES,
        }


_CHANGED = threading.Condition()
_RESTORES: dict[str, Restore] = {}


def orders_for(agent_id: str) -> list[dict[str, Any]]:
    """The agent's queued restores. A restore stays queued until the agent's first request for its data."""
    with _CHANGED:
        found = [item for item in _RESTORES.values() if item.agent_id == agent_id and item.state == QUEUED]
        for item in found:
            item.handed_over += 1
            item.last_activity = time.monotonic()
        _CHANGED.notify_all()
        return [item.as_order() for item in found]


def _agent_restore(agent_id: str, restore_id: str) -> Restore:
    item = _RESTORES.get(restore_id)
    if item is None or item.agent_id != agent_id:
        raise api_error(404, "order_not_found", "No such restore for this agent; it may have been cancelled.")
    if item.state == CANCELLED:
        raise api_error(409, "order_cancelled", item.message or "The restore was cancelled.")
    if item.state not in OPEN_STATES:
        raise api_error(409, "order_closed", f"The restore is {item.state}.")
    return item


def read_part(agent_id: str, restore_id: str, offset: int) -> bytes:
    """Up to PART_BYTES of the restore's archive from offset."""
    with _CHANGED:
        item = _agent_restore(agent_id, restore_id)
        if offset < 0 or offset > item.size:
            raise api_error(416, "invalid_offset", f"offset is from 0 to {item.size}.")
        item.state = SENDING
        item.last_activity = time.monotonic()
    with item.archive.open("rb") as handle:
        handle.seek(offset)
        data = handle.read(PART_BYTES)
    with _CHANGED:
        item.sent_bytes = max(item.sent_bytes, offset + len(data))
        item.last_activity = time.monotonic()
        _CHANGED.notify_all()
    return data


def _count(value: Any) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _listed(value: Any) -> list[dict[str, str]]:
    if not isinstance(value, list):
        return []
    found = []
    for item in value[:MAX_REPORTED]:
        if isinstance(item, dict):
            found.append({"path": str(item.get("path") or "")[:1024], "message": str(item.get("message") or "")[:512]})
    return found


def finish(agent_id: str, restore_id: str, report: Mapping[str, Any]) -> dict[str, Any]:
    """The agent says that it wrote the files, or why it could not."""
    with _CHANGED:
        item = _agent_restore(agent_id, restore_id)
        completed = str(report.get("status") or "") == "completed"
        item.report = {
            "files": _count(report.get("files")),
            "folders": _count(report.get("folders")),
            "bytes": _count(report.get("bytes")),
            "existing_count": _count(report.get("existing_count")),
            "existing": _listed(report.get("existing")),
            "failed_count": _count(report.get("failed_count")),
            "failed": _listed(report.get("failed")),
        }
        item.state = FINISHED if completed else FAILED
        item.message = str(report.get("message") or "")[:2000]
        item.last_activity = time.monotonic()
        _CHANGED.notify_all()
        return {"state": item.state, "message": item.message or None}


def _cancel(item: Restore, message: str) -> None:
    with _CHANGED:
        if item.state in OPEN_STATES:
            item.state = CANCELLED
            item.message = message
        _CHANGED.notify_all()


def _close(item: Restore) -> None:
    with _CHANGED:
        _RESTORES.pop(item.id, None)
        if item.state in OPEN_STATES:
            item.state = CANCELLED
        _CHANGED.notify_all()
    shutil.rmtree(item.folder, ignore_errors=True)


def reset_for_tests() -> None:
    with _CHANGED:
        items = list(_RESTORES.values())
    for item in items:
        _close(item)


# ---- the session ---------------------------------------------------------------------------------------------------


def _log_entry(level: str, message: str) -> dict[str, Any]:
    return {"timestamp": utc_now(), "level": level, "component": "file-restore", "message": message}


def _update(task_id: str, *, status: str | None = None, result: Mapping[str, Any] | None = None,
            log: str | None = None, level: str = "info") -> None:
    with TASK_LOCK:
        stored = TASKS.get(task_id)
        if stored is None:
            return
        task = dict(stored)
        if status is not None:
            task["status"] = status
        task["result"] = {**(task.get("result") if isinstance(task.get("result"), dict) else {}), **(result or {})}
        if log:
            task["logs"] = [*(task.get("logs") if isinstance(task.get("logs"), list) else []), _log_entry(level, log)]
        task["updated_at"] = utc_now()
        persist_task(task)


def normalize_target_folder(value: Any) -> str | None:
    """None for the files' own places; else a folder on one of the machine's drives, as a file backup's paths."""
    text = str(value or "").strip()
    if not text:
        return None
    text = text.replace("/", "\\")
    if len(text) == 2 and text[1] == ":":
        text += "\\"
    if not WINDOWS_PATH.match(text) or ".." in text.split("\\"):
        raise api_error(
            422, "invalid_argument",
            "target_folder is a folder on one of the machine's drives, such as D:\\Restore, without .. and not a share",
            field="target_folder",
        )
    return text.rstrip("\\") if len(text) > 3 else text


def start_restore(session_id: str, user: Mapping[str, Any], payload: Mapping[str, Any]) -> dict[str, Any]:
    """Sends the selection of a file-backup session to a machine's agent; answers with the new session of type
    file-restore."""
    from python.srv.services import flr_downloads, flr_sessions
    from python.srv.services.engine import session_records

    from .browse import ArchiveWorker

    items = flr_downloads.selection(payload.get("items"))
    target_folder = normalize_target_folder(payload.get("target_folder"))
    overwrite = bool(payload.get("overwrite"))
    live = flr_sessions._live(session_id, user)
    worker = live.worker
    if not isinstance(worker, ArchiveWorker):
        raise api_error(
            422, "flr_restore_not_supported",
            "Only the backup of a Windows machine with the agent can be restored to a machine from here; download "
            "the files of a VM instead", session_id=session_id,
        )
    agent_id = str(payload.get("agent_id") or worker.point.agent_id or "")
    agent = AGENTS.get(agent_id)
    if not isinstance(agent, dict):
        raise api_error(404, "agent_not_found", f"No machine with the agent has the ID {agent_id}", agent_id=agent_id)
    hostname = str(agent.get("hostname") or agent_id)

    folder = Path(tempfile.mkdtemp(prefix="abr-file-restore-"))
    try:
        target = folder / "restore.tar"
        with flr_sessions._using(session_id, user, {"request": "download", "filename": "restore.tar",
                                                     "format": "tar", "items": len(items), "bytes": 0}):
            tally = worker.plain_tar(items, target)
        digest = hashlib.sha256()
        with target.open("rb") as handle:
            for block in iter(lambda: handle.read(1 << 20), b""):
                digest.update(block)
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    item = Restore(
        id=str(uuid4()), agent_id=agent_id, task_id=str(uuid4()), folder=folder, size=target.stat().st_size,
        sha256=digest.hexdigest(), target_folder=target_folder, overwrite=overwrite,
    )
    owner = {"id": user.get("user_id"), "name": user.get("user_name")}
    where = f"below {target_folder}" if target_folder else "to their own places"
    selection = ", ".join(f"{entry.get('volume')}:{entry.get('path')}" for entry in items)
    persist_task({
        "id": item.task_id,
        "job_id": None,
        "task_type": TASK_TYPE,
        "hypervisor_id": None,
        "resource_type": "agent_machine",
        "resource_external_id": agent_id,
        "status": "running",
        "trigger": "manual",
        "owner": owner,
        "parameters": {
            "agent_id": agent_id,
            "agent_name": hostname,
            "vm_name": hostname,
            "point_id": worker.point.id,
            "source_agent_name": worker.point.agent_name,
            "repository_id": worker.point.repository.get("id"),
            "repository_name": worker.point.repository.get("name"),
            "target_folder": target_folder,
            "overwrite": overwrite,
            "items": items,
        },
        "result": {
            "progress": 0,
            "message": f"Waiting for the agent of {hostname}",
            "file_restore": {"files": tally.files, "folders": tally.folders, "bytes": tally.data_bytes,
                             "archive_bytes": item.size, "order_id": item.id},
        },
        "created_at": utc_now(),
        "updated_at": utc_now(),
        "logs": [_log_entry(
            "info",
            f"{owner['name'] or owner['id']} restores {tally.files} file(s) and {tally.folders} folder(s) of "
            f"{worker.point.agent_name}'s backup of {worker.point.created_at} to {hostname}, {where}, "
            f"{'replacing' if overwrite else 'keeping'} files that are there: {selection}",
        )],
    })
    with _CHANGED:
        _RESTORES[item.id] = item
        _CHANGED.notify_all()
    threading.Thread(target=_follow, args=(item, hostname), name=f"file-restore-{item.id[:8]}", daemon=True).start()
    return session_records.session_to_dto(dict(TASKS.get(item.task_id) or {}), include_logs=False)


def _cancel_requested(task_id: str) -> bool:
    task = TASKS.get(task_id) or {}
    return bool(task.get("cancel_requested")) or str(task.get("status") or "") in ("stopping", "stopped")


def _follow(item: Restore, hostname: str) -> None:
    """Follows the order until the agent finishes it, it is stopped, or the agent stays silent too long."""
    try:
        status, message, level = _wait(item, hostname)
    except Exception as exc:  # noqa: BLE001 - the session must end with the reason
        logger.exception("File restore %s failed", item.id)
        status, message, level = "failed", f"The restore failed: {exc}", "error"
    report = item.report
    _update(
        item.task_id,
        status=status,
        result={
            "progress": 100 if status == "completed" else None,
            "message": message,
            "finished_at": utc_now(),
            "processed_bytes": report.get("bytes"),
            "transferred_bytes": item.sent_bytes,
            "file_restore": {**((TASKS.get(item.task_id) or {}).get("result", {}).get("file_restore") or {}),
                             "report": report or None},
        },
        log=message,
        level=level,
    )
    for kind, label in (("existing", "left as it was, since it is there already"), ("failed", "not written")):
        listed = report.get(kind) or []
        if listed:
            _update(item.task_id, log=f"{report.get(f'{kind}_count')} file(s) {label}: "
                    + "; ".join(f"{entry['path']}{': ' + entry['message'] if entry.get('message') else ''}"
                                for entry in listed[:20]), level="warn")
    _close(item)


def _wait(item: Restore, hostname: str) -> tuple[str, str, str]:
    reported_sent = -1
    while True:
        with _CHANGED:
            _CHANGED.wait_for(lambda: item.state not in OPEN_STATES, timeout=WAIT_STEP_SECONDS)
            state, sent, idle = item.state, item.sent_bytes, time.monotonic() - item.last_activity
        if state == FINISHED:
            report = item.report
            existing = report.get("existing_count") or 0
            failed = report.get("failed_count") or 0
            text = (f"Restored {report.get('files')} file(s) and {report.get('folders')} folder(s) to {hostname}"
                    + (f"; {existing} left as they were" if existing else "")
                    + (f"; {failed} could not be written" if failed else ""))
            return ("completed", text, "warn" if failed else "info")
        if state == FAILED:
            return ("failed", f"The agent of {hostname} could not restore the files: {item.message or 'no reason'}",
                    "error")
        if state == CANCELLED:
            return ("stopped", item.message or "Stopped", "warn")
        if _cancel_requested(item.task_id):
            _cancel(item, "Stopped from the session list")
            continue
        if state == QUEUED and idle > PICKUP_TIMEOUT_SECONDS:
            _cancel(item, "")
            return ("failed", f"The agent of {hostname} did not take the restore within "
                              f"{PICKUP_TIMEOUT_SECONDS // 60} minutes: is the machine on, and its agent 1.2.0 or "
                              "later?", "error")
        if state == SENDING and idle > STALL_TIMEOUT_SECONDS:
            _cancel(item, "")
            return ("failed", f"The agent of {hostname} stopped fetching the files for "
                              f"{STALL_TIMEOUT_SECONDS // 60} minutes", "error")
        if sent != reported_sent:
            reported_sent = sent
            progress = 5 + int(85 * sent / item.size) if item.size else 5
            message = (f"Waiting for the agent of {hostname}" if state == QUEUED
                       else f"The agent of {hostname} fetched {sent} of {item.size} bytes")
            _update(item.task_id, result={"progress": progress if state == SENDING else 0, "message": message})
