# SPDX-License-Identifier: Apache-2.0
# Copyright © 2026 Norvitex OÜ (AltaStor.com)

"""The orders this server has for its agents, and the archives they send back.

An order lives as long as the session that made it: the session waits for it here while the agent works, and closes
it when it ends. Orders are kept in memory only: a session does not outlive a restart of the server either.

An order is queued until the agent's next report hands it over, receiving while the agent sends the parts of its
archive, and then finished or failed by the agent's own word, or cancelled when its session is stopped.
The parts come in order, each with its index; a part sent again after a lost answer is taken once.
"""

from __future__ import annotations

import hashlib
import shutil
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import uuid4

from python.srv.services.api_errors import api_error

ORDER_TYPE = "file-backup"
# The size of the parts the agent sends; the server takes up to MAX_PART_BYTES
PART_BYTES = 8 * 1024 * 1024
MAX_PART_BYTES = 32 * 1024 * 1024
MAX_SKIPPED = 200

QUEUED = "queued"
RECEIVING = "receiving"
FINISHED = "finished"
FAILED = "failed"
CANCELLED = "cancelled"
OPEN_STATES = (QUEUED, RECEIVING)


@dataclass
class Order:
    id: str
    agent_id: str
    job_id: str
    task_id: str
    paths: list[str]
    excludes: list[str]
    folder: Path
    # full, incremental or differential for a job that is not in full mode; empty for one that is
    mode: str = ""
    base_size: int = 0
    base_sha256: str = ""
    state: str = QUEUED
    handed_over: int = 0
    next_index: int = 0
    received_bytes: int = 0
    last_part_digest: str = ""
    last_part_size: int = 0
    last_activity: float = field(default_factory=time.monotonic)
    report: dict[str, Any] = field(default_factory=dict)
    message: str = ""
    digest: Any = field(default_factory=hashlib.sha256)

    @property
    def archive(self) -> Path:
        return self.folder / "archive.tar"

    @property
    def base(self) -> Path:
        """The index of the backup that this one builds on, as the agent fetches it."""
        return self.folder / "base.index"

    def as_order(self) -> dict[str, Any]:
        """The order as the agent reads it in the answer to its report.

        With a mode the agent ends its archive with the list of changes (chain.CHANGES_MEMBER); with a base it
        fetches that index and sends only what changed since. Agents before 1.3.0 know neither and send everything."""
        order: dict[str, Any] = {
            "id": self.id,
            "type": ORDER_TYPE,
            "paths": list(self.paths),
            "excludes": list(self.excludes),
            "part_bytes": PART_BYTES,
        }
        if self.mode:
            order["mode"] = self.mode
        if self.base_sha256:
            order["base"] = {"size": self.base_size, "sha256": self.base_sha256}
        return order


_CHANGED = threading.Condition()
_ORDERS: dict[str, Order] = {}


def open_order(
    *,
    agent_id: str,
    job_id: str,
    task_id: str,
    paths: list[str],
    excludes: list[str],
    mode: str = "",
    base_index: tuple[Path, int, str] | None = None,
) -> Order:
    """Open an order for an agent; base_index is the index of the backup that an incremental or differential builds on:
    the unpacked file, which the order takes over, its size and its SHA-256."""
    folder = Path(tempfile.mkdtemp(prefix="abr-file-backup-"))
    order = Order(
        id=str(uuid4()),
        agent_id=agent_id,
        job_id=job_id,
        task_id=task_id,
        paths=list(paths),
        excludes=list(excludes),
        folder=folder,
        mode=mode,
    )
    order.archive.touch()
    if base_index is not None:
        unpacked, order.base_size, order.base_sha256 = base_index
        shutil.move(unpacked, order.base)
    with _CHANGED:
        _ORDERS[order.id] = order
        _CHANGED.notify_all()
    return order


def close_order(order: Order) -> None:
    """Forget the order and remove what it received; a part still coming in is refused from now on."""
    with _CHANGED:
        _ORDERS.pop(order.id, None)
        if order.state in OPEN_STATES:
            order.state = CANCELLED
        _CHANGED.notify_all()
    shutil.rmtree(order.folder, ignore_errors=True)


def cancel_order(order: Order, message: str) -> None:
    with _CHANGED:
        if order.state in OPEN_STATES:
            order.state = CANCELLED
            order.message = message
        _CHANGED.notify_all()


def orders_for(agent_id: str) -> list[dict[str, Any]]:
    """The queued orders of an agent, which its report answers with. An order stays queued until the agent's first
    part, so an agent that restarted before it began gets it again."""
    with _CHANGED:
        found = [order for order in _ORDERS.values() if order.agent_id == agent_id and order.state == QUEUED]
        for order in found:
            order.handed_over += 1
            order.last_activity = time.monotonic()
        _CHANGED.notify_all()
        return [order.as_order() for order in found]


def _agent_order(agent_id: str, order_id: str) -> Order:
    order = _ORDERS.get(order_id)
    if order is None or order.agent_id != agent_id:
        raise api_error(
            404,
            "order_not_found",
            "This server has no such order for the agent: its session ended, or the server was restarted.",
            id=order_id,
        )
    if order.state == CANCELLED:
        raise api_error(409, "order_cancelled", order.message or "The session of this order was stopped.", id=order_id)
    if order.state not in OPEN_STATES:
        raise api_error(409, "order_closed", f"The order is already {order.state}.", id=order_id)
    return order


def receive_part(agent_id: str, order_id: str, index: int, data: bytes) -> dict[str, Any]:
    """Append a part of the archive. The part before the expected one again is a retry and is taken once."""
    if len(data) > MAX_PART_BYTES:
        raise api_error(413, "part_too_large", f"A part holds at most {MAX_PART_BYTES} bytes.")
    with _CHANGED:
        order = _agent_order(agent_id, order_id)
        digest = hashlib.sha256(data).hexdigest()
        if index == order.next_index - 1 and digest == order.last_part_digest and len(data) == order.last_part_size:
            order.last_activity = time.monotonic()
            return {"received_bytes": order.received_bytes, "next_index": order.next_index}
        if index != order.next_index:
            raise api_error(
                409,
                "part_out_of_order",
                f"Part {index} came where part {order.next_index} was expected; the backup starts again with the "
                "next order.",
                expected=order.next_index,
            )
        with order.archive.open("ab") as archive:
            archive.write(data)
        order.digest.update(data)
        order.state = RECEIVING
        order.next_index += 1
        order.received_bytes += len(data)
        order.last_part_digest = digest
        order.last_part_size = len(data)
        order.last_activity = time.monotonic()
        _CHANGED.notify_all()
        return {"received_bytes": order.received_bytes, "next_index": order.next_index}


def read_base(agent_id: str, order_id: str, offset: int) -> bytes:
    """Up to PART_BYTES, from offset, of the index of the backup that the order builds on."""
    with _CHANGED:
        order = _agent_order(agent_id, order_id)
        if not order.base_sha256:
            raise api_error(404, "order_without_base", "This order builds on no earlier backup.", id=order_id)
        if offset < 0 or offset > order.base_size:
            raise api_error(416, "invalid_offset", f"offset is from 0 to {order.base_size}.")
        order.last_activity = time.monotonic()
        with order.base.open("rb") as index:
            index.seek(offset)
            return index.read(PART_BYTES)


def _skipped(value: Any) -> list[dict[str, str]]:
    found = []
    for entry in value if isinstance(value, list) else []:
        if isinstance(entry, dict):
            found.append({"path": str(entry.get("path") or "")[:1024], "message": str(entry.get("message") or "")[:512]})
        if len(found) >= MAX_SKIPPED:
            break
    return found


def _count(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def finish(agent_id: str, order_id: str, report: dict[str, Any]) -> dict[str, Any]:
    """The agent's word that the order is done, or failed. A done order whose archive does not match what the
    agent says it sent fails."""
    with _CHANGED:
        order = _agent_order(agent_id, order_id)
        status = str(report.get("status") or "")
        summary = {
            "files": _count(report.get("files")),
            "folders": _count(report.get("folders")),
            "bytes": _count(report.get("bytes")),
            "skipped_count": _count(report.get("skipped_count")),
            "skipped": _skipped(report.get("skipped")),
            # Whether the archive holds only what changed since the order's base, and what the agent left out for it
            "used_base": report.get("used_base") is True and bool(order.base_sha256),
            "unchanged": _count(report.get("unchanged")),
            "removed": _count(report.get("removed")),
            "archive_bytes": _count(report.get("archive_bytes")),
            "archive_sha256": str(report.get("archive_sha256") or "").lower(),
        }
        order.report = summary
        order.last_activity = time.monotonic()
        if status == "completed":
            actual = order.digest.hexdigest()
            if summary["archive_bytes"] != order.received_bytes or summary["archive_sha256"] != actual:
                order.state = FAILED
                order.message = (
                    f"The archive the server received ({order.received_bytes} bytes) is not the one the agent sent "
                    f"({summary['archive_bytes']} bytes): the backup is not kept"
                )
            else:
                order.state = FINISHED
        else:
            order.state = FAILED
            order.message = str(report.get("message") or "The agent gave no reason")[:2000]
        _CHANGED.notify_all()
        return {"state": order.state, "message": order.message or None}


def wait(order: Order, seconds: float) -> None:
    """Wait until the order changes, or for seconds."""
    with _CHANGED:
        _CHANGED.wait(timeout=seconds)


def reset_for_tests() -> None:
    with _CHANGED:
        orders = list(_ORDERS.values())
        _ORDERS.clear()
    for order in orders:
        shutil.rmtree(order.folder, ignore_errors=True)
