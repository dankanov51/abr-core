# SPDX-License-Identifier: Apache-2.0
# Copyright © 2026 Norvitex OÜ (AltaStor.com)

"""Restoring a Windows machine's files: its stored backups listed as restore points, one opened in a file-level
restore session, browsed, searched and downloaded, and files sent back to the machine through its agent."""

from __future__ import annotations

import hashlib
import io
import tarfile
import time
import zipfile
from typing import Any
from unittest.mock import patch

from python.srv.core.storage_tool import FILE_BACKUP_FOLDER
from python.srv.services import flr_sessions, rbac
from python.srv.services.file_backup import restores

from .test_file_backup import AgentFileCase

STORED_AT = "20261220T220000Z"


def archive_bytes(entries: dict[str, bytes | None]) -> bytes:
    """A tar as the agent writes it: folders and files named after the drive and the folders."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for name, data in entries.items():
            info = tarfile.TarInfo(name)
            info.mtime = 1_766_000_000
            if data is None:
                info.type = tarfile.DIRTYPE
                tar.addfile(info)
            else:
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
    return out.getvalue()


class FileRestoreTests(AgentFileCase):
    def setUp(self) -> None:
        super().setUp()
        self.enterContext(patch.object(restores, "WAIT_STEP_SECONDS", 0.05))
        self.addCleanup(restores.reset_for_tests)
        self.addCleanup(self._close_sessions)
        self.job = self.create()
        folder = self.root / FILE_BACKUP_FOLDER
        folder.mkdir()
        self.archive = archive_bytes({
            "C/Users/": None,
            "C/Users/anna/": None,
            "C/Users/anna/report.txt": b"quarterly",
            "C/Users/anna/notes.log": b"log",
            "D/Data/big.bin": b"x" * 5000,
        })
        (folder / f"{self.job['id']}_{STORED_AT}.tar").write_bytes(self.archive)

    def _close_sessions(self) -> None:
        for live in list(flr_sessions.LIVE.values()):
            flr_sessions._end(live, "completed", "test ended")

    def api(self, method: str, path: str, **kwargs: Any):
        return self.client.request(method, f"/api/v1{path}", headers=self.headers(rbac.ADMINISTRATOR), **kwargs)

    def open_session(self) -> str:
        points = self.api("GET", f"/agents/{self.agent['agent_id']}/backups").json()["items"]
        response = self.api("POST", "/restore/files/sessions", json={"restore_point_id": points[0]["id"]})
        self.assertEqual(response.status_code, 200, response.text)
        session_id = response.json()["id"]
        self.wait_for(lambda: self.api("GET", f"/restore/files/sessions/{session_id}").json()["file_browse"]["state"]
                      == "ready")
        return session_id

    def test_the_machines_backups_are_its_restore_points(self) -> None:
        response = self.api("GET", f"/agents/{self.agent['agent_id']}/backups")
        self.assertEqual(response.status_code, 200, response.text)
        (point,) = response.json()["items"]
        self.assertEqual(point["id"], f"files:repo-files:{self.job['id']}_{STORED_AT}")
        self.assertEqual(point["created_at"], "2026-12-20T22:00:00Z")
        self.assertEqual(point["size_bytes"], len(self.archive))
        self.assertEqual(point["agent_name"], "FS01")
        self.assertEqual(point["repository_name"], "Files")
        self.assertEqual(self.api("GET", "/agents/nope/backups").status_code, 404)

    def test_a_backup_opens_for_browsing_searching_and_downloads(self) -> None:
        session_id = self.open_session()
        session = self.api("GET", f"/restore/files/sessions/{session_id}").json()
        self.assertEqual([v["drive"] for v in session["file_browse"]["volumes"]], ["C", "D"])
        listing = self.api("GET", f"/restore/files/sessions/{session_id}/entries",
                           params={"volume": "C", "path": "/Users/anna"}).json()
        self.assertEqual([e["name"] for e in listing["entries"]], ["notes.log", "report.txt"])
        self.assertEqual(listing["entries"][1]["size"], 9)
        found = self.api("POST", f"/restore/files/sessions/{session_id}/find",
                         json={"volume": "C", "path": "/", "pattern": "*.txt"}).json()
        self.assertEqual([m["path"] for m in found["matches"]], ["/Users/anna/report.txt"])
        size = self.api("POST", f"/restore/files/sessions/{session_id}/size",
                        json={"items": [{"volume": "C", "path": "/Users"}, {"volume": "D", "path": "/"}]}).json()
        self.assertEqual((size["files"], size["bytes"]), (3, 5012))
        self.assertEqual(self.api("GET", f"/restore/files/sessions/{session_id}/entries",
                                  params={"volume": "C", "path": "/nope"}).status_code, 404)
        link = self.api("POST", f"/restore/files/sessions/{session_id}/downloads",
                        json={"items": [{"volume": "C", "path": "/Users/anna"}]}).json()
        self.assertEqual(link["format"], "zip")
        download = self.client.get(link["url"])
        self.assertEqual(download.status_code, 200, download.text[:200])
        with zipfile.ZipFile(io.BytesIO(download.content)) as archive:
            self.assertEqual(archive.read("C/Users/anna/report.txt"), b"quarterly")

    def agent_fetch(self, order: dict[str, Any]) -> bytes:
        data = b""
        while len(data) < order["size"]:
            response = self.client.post(f"/agent/v1/restores/{order['id']}/data", json={
                "agent_id": self.agent["agent_id"], "agent_key": self.agent["agent_key"], "offset": len(data)})
            self.assertEqual(response.status_code, 200, response.text)
            data += response.content
        return data

    def test_files_go_back_to_the_machine_through_its_agent(self) -> None:
        session_id = self.open_session()
        response = self.api("POST", f"/restore/files/sessions/{session_id}/restores", json={
            "items": [{"volume": "C", "path": "/Users/anna/report.txt"}, {"volume": "D", "path": "/Data"}],
            "target_folder": "E:/Restore/",
        })
        self.assertEqual(response.status_code, 200, response.text)
        task_id = response.json()["id"]
        self.assertEqual(response.json()["type"], "file-restore")
        order = self.order()
        self.assertEqual(order["type"], "file-restore")
        self.assertEqual(order["target_folder"], "E:\\Restore")
        self.assertFalse(order["overwrite"])
        data = self.agent_fetch(order)
        self.assertEqual(hashlib.sha256(data).hexdigest(), order["sha256"])
        with tarfile.open(fileobj=io.BytesIO(data)) as tar:
            self.assertEqual(sorted(tar.getnames()), ["C/Users/anna/report.txt", "D/Data", "D/Data/big.bin"])
            self.assertEqual(tar.extractfile("C/Users/anna/report.txt").read(), b"quarterly")
        finish = self.client.post(f"/agent/v1/restores/{order['id']}/finish", json={
            "agent_id": self.agent["agent_id"], "agent_key": self.agent["agent_key"], "status": "completed",
            "files": 1, "folders": 1, "bytes": 5000, "existing_count": 1,
            "existing": [{"path": "E:\\Restore\\C\\Users\\anna\\report.txt"}]})
        self.assertEqual(finish.json()["state"], "finished", finish.text)
        task = self.wait_for(lambda: (t := self.api("GET", f"/sessions/{task_id}").json())["state"] == "completed"
                             and t)
        self.assertIn("1 left as they were", task["message"])
        self.assertEqual(task["file_restore"]["report"]["existing_count"], 1)
        self.assertEqual(self.report(), [])

    def test_a_restore_is_refused_to_a_share_or_without_the_right(self) -> None:
        session_id = self.open_session()
        items = [{"volume": "C", "path": "/Users"}]
        for target in ("\\\\server\\share", "C:\\..\\Windows", "Restore"):
            response = self.api("POST", f"/restore/files/sessions/{session_id}/restores",
                                json={"items": items, "target_folder": target})
            self.assertEqual(response.status_code, 422, (target, response.text))
        response = self.client.post(f"/api/v1/restore/files/sessions/{session_id}/restores",
                                    json={"items": items}, headers=self.headers(rbac.AUDITOR))
        self.assertEqual(response.status_code, 403)

    def test_a_restore_the_agent_does_not_take_is_stopped_from_the_session(self) -> None:
        session_id = self.open_session()
        task_id = self.api("POST", f"/restore/files/sessions/{session_id}/restores",
                           json={"items": [{"volume": "C", "path": "/Users"}]}).json()["id"]
        stop = self.api("POST", f"/sessions/{task_id}/stop")
        self.assertIn(stop.status_code, (200, 202), stop.text)
        self.wait_for(lambda: self.api("GET", f"/sessions/{task_id}").json()["state"] in ("stopped", "failed"))
        time.sleep(0.1)
        self.assertEqual(self.report(), [])

