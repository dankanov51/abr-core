# SPDX-License-Identifier: Apache-2.0
# Copyright © 2026 Norvitex OÜ (AltaStor.com)

"""Incremental and differential file backups: what the agent is told, what is stored, kept and restored."""

from __future__ import annotations

import hashlib
import io
import tarfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest.mock import patch

from python.srv.core.mongo_db_wrapper import REPOSITORIES, TASKS
from python.srv.core.storage_tool import FILE_BACKUP_FOLDER, StorageToolError
from python.srv.services import rbac
from python.srv.services.api_errors import ApiError
from python.srv.services.file_backup import browse, chain, points
from python.srv.services.file_backup import job as file_backup_job
from python.srv.services.flr_worker import FlrWorkerError

from .test_file_backup import AgentFileCase

JOB = "11111111-1111-1111-1111-111111111111"


def archive(entries: dict[str, bytes | None], *, mtime: str = "1766000000.1234567", removed: tuple = (), incomplete: tuple = ()) -> bytes:
    """A tar as agent 1.3.0 writes it, with its list of changes."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for name, data in entries.items():
            info = tarfile.TarInfo(name)
            info.pax_headers["mtime"] = mtime
            info.mtime = int(float(mtime))
            info.type, info.size = (tarfile.DIRTYPE, 0) if data is None else (tarfile.REGTYPE, len(data))
            tar.addfile(info, None if data is None else io.BytesIO(data))
        text = "".join(f"R\t{name}\n" for name in removed) + "".join(f"I\t{name}\n" for name in incomplete)
        info = tarfile.TarInfo(chain.CHANGES_MEMBER)
        info.size = len(text.encode())
        tar.addfile(info, io.BytesIO(text.encode()))
    return out.getvalue()


FIRST = {"C/Data": None, "C/Data/a.txt": b"one", "C/Data/old": None, "C/Data/old/b.txt": b"two", "C/Data/c.txt": b"three"}


class ChainTests(unittest.TestCase):
    F1, I2 = f"{JOB}_20261201T220000Z", f"{JOB}_20261202T220000Z_inc_20261201T220000Z"
    I3 = f"{JOB}_20261203T220000Z_inc_20261202T220000Z"
    D4 = f"{JOB}_20261204T220000Z_diff_20261201T220000Z"
    NOW = datetime(2026, 12, 8, 21, tzinfo=timezone.utc)

    def test_a_name_says_what_it_builds_on(self) -> None:
        self.assertEqual(chain.compose(JOB, "20261202T220000Z", "incremental", self.F1), self.I2)
        self.assertEqual(chain.compose(JOB, "20261204T220000Z", "differential", self.F1), self.D4)
        self.assertEqual(chain.compose(JOB, "20261201T220000Z", "full", None), self.F1)
        names = [self.D4, self.I3, self.I2, self.F1]
        self.assertEqual(chain.layers(self.I3, names), [self.F1, self.I2, self.I3])
        self.assertEqual(chain.layers(self.D4, names), [self.F1, self.D4])
        self.assertIsNone(chain.layers(self.I3, [self.I3, self.F1]))

    def test_the_newest_backups_keep_what_they_build_on(self) -> None:
        self.assertEqual(chain.kept([self.I3, self.I2, self.F1], 1), {self.F1, self.I2, self.I3})
        self.assertEqual(chain.kept([self.D4, self.I3, self.I2, self.F1], 1), {self.F1, self.D4})

    def test_a_run_builds_on_the_newest_or_on_the_last_full(self) -> None:
        names = [self.I3, self.I2, self.F1]
        choose = file_backup_job.choose_base
        self.assertEqual(choose(names, "incremental", 0, self.NOW)[0], self.I3)
        self.assertEqual(choose(names, "differential", 0, self.NOW)[0], self.F1)
        for case in ((names, "full", 0), ([], "incremental", 0), (names, "incremental", 7), ([self.I3, self.F1], "incremental", 0)):
            self.assertIsNone(choose(*case, self.NOW)[0], case)
        self.assertEqual(choose(names, "incremental", 8, self.NOW)[0], self.I3)


class FileBackupModeTests(AgentFileCase):
    def setUp(self) -> None:
        super().setUp()
        self.clock = datetime(2026, 12, 1, 22, tzinfo=timezone.utc)

        def object_time() -> str:
            self.clock += timedelta(days=1)
            return self.clock.strftime("%Y%m%dT%H%M%SZ")

        self.enterContext(patch.object(file_backup_job, "_object_time", object_time))

    @property
    def folder(self) -> Path:
        return self.root / FILE_BACKUP_FOLDER

    def base(self, order: dict[str, Any], offset: int = 0):
        return self.client.post(
            f"/agent/v1/orders/{order['id']}/base",
            json={"agent_id": self.agent["agent_id"], "agent_key": self.agent["agent_key"], "offset": offset},
        )

    def run_job(self, job: dict[str, Any], data: bytes, **report: Any) -> tuple[dict[str, Any], dict[str, Any], str]:
        """One run, the archive data sent by the agent: its order, its session, and the index it was given."""
        TASKS.clear()
        self.start(job["id"])
        order = self.order()
        index = ""
        if "base" in order:
            response = self.base(order)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(hashlib.sha256(response.content).hexdigest(), order["base"]["sha256"])
            self.assertEqual(len(response.content), order["base"]["size"])
            index = response.content.decode()
        self.send_part(order["id"], 0, data)
        self.finish(order["id"], data, **{"used_base": "base" in order, **report})
        task = self.ended(job["id"])
        self.assertEqual(task["status"], "completed", task.get("result"))
        return order, task, index

    def files(self, job: dict[str, Any], point: int = 0) -> dict[str, bytes]:
        found, problems = points.points_of_agent(self.agent["agent_id"])
        self.assertEqual(problems, [])
        worker = browse.ArchiveWorker.open(found[point])
        self.addCleanup(worker.close)
        target = self.root / "out.tar"
        worker.plain_tar([{"volume": key, "path": "/"} for key in worker.volumes_found], target)
        with tarfile.open(target) as tar:
            return {info.name: tar.extractfile(info).read() if info.isreg() else None for info in tar.getmembers()}

    def test_a_full_job_is_told_nothing_new_and_keeps_no_index(self) -> None:
        job = self.create()
        self.assertEqual((job["file_backup"]["backup_mode"], job["file_backup"]["full_every_days"]), ("full", 0))
        order, task, _ = self.run_job(job, archive(FIRST))
        self.assertNotIn("mode", order)
        self.assertEqual(task["result"]["backup_type"], "full")
        self.assertEqual([path.suffix for path in self.folder.iterdir()], [".tar"])

    def test_incrementals_build_on_each_other_and_restore_whole(self) -> None:
        job = self.create(backup_mode="incremental")
        order, _, _ = self.run_job(job, archive(FIRST))
        self.assertEqual((order["mode"], "base" in order), ("full", False))
        order, task, index = self.run_job(
            job,
            archive({"C/Data": None, "C/Data/a.txt": b"ONE!"}, removed=("C/Data/old", "C/Data/old/b.txt")),
            files=1, unchanged=1, removed=2,
        )
        self.assertEqual(order["mode"], "incremental")
        self.assertIn("f\t3\t1766000000.1234567\tC/Data/a.txt\n", index)
        self.assertIn("d\t\t\tC/Data/old\n", index)
        self.assertIn("1 unchanged, 2 removed", task["result"]["message"])
        order, _, index = self.run_job(job, archive({"C/Data": None, "C/Data/new.txt": b"4"}))
        self.assertIn("f\t4\t1766000000.1234567\tC/Data/a.txt\n", index)
        self.assertIn("f\t5\t1766000000.1234567\tC/Data/c.txt\n", index)
        self.assertNotIn("old", index)
        self.assertEqual(
            self.files(job), {"C": None, "C/Data": None, "C/Data/a.txt": b"ONE!", "C/Data/c.txt": b"three", "C/Data/new.txt": b"4"}
        )
        self.assertEqual(self.files(job, 2)["C/Data/old/b.txt"], b"two")
        listed = self.client.get(f"/api/v1/agents/{self.agent['agent_id']}/backups", headers=self.headers(rbac.AUDITOR)).json()["items"]
        self.assertEqual([item["type"] for item in listed], ["incremental", "incremental", "full"])
        self.assertTrue(all(item["restorable"] for item in listed))

    def test_differentials_build_on_the_full_and_keep_only_it(self) -> None:
        job = self.create(backup_mode="differential", keep=1)
        self.run_job(job, archive(FIRST))
        for text in (b"1", b"22"):
            order, task, index = self.run_job(job, archive({"C/Data": None, "C/Data/a.txt": text}))
            self.assertEqual(order["mode"], "differential")
            self.assertEqual(
                (task["result"]["resolved_backup_type"], task["result"]["resolved_backup_reason"]),
                ("Incremental", "StandardDifferential"),
            )
            self.assertIn("f\t3\t1766000000.1234567\tC/Data/a.txt\n", index)
        self.assertEqual([name.split("_")[2:] for name in sorted(path.stem for path in self.folder.glob("*.tar"))],
                         [[], ["diff", "20261202T220000Z"]])
        self.assertEqual(len(list(self.folder.glob("*.index.gz"))), 2)
        self.assertEqual(self.files(job)["C/Data/a.txt"], b"22")

    def test_a_folder_that_became_a_file_and_one_that_kept_something(self) -> None:
        job = self.create(backup_mode="incremental")
        self.run_job(job, archive(FIRST))
        self.run_job(job, archive({"C/Data": None, "C/Data/old": b"now a file"}, removed=("C/Data/old/b.txt",)))
        self.assertEqual(self.files(job)["C/Data/old"], b"now a file")
        # The job's folders changed: C/Data itself is no longer backed up, but what is in old still is
        self.run_job(job, archive({"C/Data/old": None, "C/Data/old/x": b"x"}, removed=("C/Data", "C/Data/a.txt", "C/Data/c.txt")))
        self.assertEqual(sorted(self.files(job)), ["C", "C/Data", "C/Data/old", "C/Data/old/x"])

    def test_a_file_whose_copy_is_not_whole_is_taken_again(self) -> None:
        job = self.create(backup_mode="incremental")
        self.run_job(job, archive(FIRST, incomplete=("C/Data/a.txt",)))
        _, _, index = self.run_job(job, archive({"C/Data": None}))
        self.assertIn("f\t0\t?\tC/Data/a.txt\n", index)

    def test_an_older_agent_that_sends_everything_makes_a_full(self) -> None:
        job = self.create(backup_mode="incremental")
        self.run_job(job, archive(FIRST))
        _, task, _ = self.run_job(job, archive(FIRST), used_base=None)
        self.assertEqual(task["result"]["backup_type"], "full")
        self.assertIn("1.3.0", str(task["warnings"]))

    def test_a_missing_index_or_a_broken_chain_makes_a_full(self) -> None:
        job = self.create(backup_mode="incremental")
        self.run_job(job, archive(FIRST))
        for path in self.folder.glob("*.index.gz"):
            path.write_bytes(b"not an index")
        order, task, _ = self.run_job(job, archive(FIRST))
        self.assertEqual((order["mode"], task["result"]["backup_type"]), ("full", "full"))
        self.run_job(job, archive({"C/Data": None}))
        self.run_job(job, archive({"C/Data": None}))
        sorted(self.folder.glob("*_inc_*.tar"))[0].unlink()
        found, _ = points.points_of_agent(self.agent["agent_id"])
        self.assertEqual([point.restorable for point in found], [False, True, True])
        with self.assertRaises(ApiError) as caught:
            browse.ArchiveWorker.open(found[0])
        self.assertEqual(caught.exception.status_code, 409)
        self.assertIn("no longer in repository Files", caught.exception.message)
        order, _, _ = self.run_job(job, archive(FIRST))
        self.assertEqual(order["mode"], "full")

    def test_the_index_needs_the_agents_key_and_an_order_with_a_base(self) -> None:
        job = self.create(backup_mode="incremental")
        self.start(job["id"])
        order = self.order()
        self.assertEqual(self.base(order).status_code, 404)
        self.agent, key = {**self.agent, "agent_key": "abra_wrong"}, self.agent["agent_key"]
        self.assertEqual(self.base(order).status_code, 401)
        self.agent["agent_key"] = key
        self.finish(order["id"], b"", status="failed", message="given up")
        self.ended(job["id"])

    def test_the_mode_can_be_edited_and_is_checked(self) -> None:
        job = self.create()

        def edit(**body: Any):
            return self.client.patch(f"/api/v1/jobs/{job['id']}", json=body, headers=self.headers(rbac.ADMINISTRATOR))

        response = edit(backup_mode="differential", full_every_days=30)
        self.assertEqual(response.status_code, 200, response.text)
        settings = response.json()["file_backup"]
        self.assertEqual((settings["backup_mode"], settings["full_every_days"]), ("differential", 30))
        self.assertEqual(edit(backup_mode="reverse").status_code, 422)
        self.assertEqual(edit(full_every_days=-1).status_code, 422)

    def test_an_s3_repository_holds_the_index_as_a_metadata_object(self) -> None:
        REPOSITORIES["repo-s3"] = {"id": "repo-s3", "name": "Cloud", "type": "s3", "s3": {"bucket": "b", "prefix": "p"}}
        self.addCleanup(REPOSITORIES.pop, "repo-s3", None)
        objects: dict[str, bytes] = {}

        def load(repository, where, name, target, **_: Any) -> None:
            if name not in objects:
                raise StorageToolError(f"{name} not found")
            Path(target).write_bytes(objects[name])

        def save(repository, where, name, text, *, source=None, **_: Any) -> None:
            objects[name] = Path(source).read_bytes()

        def remove(repository, where, name, **_: Any) -> None:
            if objects.pop(name, None) is None:
                raise StorageToolError(f"{name} not found")

        for target, value in (
            ("save_metadata", save),
            ("load_metadata_to_file", load),
            ("remove_disk_tool_backup", remove),
            ("list_repository_names", lambda *a, **k: ([], [f"{name}.abrm" for name in objects])),
        ):
            self.enterContext(patch.object(file_backup_job, target, value))
        self.enterContext(patch.object(points, "load_metadata_to_file", load))
        job = self.create(repo="Cloud", backup_mode="incremental", keep=1)
        self.run_job(job, archive(FIRST))
        _, _, index = self.run_job(job, archive({"C/Data": None, "C/Data/a.txt": b"new"}))
        self.assertIn("C/Data/c.txt", index)
        self.assertEqual(len(objects), 4)
        self.assertEqual(self.files(job)["C/Data/a.txt"], b"new")
        from python.srv.core.mongo_db_wrapper import JOBS

        JOBS[job["id"]]["file_backup"]["backup_mode"] = "full"
        self.run_job(job, archive(FIRST))
        self.assertEqual(len(objects), 1)

    def test_a_damaged_archive_is_an_error(self) -> None:
        job = self.create(backup_mode="incremental")
        self.run_job(job, archive(FIRST))
        self.run_job(job, archive({"C/Data": None}))
        next(self.folder.glob("*Z.tar")).write_bytes(b"damaged" * 200)
        with self.assertRaises(FlrWorkerError):
            browse.ArchiveWorker.open(points.points_of_agent(self.agent["agent_id"])[0][0])


if __name__ == "__main__":
    unittest.main()
