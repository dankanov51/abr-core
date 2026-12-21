# SPDX-License-Identifier: Apache-2.0
# Copyright © 2026 Norvitex OÜ (AltaStor.com)

"""A differential of a Proxmox VE VM: what vzdump staged, merged with the changes the chain holds since its full."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from python.srv.core.mongo_db_wrapper import BACKUPS
from python.srv.core.storage_tool import StorageToolError
from python.srv.core.subprocess_util import ProcessCancelled
from python.srv.core.task_executor import TaskStopRequested
from python.srv.plugins.pve import pve_backup
from python.srv.plugins.pve.pve_backup import PveBackupError, changed_disks, merge_staged, staged_name
from python.srv.services.engine import point_records

GIB = 1 << 30
REPOSITORY = {"id": "repo", "name": "Share", "type": "local", "path": "/backups"}


def _point(point_id: str, hour: int, parent: str | None = None) -> dict:
    return point_records.normalize_backup_point(
        {
            "id": point_id,
            "job_id": "job-1",
            "vm_id": "9002",
            "repository_id": "repo",
            "status": "available",
            "full_backup": parent is None,
            "execution_type": "Incremental" if parent else "ActiveFull",
            "differential": parent is not None,
            "parent_point_id": parent,
            "created_at": f"2026-12-01T{hour:02d}:00:00+00:00",
        }
    )


def _entry(drive: str, folder: str, mode: str) -> dict:
    return {
        "index": 1 if drive == "scsi0" else 2,
        "drive": drive,
        "uuid": f"9002:{drive}",
        "abr_path": f"/backups/{folder}",
        "abr_backup_name": drive,
        "store_mode": mode,
        "capacity_bytes": 5 * GIB,
    }


def _output(drive: str, mode: str) -> dict:
    return {**_entry(drive, "now", mode), "abr_backup_name": staged_name(drive), "previous_change_id": "p", "logical_bytes": 1}


class ChangedDisksTests(unittest.TestCase):
    def test_an_added_or_resized_disk_is_named_and_the_tpm_state_is_not(self) -> None:
        disks = [{"drive": drive, "capacity_bytes": 5 * GIB} for drive in ("scsi0", "scsi1", "scsi2", "tpmstate0")]
        base = {"disks": [{"drive": "scsi0", "capacity_bytes": 5 * GIB}, {"drive": "scsi1", "capacity_bytes": GIB}]}
        self.assertEqual(changed_disks(disks, base), ["scsi1", "scsi2"])


class MergeTests(unittest.TestCase):
    def setUp(self) -> None:
        BACKUPS.clear()
        self.addCleanup(BACKUPS.clear)
        for point in (_point("full", 1), _point("d1", 2, "full")):
            BACKUPS[point["id"]] = point
        self.manifests = {
            "full": {"disks": [_entry("scsi0", "full", "full"), _entry("efidisk0", "full", "full")]},
            "d1": {"disks": [_entry("scsi0", "d1", "incremental"), _entry("efidisk0", "d1", "incremental")]},
        }
        self.enterContext(
            patch(
                "python.srv.services.restore_chains._load_manifest", lambda point, path, repository: self.manifests[point["id"]]
            )
        )
        self.copies: list[dict] = []
        self.removed: list[str] = []
        self.emitted: list[str] = []
        self.stop = False
        self.enterContext(patch.object(pve_backup, "copy_disk_tool_chain", self._copy))
        self.enterContext(
            patch.object(pve_backup, "remove_disk_tool_backup", lambda repo, path, name, **kw: self.removed.append(name))
        )

    def _copy(self, **call) -> dict:
        self.copies.append(call)
        return {"raw_data_size": 4096, "stored_data_size": 1024}

    def merge(self, outputs: list[dict], *, previous: str = "d1", replace: bool = False) -> list[str]:
        written = [output["abr_backup_name"] for output in outputs]
        merge_staged(
            outputs,
            previous_point=BACKUPS[previous],
            base_point_id="full",
            repository=REPOSITORY,
            abr_path="/backups/now",
            encryption_key="",
            compression_level=3,
            lock_days=14,
            written=written,
            replace=replace,
            stopped=lambda: self.stop,
            emit=lambda *args, **extra: self.emitted.append(args[2]),
        )
        return written

    def test_the_previous_differential_and_the_staged_changes_make_the_new_one(self) -> None:
        outputs = [_output("scsi0", "incremental"), _output("efidisk0", "incremental")]
        written = self.merge(outputs)
        self.assertEqual([call["backup_name"] for call in self.copies], ["scsi0", "efidisk0"])
        first = self.copies[0]
        self.assertEqual((first["source_abr_path"], first["source_names"]), ("/backups", ["d1/scsi0", "now/staged-scsi0"]))
        self.assertEqual(first["retention_days"], 14)
        self.assertEqual(self.removed, ["staged-scsi0", "staged-efidisk0"])
        self.assertEqual(sorted(written), ["efidisk0", "scsi0"])
        self.assertEqual(
            (outputs[0]["abr_backup_name"], outputs[0]["store_mode"], outputs[0]["stored_bytes"]), ("scsi0", "incremental", 1024)
        )

    def test_a_disk_whose_chain_started_again_becomes_a_full(self) -> None:
        self.manifests["d1"]["disks"][0]["store_mode"] = "full"
        outputs = [_output("scsi0", "incremental"), _output("efidisk0", "incremental")]
        self.merge(outputs)
        self.assertEqual([output["store_mode"] for output in outputs], ["full", "incremental"])
        self.assertEqual(outputs[0]["previous_change_id"], "")

    def test_a_disk_pve_read_whole_is_taken_from_the_staged_backup_alone(self) -> None:
        self.merge([_output("scsi0", "full")])
        self.assertEqual((self.copies[0]["source_abr_path"], self.copies[0]["source_names"]), ("/backups/now", ["staged-scsi0"]))

    def test_a_stop_ends_the_merge_as_a_stop_and_a_failure_names_the_disk(self) -> None:
        with patch.object(pve_backup, "copy_disk_tool_chain", side_effect=ProcessCancelled("stop")), self.assertRaises(TaskStopRequested):
            self.merge([_output("scsi0", "incremental")])
        with patch.object(pve_backup, "copy_disk_tool_chain", side_effect=StorageToolError("no space")), self.assertRaisesRegex(
            PveBackupError, "scsi0.*no space"
        ):
            self.merge([_output("scsi0", "incremental")])

    def test_a_staged_backup_that_cannot_go_is_a_warning(self) -> None:
        with patch.object(pve_backup, "remove_disk_tool_backup", side_effect=StorageToolError("share is away")):
            written = self.merge([_output("scsi0", "incremental")])
        self.assertIn("share is away", self.emitted[-1])
        self.assertEqual(sorted(written), ["scsi0", "staged-scsi0"])

    def test_a_session_followed_again_merges_anew(self) -> None:
        self.merge([_output("scsi0", "incremental")], replace=True)
        self.assertEqual(self.removed, ["scsi0", "staged-scsi0"])


if __name__ == "__main__":
    unittest.main()
