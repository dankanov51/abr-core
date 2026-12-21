# SPDX-License-Identifier: Apache-2.0
# Copyright © 2026 Norvitex OÜ (AltaStor.com)

from __future__ import annotations

import unittest

from python.cli.parsing.parser_builder import AltaStorParserBuilder
from python.cli.services.job_service import JobService

CREATE = ["job", "create", "--name", "nightly", "--inventory", "vc", "--vm", "vm-1", "--repository", "repo"]
EDIT = ["job", "edit", "--id", "job-1"]


class BackupModeFlagTests(unittest.TestCase):
    @staticmethod
    def _parse(*argv: str):
        return AltaStorParserBuilder().build().parse_args(["--base-url", "http://example.test", *argv])

    def test_create_and_edit_send_the_mode_only_when_it_is_given(self) -> None:
        service = JobService(None)
        self.assertNotIn("backup_mode", service.create_backup_job_payload(self._parse(*CREATE)))
        payload = service.create_backup_job_payload(self._parse(*CREATE, "--backup-mode", "differential"))
        self.assertEqual(payload["backup_mode"], "differential")
        self.assertEqual(
            service.build_edit_payload({"id": "job-1", "job_type": "backup"}, self._parse(*EDIT, "--backup-mode", "full")),
            {"backup_mode": "full"},
        )

    def test_a_copy_or_replication_job_takes_no_mode(self) -> None:
        for job_type in ("backup-copy", "replication"):
            with self.assertRaisesRegex(ValueError, "--backup-mode"):
                JobService(None).build_edit_payload(
                    {"id": "job-1", "name": "x", "job_type": job_type}, self._parse(*EDIT, "--backup-mode", "full")
                )


if __name__ == "__main__":
    unittest.main()
