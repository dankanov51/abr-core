# SPDX-License-Identifier: Apache-2.0
# Copyright © 2026 Norvitex OÜ (AltaStor.com)

"""The backup mode of a job: full, incremental or differential."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from python.srv.core.mongo_db_wrapper import BACKUPS, HYPERVISORS, JOBS, REPOSITORIES, RESOURCES_BY_HV, TASKS
from python.srv.services import backup_copy, backup_mode, reference_points
from python.srv.services.api_errors import ApiError
from python.srv.services.engine import (
    chain_retention,
    job_admin,
    job_create,
    job_records,
    job_start,
    point_records,
    point_storage,
    restore_start,
    session_records,
)
from python.tests.srv.jobs.test_backup_copy import VM
from python.tests.srv.jobs.test_backup_copy import _Catalog as _CopyCatalog
from python.tests.srv.jobs.test_replica_synthetic import _disks as _replica_disks
from python.tests.srv.jobs.test_replica_synthetic import _point as _replica_point
from python.tests.srv.jobs.test_replica_synthetic import _SyntheticCase

STORES = (BACKUPS, HYPERVISORS, JOBS, REPOSITORIES, RESOURCES_BY_HV, TASKS)
WEEKLY = {"type": "weekly", "days": ["sun"], "time": "02:00"}


def _point(point_id: str, hour: int, *, parent: str | None = None, differential: bool = False, **extra) -> dict:
    return point_records.normalize_backup_point(
        {
            "id": point_id,
            "job_id": "job-1",
            "vm_id": "vm-1",
            "vm_name": "web",
            "repository_id": "repo-1",
            "status": "available",
            "full_backup": parent is None,
            "execution_type": "ActiveFull" if parent is None else "Incremental",
            "differential": differential,
            "parent_point_id": parent,
            "segment_id": "f1",
            "created_at": f"2026-12-01T{hour:02d}:00:00+00:00",
            "origin": {"task_id": f"task-{point_id}"},
            "artifact": {"backup_root": f"/does/not/matter/{point_id}"},
            **extra,
        }
    )


class _Catalog(unittest.TestCase):
    def setUp(self) -> None:
        for store in STORES:
            store.clear()
            self.addCleanup(store.clear)
        reference_points._MEMORY.clear()
        self.addCleanup(reference_points._MEMORY.clear)
        REPOSITORIES["repo-1"] = {"id": "repo-1", "name": "Repo", "type": "local", "path": tempfile.mkdtemp()}
        JOBS["job-1"] = {"id": "job-1", "name": "Nightly", "job_type": "backup", "repo_id": "repo-1", "retention_days": 7}
        for module in (restore_start, job_start, session_records):
            self.enterContext(patch.object(module, "persist_task"))

    def store(self, *points: dict) -> None:
        for point in points:
            BACKUPS[point["id"]] = point

    def resolve(self, mode: str | None, **kwargs) -> tuple[str, str]:
        if mode:
            JOBS["job-1"]["backup_mode"] = mode
        return job_start.resolve_job_execution(JOBS["job-1"], vm_id="vm-1", **{"force_full": False, **kwargs})


class ResolveTests(_Catalog):
    def test_every_mode_starts_with_a_full(self) -> None:
        for mode in backup_mode.JOB_BACKUP_MODES:
            self.assertEqual(self.resolve(mode), ("ActiveFull", "FirstRun"))

    def test_full_stays_full_and_the_others_continue(self) -> None:
        self.store(_point("f1", 1))
        self.assertEqual(self.resolve(None), ("Incremental", "StandardIncremental"))
        self.assertEqual(self.resolve("full"), ("ActiveFull", "FullMode"))
        self.assertEqual(self.resolve("incremental"), ("Incremental", "StandardIncremental"))
        self.assertEqual(self.resolve("differential"), ("Incremental", "StandardDifferential"))

    def test_a_scheduled_or_manual_full_still_comes_in_differential_mode(self) -> None:
        self.store(_point("f1", 1))
        self.assertEqual(self.resolve("differential", scheduled_type="ActiveFull"), ("ActiveFull", "ActiveFullSchedule"))
        self.assertEqual(self.resolve("differential", force_full=True)[0], "ActiveFull")

    def test_a_hyperv_full_without_its_reference_point_cannot_carry_a_differential(self) -> None:
        details = {"details": {"platform": {"reference_point_id": "rp-1"}}, "hypervisor_kind": "hyper-v", "inventory_id": "inv"}
        full = _point("f1", 1, **details)
        self.store(full)
        self.assertEqual(self.resolve("differential"), ("ActiveFull", "DifferentialBaseMissing"))
        reference_points.record_point(full)
        self.assertEqual(self.resolve("differential"), ("Incremental", "StandardDifferential"))

    def test_the_session_parameters_name_the_type_once(self) -> None:
        job = {"job_type": "backup", "backup_mode": "differential"}
        flags = backup_mode.session_mode_flags(job, "Incremental")
        self.assertEqual((flags["incremental"], flags["differential"]), (False, True))
        flags = backup_mode.session_mode_flags(job, "ActiveFull")
        self.assertEqual((flags["incremental"], flags["differential"], flags["active_full"]), (False, False, True))


class BindTests(_Catalog):
    def bind(self, **parameters) -> dict:
        JOBS["job-1"]["backup_mode"] = "differential"
        task = {
            "id": "task-now",
            "job_id": "job-1",
            "task_type": "backup",
            "resource_type": "virtual_machine",
            "resource_external_id": "vm-1",
            "status": "running",
            "parameters": {
                "resolved_backup_type": "Incremental",
                **backup_mode.session_mode_flags(JOBS["job-1"], "Incremental"),
                **parameters,
            },
            "result": {},
            "logs": [],
        }
        return job_start.bind_backup_parent(task)["parameters"]

    def test_a_differential_is_bound_to_the_full_of_its_chain(self) -> None:
        self.store(_point("f1", 1), _point("d1", 2, parent="f1", differential=True), _point("i2", 3, parent="d1"))
        self.assertEqual(self.bind()["parent_point_id"], "f1")

    def test_a_chain_with_a_missing_link_has_no_base(self) -> None:
        self.assertIsNone(point_records.chain_base(_point("i2", 3, parent="gone")))


class SegmentTests(_Catalog):
    def test_only_the_full_and_the_newest_differential_are_needed(self) -> None:
        points = [_point("f1", 1), _point("i1", 2, parent="f1"), _point("d1", 3, parent="f1", differential=True),
                  _point("d2", 4, parent="f1", differential=True), _point("i2", 5, parent="d2")]
        self.assertEqual([point["id"] for point in point_records.needed_points(points)], ["f1", "d2", "i2"])
        self.assertEqual([point["id"] for point in point_records.needed_points(points[:2])], ["f1", "i1"])

    def test_the_type_shown_is_differential(self) -> None:
        self.assertEqual(point_records.restore_point_to_dto(_point("d1", 2, parent="f1", differential=True))["point_type"], "differential")
        self.assertEqual(point_records.restore_point_to_dto(_point("i1", 2, parent="f1"))["point_type"], "incremental")

    def _retain(self, *points: dict) -> list[str]:
        for age, point in zip(range(len(points) + 9, 9, -1), points):
            point["created_at"] = (datetime.now(timezone.utc) - timedelta(days=age)).isoformat()
        points[-1]["created_at"] = datetime.now(timezone.utc).isoformat()
        self.store(*points)
        with patch.object(point_storage, "_delete_backup_artifacts_from_point", return_value=True):
            chain_retention.apply_retention_to_chain(
                JOBS["job-1"], vm_id="vm-1", repository_id="repo-1", report=chain_retention.new_retention_report(JOBS["job-1"], "vm-1", "repo-1")
            )
        return sorted(BACKUPS)

    def test_expired_differentials_go_one_by_one_while_the_full_stays(self) -> None:
        left = self._retain(_point("f1", 1), _point("d1", 2, parent="f1", differential=True),
                            _point("d2", 3, parent="f1", differential=True), _point("d3", 4, parent="f1", differential=True))
        self.assertEqual(left, ["d3", "f1"])

    def test_a_differential_with_an_incremental_on_it_stays(self) -> None:
        left = self._retain(_point("f1", 1), _point("d1", 2, parent="f1", differential=True), _point("i2", 3, parent="d1"))
        self.assertEqual(left, ["d1", "f1", "i2"])

    def test_expired_incrementals_are_kept_as_before(self) -> None:
        self.assertEqual(self._retain(_point("f1", 1), _point("i1", 2, parent="f1"), _point("i2", 3, parent="i1")), ["f1", "i1", "i2"])


class JobSettingsTests(_Catalog):
    def setUp(self) -> None:
        super().setUp()
        JOBS.clear()
        HYPERVISORS["hv-1"] = {"id": "hv-1", "name": "Lab", "kind": "mock"}
        RESOURCES_BY_HV["hv-1"] = {
            ("virtual_machine", "vm-1"): {"resource_type": "virtual_machine", "external_id": "vm-1", "name": "web", "payload": {}}
        }

    def create(self, **payload) -> dict:
        return job_create.create_backup_job(
            {"name": "nightly", "inventory": "Lab", "vms": ["vm-1"], "repo": "Repo", "retention_days": 7,
             "schedule": {"type": "daily", "time": "22:00"}, **payload}
        )

    def refused(self, call) -> ApiError:
        with self.assertRaises(ApiError) as caught:
            call()
        self.assertEqual(caught.exception.status_code, 422)
        return caught.exception

    def test_a_job_with_a_mode_needs_no_schedule_of_further_fulls(self) -> None:
        for mode in backup_mode.JOB_BACKUP_MODES:
            job = self.create(name=f"nightly-{mode}", backup_mode=mode)
            self.assertEqual(job["backup_mode"], mode)

    def test_without_a_mode_the_schedule_is_needed_as_before_and_the_job_is_incremental(self) -> None:
        self.refused(self.create)
        self.assertEqual(self.create(active_full_schedule=WEEKLY)["backup_mode"], "incremental")

    def test_an_unknown_mode_and_a_full_schedule_in_full_mode_are_refused(self) -> None:
        self.assertIn("full, incremental, differential", str(self.refused(lambda: self.create(backup_mode="reverse")).message))
        self.assertIn("active_full_schedule", str(self.refused(lambda: self.create(backup_mode="full", active_full_schedule=WEEKLY)).message))

    def test_an_edit_changes_the_mode_and_full_drops_the_full_schedules(self) -> None:
        job = self.create(backup_mode="incremental", active_full_schedule=WEEKLY)
        edited = job_admin.edit_job_record(job["id"], {"backup_mode": "differential"})
        self.assertEqual((edited["backup_mode"], bool(edited["active_full_schedule"])), ("differential", True))
        edited = job_admin.edit_job_record(job["id"], {"backup_mode": "full"})
        self.assertEqual((edited["backup_mode"], edited["active_full_schedule"]), ("full", None))
        self.assertIsNone(JOBS[job["id"]]["active_full_next_run_at"])

    def test_a_clone_keeps_the_mode(self) -> None:
        job = self.create(backup_mode="differential")
        clone = job_create.create_copy_job({"source_job_id": job["id"], "name": "second"})
        self.assertEqual(clone["backup_mode"], "differential")

    def test_the_policy_names_what_an_ordinary_run_makes(self) -> None:
        policy = job_records.job_effective_policy({"job_type": "backup", "backup_mode": "full"})
        self.assertEqual(policy["default"], {"type": "ActiveFull", "reason": "FullMode"})


class CopyOfDifferentialsTests(_CopyCatalog):
    def setUp(self) -> None:
        super().setUp()
        self._point("f1", "ActiveFull")
        for point_id in ("d1", "d2"):
            self._point(point_id, "Incremental", differential=True, parent_point_id="f1")
        self.copy = self._copy_job()

    def plan(self) -> dict:
        return backup_copy.plan_copy(job_records.normalize_job_record(JOBS[self.copy["id"]]), VM)

    def test_a_copy_takes_only_the_newest_differential(self) -> None:
        self._copied("c1", "f1")
        plan = self.plan()
        self.assertEqual((plan["kind"], [point["id"] for point in plan["points"]]), ("incremental", ["d2"]))
        self.assertEqual(plan["parent"]["id"], "c1")

    def test_a_first_copy_merges_the_full_and_the_newest_differential(self) -> None:
        self.assertEqual([point["id"] for point in self.plan()["points"]], ["f1", "d2"])


class ReplicaOfDifferentialsTests(_SyntheticCase):
    def _differentials(self, **changes) -> None:
        BACKUPS.clear()
        for point in (
            _replica_point("rp-1", "01", "ActiveFull", None),
            _replica_point("rp-2", "02", "Incremental", "rp-1", differential=True),
            _replica_point("rp-5", "05", "Incremental", "rp-1", differential=True, **changes),
        ):
            BACKUPS[point["id"]] = point
        self.manifests.update({"rp-2": {"disks": _replica_disks("c2")}, "rp-5": {"disks": _replica_disks("c5")}})

    def test_a_replica_at_an_earlier_differential_takes_the_newest_one(self) -> None:
        self._differentials()
        self._replica_at("rp-2")
        self.assertEqual(self._run()["mode"], "incremental")
        self.assertEqual(self._writes(), [["rp-5"], ["rp-5"]])

    def test_an_incremental_beside_the_replicas_point_does_not_cover_it(self) -> None:
        self._differentials()
        BACKUPS["rp-5"]["differential"] = False
        self._replica_at("rp-2")
        self._assert_rebuild()


if __name__ == "__main__":
    unittest.main()
