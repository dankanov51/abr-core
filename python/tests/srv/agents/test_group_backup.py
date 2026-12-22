# SPDX-License-Identifier: Apache-2.0
# Copyright © 2026 Norvitex OÜ (AltaStor.com)

"""Jobs with several machines, or none yet: file-backup jobs of many Windows machines, and backup jobs that back up
Windows machines beside their VMs."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import patch

from python.srv.core.job_scheduler import JobScheduler
from python.srv.core.mongo_db_wrapper import AGENTS, HYPERVISORS, JOBS, REPOSITORIES, RESOURCES_BY_HV, TASKS
from python.srv.core.storage_tool import FILE_BACKUP_FOLDER
from python.srv.services import rbac
from python.srv.services.engine import job_records
from python.srv.services.file_backup import points

from .test_agents_api import MACHINE
from .test_file_backup import AgentFileCase


class GroupCase(AgentFileCase):
    def setUp(self) -> None:
        super().setUp()
        self.first = self.agent
        self.second = self.sign_up("FS02")
        for table in (HYPERVISORS, RESOURCES_BY_HV):
            self.addCleanup(table.pop, "hv-1", None)

    def sign_up(self, hostname: str) -> dict[str, Any]:
        token = self.client.post(
            "/api/v1/agents/registration-tokens", json={}, headers=self.headers(rbac.ADMINISTRATOR)
        ).json()["token"]
        body = {**MACHINE, "machine_id": f"machine-{hostname}", "hostname": hostname, "token": token}
        response = self.client.post("/agent/v1/register", json=body)
        self.assertEqual(response.status_code, 200, response.text)
        return {**response.json(), "hostname": hostname}

    def add_vms(self, *names: str) -> None:
        HYPERVISORS["hv-1"] = {"id": "hv-1", "name": "Lab", "kind": "mock"}
        RESOURCES_BY_HV["hv-1"] = {
            ("virtual_machine", name): {"external_id": name, "resource_type": "virtual_machine", "name": name, "payload": {}}
            for name in names
        }

    def request(self, method: str, path: str, body: dict[str, Any] | None = None, status: int = 200) -> dict[str, Any]:
        response = self.client.request(method, f"/api/v1{path}", json=body, headers=self.headers(rbac.ADMINISTRATOR))
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def ids(self, *agents: dict[str, Any]) -> list[str]:
        return [agent["agent_id"] for agent in agents]

    def back_up(self, agent: dict[str, Any], data: bytes) -> dict[str, Any]:
        """One machine's agent takes its order and sends data."""
        self.agent = agent
        order = self.order()
        self.assertEqual(self.send_part(order["id"], 0, data).status_code, 200)
        self.assertEqual(self.finish(order["id"], data).json()["state"], "finished")
        return order

    def all_ended(self, count: int) -> list[dict[str, Any]]:
        def ended() -> list[dict[str, Any]] | None:
            tasks = list(TASKS.values())
            return tasks if len(tasks) == count and all(t["status"] in ("completed", "failed") for t in tasks) else None

        return self.wait_for(ended)

    def stored(self) -> dict[str, bytes]:
        return {path.name.split("_")[0]: path.read_bytes() for path in (self.root / FILE_BACKUP_FOLDER).glob("*.tar")}

    def make_due(self, job_id: str) -> None:
        past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
        JOBS[job_id] = {**JOBS[job_id], "next_incremental_run_at": past}


class FileGroupTests(GroupCase):
    def group(self, *agents: dict[str, Any], **body: Any) -> dict[str, Any]:
        return self.create(name="Servers", agent_id=None, agent_ids=self.ids(*agents), **body)

    def test_a_run_backs_up_every_machine_into_backups_of_its_own(self) -> None:
        job = self.group(self.first, self.second, keep=1)
        self.assertEqual([entry["name"] for entry in job["file_backup"]["agents"]], ["FS01", "FS02"])
        started = self.request("POST", f"/jobs/{job['id']}/start", {})
        self.assertEqual(len(started["items"]), 2)
        self.back_up(self.second, b"of the second")
        self.back_up(self.first, b"of the first")
        self.assertEqual({task["status"] for task in self.all_ended(2)}, {"completed"})
        stored = self.stored()
        self.assertEqual(stored[job["id"]], b"of the first")
        self.assertEqual(sorted(stored.values()), [b"of the first", b"of the second"])
        job = self.request("GET", f"/jobs/{job['id']}")
        self.assertTrue(all(entry["last_result"] for entry in job["file_backup"]["agents"]))
        self.assertEqual((job["last_run"]["vm_count"], job["last_run"]["succeeded"]), (2, 2))
        for agent, name in ((self.first, "FS01"), (self.second, "FS02")):
            found = self.request("GET", f"/agents/{agent['agent_id']}/backups")["items"]
            self.assertEqual([point["agent_name"] for point in found], [name])
            self.assertEqual(points.resolve_point(found[0]["id"]).agent_id, agent["agent_id"])

    def test_a_job_without_machines_is_made_waits_and_gets_them_later(self) -> None:
        job = self.group()
        self.assertEqual(job["file_backup"]["agents"], [])
        answer = self.request("POST", f"/jobs/{job['id']}/start", {}, status=409)
        self.assertIn("no machine to back up", str(answer))
        self.make_due(job["id"])
        JobScheduler()._dispatch_due_jobs()
        self.assertEqual(TASKS, {})
        self.assertGreater(JOBS[job["id"]]["next_incremental_run_at"], datetime.now(timezone.utc).isoformat())
        job = self.request("PATCH", f"/jobs/{job['id']}", {"agent_ids": self.ids(self.first, self.second)})
        self.assertEqual(len(job["file_backup"]["agents"]), 2)
        self.make_due(job["id"])
        JobScheduler()._dispatch_due_jobs()
        self.assertEqual(len(JOBS[job["id"]]["last_run"]["session_ids"]), 2)

    def test_a_machine_taken_out_keeps_its_backups_and_finds_them_again(self) -> None:
        job = self.group(self.first, self.second)
        self.request("POST", f"/jobs/{job['id']}/start", {})
        self.back_up(self.first, b"1")
        self.back_up(self.second, b"2")
        self.all_ended(2)
        self.request("PATCH", f"/jobs/{job['id']}", {"agent_ids": self.ids(self.second)})
        point = self.request("GET", f"/agents/{self.first['agent_id']}/backups")["items"][0]
        self.assertEqual(points.resolve_point(point["id"]).agent_name, "FS01")
        third = self.sign_up("FS03")
        self.request("PATCH", f"/jobs/{job['id']}", {"agent_ids": self.ids(third, self.second, self.first)})
        sets = {entry["name"]: entry["set_id"] for entry in JOBS[job["id"]]["file_backup"]["agents"]}
        self.assertEqual(sets["FS01"], job["id"])
        self.assertEqual(len(set(sets.values())), 3)

    def test_a_job_from_when_it_had_one_machine_goes_on(self) -> None:
        job = self.group(self.first)
        stored = dict(JOBS[job["id"]])
        settings = {key: value for key, value in stored["file_backup"].items() if key not in ("agents", "former_agents")}
        old = {"at": "2026-12-01T22:00:00Z", "name": f"{job['id']}_20261201T220000Z", "size_bytes": 5}
        JOBS[job["id"]] = {**stored, "file_backup": {**settings, "agent_id": self.first["agent_id"], "agent_name": "FS01", "last_result": old}}
        view = self.request("GET", f"/jobs/{job['id']}")["file_backup"]
        self.assertEqual((view["agent"]["name"], view["last_result"]["name"]), ("FS01", old["name"]))
        self.request("PATCH", f"/jobs/{job['id']}", {"agent_ids": self.ids(self.first, self.second)})
        self.request("POST", f"/jobs/{job['id']}/start", {})
        self.back_up(self.first, b"1")
        self.back_up(self.second, b"2")
        self.all_ended(2)
        self.assertEqual(self.stored()[job["id"]], b"1")

    def test_a_machine_gone_from_the_inventory_can_stay_and_be_taken_out(self) -> None:
        job = self.group(self.first, self.second)
        AGENTS.pop(self.second["agent_id"])
        kept = self.request("PATCH", f"/jobs/{job['id']}", {"agent_ids": self.ids(self.first, self.second), "keep": 3})
        self.assertEqual([entry["name"] for entry in kept["file_backup"]["agents"]], ["FS01", "FS02"])
        left = self.request("PATCH", f"/jobs/{job['id']}", {"agent_ids": self.ids(self.first)})
        self.assertEqual(len(left["file_backup"]["agents"]), 1)
        self.request("PATCH", f"/jobs/{job['id']}", {"agent_ids": ["nope"]}, status=404)


class MixedGroupTests(GroupCase):
    def mixed(self, status: int = 200, **body: Any) -> dict[str, Any]:
        payload = {"name": "Group", "repo": "Files", "backup_mode": "incremental", "schedule": {"type": "daily", "time": "22:00"}, **body}
        return self.request("POST", "/jobs", payload, status=status)

    def files(self, *agents: dict[str, Any], **body: Any) -> dict[str, Any]:
        return {"agent_ids": self.ids(*agents), "paths": ["C:\\Users"], **body}

    def test_a_plan_is_made_before_there_is_anything_to_back_up(self) -> None:
        job = self.mixed()
        self.assertEqual((job["vm_ids"], job["inventory"]["id"], job["file_backup"]), ([], None, None))
        self.request("POST", f"/jobs/{job['id']}/start", {}, status=409)
        self.make_due(job["id"])
        JobScheduler()._dispatch_due_jobs()
        self.assertEqual(TASKS, {})
        self.assertGreater(JOBS[job["id"]]["next_incremental_run_at"], datetime.now(timezone.utc).isoformat())
        self.add_vms("vm-1", "vm-2")
        self.request("PATCH", f"/jobs/{job['id']}", {"vms": ["vm-1"]}, status=422)
        job = self.request(
            "PATCH", f"/jobs/{job['id']}",
            {"vms": ["vm-1", "vm-2"], "inventory_id": "hv-1", "file_backup": self.files(self.first)},
        )
        self.assertEqual((job["vm_ids"], job["inventory"]["name"]), (["vm-1", "vm-2"], "Lab"))
        self.assertEqual(job["file_backup"]["agents"][0]["name"], "FS01")
        job = self.request("PATCH", f"/jobs/{job['id']}", {"vms": [], "file_backup": {"agent_ids": []}})
        self.assertEqual((job["vm_ids"], job["file_backup"]["agents"]), ([], []))

    def test_a_scheduled_run_covers_vms_and_windows_machines(self) -> None:
        self.add_vms("vm-1")
        job = self.mixed(vms=["vm-1"], inventory_id="hv-1", file_backup=self.files(self.first, self.second))
        self.assertEqual(job["file_backup"]["backup_mode"], "incremental")
        with patch("python.srv.core.task_pool.claim_task", return_value=None):
            self.make_due(job["id"])
            JobScheduler()._dispatch_due_jobs()
            tasks = [TASKS[task_id] for task_id in JOBS[job["id"]]["last_run"]["session_ids"]]
        self.assertEqual(sorted(task["task_type"] for task in tasks), ["backup", "file-backup", "file-backup"])
        self.assertEqual({task["run_id"] for task in tasks}, {JOBS[job["id"]]["last_run"]["id"]})

    def test_the_files_of_a_group_are_stored_and_restorable(self) -> None:
        job = self.mixed(file_backup=self.files(self.first))
        self.request("POST", f"/jobs/{job['id']}/start", {"force_full": True})
        order = self.back_up(self.first, b"data")
        self.assertEqual(order["mode"], "full")
        self.assertEqual(self.all_ended(1)[0]["status"], "completed")
        found = self.request("GET", f"/agents/{self.first['agent_id']}/backups")["items"]
        self.assertEqual([(point["job_name"], point["repository_name"]) for point in found], [("Group", "Files")])
        self.request("POST", f"/jobs/{job['id']}/start", {"force_synthetic": True}, status=409)

    def test_machines_follow_the_mode_and_need_folders_and_a_file_repository(self) -> None:
        job = self.mixed(file_backup=self.files(self.first))
        job = self.request("PATCH", f"/jobs/{job['id']}", {"backup_mode": "differential"})
        self.assertEqual(job["file_backup"]["backup_mode"], "differential")
        self.mixed(422, name="No folders", file_backup={"agent_ids": self.ids(self.first)})
        self.mixed(422, name="No folders", file_backup=self.files(self.first, paths=[]))
        REPOSITORIES["repo-nfs"] = {"id": "repo-nfs", "name": "Nfs", "type": "nfs", "path": "/mnt/nfs"}
        self.addCleanup(REPOSITORIES.pop, "repo-nfs", None)
        self.request("PATCH", f"/jobs/{job['id']}", {"repo": "Nfs"}, status=422)

    def test_a_copy_of_a_group_keeps_backups_of_its_own(self) -> None:
        job = self.mixed(file_backup=self.files(self.first))
        copy = self.request("POST", "/jobs/copy", {"name": "Copy", "source_id": job["id"]})
        self.assertEqual(copy["file_backup"]["agents"][0]["name"], "FS01")
        self.assertEqual(JOBS[copy["id"]]["file_backup"]["agents"][0]["set_id"], copy["id"])

    def test_a_job_of_vms_alone_has_no_file_settings(self) -> None:
        self.add_vms("vm-1")
        job = self.mixed(vms=["vm-1"], inventory_id="hv-1", file_backup={"agent_ids": []})
        self.assertIsNone(job["file_backup"])
        self.assertNotIn("file_backup", job_records.normalize_job_record(JOBS[job["id"]]))

    def test_a_group_without_machines_keeps_its_folders(self) -> None:
        job = self.mixed(file_backup=self.files())
        self.assertEqual((job["file_backup"]["agents"], job["file_backup"]["paths"]), ([], ["C:\\Users"]))
        job = self.request("PATCH", f"/jobs/{job['id']}", {"file_backup": {"agent_ids": self.ids(self.first)}})
        self.assertEqual((len(job["file_backup"]["agents"]), job["file_backup"]["paths"]), (1, ["C:\\Users"]))
