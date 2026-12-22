# SPDX-License-Identifier: Apache-2.0
# Copyright © 2026 Norvitex OÜ (AltaStor.com)

"""File-backup jobs of Windows agents, end to end through the API: the job is made and started, the agent gets the
order with its report, sends the archive in parts, and the server stores it in the repository."""

from __future__ import annotations

import hashlib
import json
import tempfile
import time
from pathlib import Path
from typing import Any
from unittest.mock import patch

from python.srv.core.mongo_db_wrapper import AGENT_TOKENS, AGENTS, JOBS, REPOSITORIES, TASKS
from python.srv.core.storage_tool import FILE_BACKUP_FOLDER
from python.srv.services import rbac
from python.srv.services.file_backup import job as file_backup_job
from python.srv.services.file_backup import orders
from python.tests.srv.rbac.rbac_case import RbacApiCase

from .test_agents_api import MACHINE


class FolderStorage:
    def save(self, repository: dict[str, Any], abr_path: str, name: str, text: str, *, source=None, create_folder=False, **_) -> None:
        if create_folder:
            Path(abr_path).mkdir(exist_ok=True)
        (Path(abr_path) / f"{name}.abrm").write_bytes(Path(source).read_bytes())

    def names(self, repository: dict[str, Any], abr_path: str | None = None, **_: Any):
        return [], sorted(path.name for path in Path(abr_path).glob("*.abrm"))

    def remove(self, repository: dict[str, Any], abr_path: str, name: str, **_: Any) -> None:
        (Path(abr_path) / f"{name}.abrm").unlink()


class AgentFileCase(RbacApiCase):
    """A machine with the agent signed up and a folder repository; the agent's side and the console's."""

    def setUp(self) -> None:
        super().setUp()
        for table in (AGENTS, AGENT_TOKENS, TASKS):
            table.clear()
            self.addCleanup(table.clear)
        self.addCleanup(orders.reset_for_tests)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        REPOSITORIES["repo-files"] = {"id": "repo-files", "name": "Files", "type": "local", "path": str(self.root)}
        self.addCleanup(REPOSITORIES.pop, "repo-files", None)
        # A folder repository needs no disk tool: calling it fails the test
        refuse = patch.object(file_backup_job, "save_metadata", side_effect=AssertionError("disk tool used"))
        self.enterContext(refuse)
        self.enterContext(patch.object(file_backup_job, "WAIT_STEP_SECONDS", 0.05))
        token = self.client.post(
            "/api/v1/agents/registration-tokens", json={}, headers=self.headers(rbac.ADMINISTRATOR)
        ).json()["token"]
        self.agent = self.client.post("/agent/v1/register", json={**MACHINE, "token": token}).json()

    # ---- the agent's side ------------------------------------------------------------------------------------

    def report(self) -> list[dict[str, Any]]:
        response = self.client.post(
            "/agent/v1/heartbeat",
            json={"agent_id": self.agent["agent_id"], "agent_key": self.agent["agent_key"], "hostname": self.agent.get("hostname", "FS01")},
        )
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["orders"]

    def send_part(self, order_id: str, index: int, data: bytes, key: str | None = None):
        header = json.dumps({"agent_id": self.agent["agent_id"], "agent_key": key or self.agent["agent_key"], "index": index})
        return self.client.post(
            f"/agent/v1/orders/{order_id}/parts",
            content=header.encode() + b"\n" + data,
            headers={"Content-Type": "application/octet-stream"},
        )

    def finish(self, order_id: str, archive: bytes, **report: Any):
        body = {
            "agent_id": self.agent["agent_id"],
            "agent_key": self.agent["agent_key"],
            "status": "completed",
            "files": 2,
            "folders": 1,
            "bytes": 9,
            "archive_bytes": len(archive),
            "archive_sha256": hashlib.sha256(archive).hexdigest(),
            **report,
        }
        return self.client.post(f"/agent/v1/orders/{order_id}/finish", json=body)

    # ---- the console's side ----------------------------------------------------------------------------------

    def create(self, **body: Any) -> dict[str, Any]:
        payload = {
            "name": "FS01 files",
            "agent_id": self.agent["agent_id"],
            "paths": ["C:\\Users", "d:\\Data\\"],
            "excludes": "*.tmp;C:\\Users\\*\\AppData",
            "repo": "Files",
            **body,
        }
        response = self.client.post("/api/v1/jobs/file-backup", json=payload, headers=self.headers(rbac.ADMINISTRATOR))
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def start(self, job_id: str) -> str:
        response = self.client.post(f"/api/v1/jobs/{job_id}/start", json={}, headers=self.headers(rbac.ADMINISTRATOR))
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["items"][0]["id"]

    def wait_for(self, condition, seconds: float = 10.0):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            value = condition()
            if value:
                return value
            time.sleep(0.05)
        self.fail("timed out")

    def order(self) -> dict[str, Any]:
        found: list[dict[str, Any]] = []
        return self.wait_for(lambda: found.extend(self.report()) or (found[0] if found else None))

    def ended(self, job_id: str) -> dict[str, Any]:
        return self.wait_for(
            lambda: next(
                (t for t in TASKS.values() if t.get("job_id") == job_id and t["status"] in ("completed", "failed", "stopped")),
                None,
            )
        )


class FileBackupTests(AgentFileCase):

    def test_a_job_names_the_machine_its_folders_and_the_repository(self) -> None:
        job = self.create()
        self.assertEqual(job["job_type"], "file-backup")
        settings = job["file_backup"]
        self.assertEqual(settings["agent"], {"id": self.agent["agent_id"], "name": "FS01"})
        self.assertEqual(settings["repository"]["name"], "Files")
        self.assertEqual(settings["paths"], ["C:\\Users", "D:\\Data"])
        self.assertEqual(settings["excludes"], ["*.tmp", "C:\\Users\\*\\AppData"])
        self.assertEqual(settings["keep"], 14)
        self.assertEqual(job["inventory"]["name"], "FS01")
        self.assertEqual(job["schedule"]["time"] if isinstance(job["schedule"], dict) else None, "22:00")

    def test_a_job_is_refused_without_a_machine_folders_or_a_file_repository(self) -> None:
        for body, code in (
            ({"agent_id": "nope"}, 404),
            ({"paths": []}, 422),
            ({"paths": ["\\\\server\\share"]}, 422),
            ({"paths": ["C:\\..\\Windows"]}, 422),
            ({"repo": None, "repo_id": None}, 422),
        ):
            payload = {"name": "x", "agent_id": self.agent["agent_id"], "paths": ["C:\\Data"], "repo": "Files", **body}
            response = self.client.post("/api/v1/jobs/file-backup", json=payload, headers=self.headers(rbac.ADMINISTRATOR))
            self.assertEqual(response.status_code, code, (body, response.text))

    def test_an_auditor_cannot_make_a_job(self) -> None:
        response = self.client.post(
            "/api/v1/jobs/file-backup",
            json={"name": "x", "agent_id": self.agent["agent_id"], "paths": ["C:\\Data"], "repo": "Files"},
            headers=self.headers(rbac.AUDITOR),
        )
        self.assertEqual(response.status_code, 403)

    def test_a_run_has_the_agent_send_the_archive_and_stores_it(self) -> None:
        job = self.create(keep=1)
        self.start(job["id"])
        order = self.order()
        self.assertEqual(order["type"], "file-backup")
        self.assertEqual(order["paths"], ["C:\\Users", "D:\\Data"])
        self.assertEqual(order["excludes"], ["*.tmp", "C:\\Users\\*\\AppData"])
        archive = b"first part" + b"second part"
        self.assertEqual(self.send_part(order["id"], 0, b"first part").status_code, 200)
        # A retry of the same part after a lost answer is taken once
        self.assertEqual(self.send_part(order["id"], 0, b"first part").json()["received_bytes"], 10)
        self.assertEqual(self.send_part(order["id"], 1, b"second part").json()["next_index"], 2)
        self.assertEqual(self.send_part(order["id"], 5, b"x").status_code, 409)
        response = self.finish(
            order["id"], archive, skipped_count=1, skipped=[{"path": "C:\\Users\\a\\NTUSER.DAT", "message": "in use"}]
        )
        self.assertEqual(response.json()["state"], "finished", response.text)
        task = self.ended(job["id"])
        self.assertEqual(task["status"], "completed", task.get("result"))
        stored = list((self.root / FILE_BACKUP_FOLDER).glob("*.tar"))
        self.assertEqual(len(stored), 1)
        self.assertEqual(stored[0].read_bytes(), archive)
        self.assertTrue(stored[0].name.startswith(job["id"] + "_"))
        self.assertIn("NTUSER.DAT", json.dumps(task.get("warnings")))
        last = self.client.get(f"/api/v1/jobs/{job['id']}", headers=self.headers(rbac.AUDITOR)).json()
        self.assertEqual(last["file_backup"]["last_result"]["files"], 2)
        # The order is gone with its session
        self.assertEqual(self.report(), [])

    def test_older_backups_beyond_keep_are_removed(self) -> None:
        job = self.create(keep=1)
        folder = self.root / FILE_BACKUP_FOLDER
        folder.mkdir()
        (folder / f"{job['id']}_20200101T000000Z.tar").write_bytes(b"old")
        (folder / "11111111-1111-1111-1111-111111111111_20200101T000000Z.tar").write_bytes(b"another job")
        self.start(job["id"])
        order = self.order()
        self.send_part(order["id"], 0, b"new")
        self.finish(order["id"], b"new")
        self.assertEqual(self.ended(job["id"])["status"], "completed")
        self.assertEqual(
            sorted(path.name.split("_")[0] for path in folder.glob("*.tar")),
            sorted([job["id"], "11111111-1111-1111-1111-111111111111"]),
        )

    def test_an_s3_repository_takes_the_archive_through_the_disk_tool(self) -> None:
        REPOSITORIES["repo-s3"] = {"id": "repo-s3", "name": "Cloud", "type": "s3", "s3": {"bucket": "b", "prefix": "p"}}
        self.addCleanup(REPOSITORIES.pop, "repo-s3", None)
        storage = FolderStorage()
        saved: list[str] = []
        self.enterContext(patch.object(file_backup_job, "save_metadata", lambda repository, where, name, text, **_: saved.append((where, name))))
        self.enterContext(patch.object(file_backup_job, "list_repository_names", lambda *a, **k: ([], [f"{n}.abrm" for _, n in saved])))
        job = self.create(repo="Cloud")
        self.start(job["id"])
        order = self.order()
        self.send_part(order["id"], 0, b"data")
        self.finish(order["id"], b"data")
        task = self.ended(job["id"])
        self.assertEqual(task["status"], "completed", task.get("result"))
        self.assertEqual(len(saved), 1)
        self.assertTrue(saved[0][0].endswith(FILE_BACKUP_FOLDER))
        del storage

    def test_an_archive_that_does_not_match_fails_the_run(self) -> None:
        job = self.create()
        self.start(job["id"])
        order = self.order()
        self.send_part(order["id"], 0, b"data")
        self.assertEqual(self.finish(order["id"], b"other").json()["state"], "failed")
        task = self.ended(job["id"])
        self.assertEqual(task["status"], "failed")
        self.assertFalse((self.root / FILE_BACKUP_FOLDER).exists())

    def test_a_failure_reported_by_the_agent_fails_the_run(self) -> None:
        job = self.create()
        self.start(job["id"])
        order = self.order()
        self.finish(order["id"], b"", status="failed", message="C:\\Users cannot be read")
        task = self.ended(job["id"])
        self.assertEqual(task["status"], "failed")
        self.assertIn("C:\\Users cannot be read", task["result"]["message"])

    def test_a_stopped_session_cancels_the_order(self) -> None:
        job = self.create()
        session_id = self.start(job["id"])
        order = self.order()
        self.send_part(order["id"], 0, b"data")
        response = self.client.post(f"/api/v1/sessions/{session_id}/stop", json={}, headers=self.headers(rbac.ADMINISTRATOR))
        self.assertIn(response.status_code, (200, 202), response.text)
        self.assertEqual(self.ended(job["id"])["status"], "stopped")
        self.assertIn(self.send_part(order["id"], 1, b"more").status_code, (404, 409))

    def test_parts_need_the_agent_key(self) -> None:
        job = self.create()
        self.start(job["id"])
        order = self.order()
        self.assertEqual(self.send_part(order["id"], 0, b"data", key="abra_wrong").status_code, 401)
        response = self.client.post(f"/agent/v1/orders/{order['id']}/parts", content=b"no header")
        self.assertEqual(response.status_code, 400)
        self.finish(order["id"], b"", status="failed", message="given up")
        self.ended(job["id"])

    def test_an_agent_that_never_takes_the_order_fails_the_run(self) -> None:
        with patch.object(file_backup_job, "PICKUP_TIMEOUT_SECONDS", 0):
            job = self.create()
            self.start(job["id"])
            task = self.ended(job["id"])
        self.assertEqual(task["status"], "failed")
        self.assertIn("did not report in", task["result"]["message"])
        self.assertTrue(JOBS[job["id"]])
