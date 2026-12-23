# SPDX-License-Identifier: Apache-2.0
# Copyright © 2026 Norvitex OÜ (AltaStor.com)

from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from python.srv.core.mongo_db_wrapper import HYPERVISORS, RESOURCES_BY_HV
from python.srv.plugins import build_hypervisor_plugin
from python.srv.plugins.pve.ssh import key_fingerprint
from python.srv.plugins.vcenter import disk_transport, esxi_ssh
from python.srv.services import inventory_management
from python.srv.services.api_errors import ApiError
from python.srv.services.engine import inventory_admin, inventory_records, replication_settings, restore_start
from python.tests.srv.pve.fake_ssh import ed25519_host_key, key_line
from python.tests.srv.vcenter.fake_esxi import FakeEsxi


class ApiNode:
    service_type = "HostAgent"

    def __init__(self, *_args: object, **_options: object) -> None:
        pass

    def __enter__(self) -> "ApiNode":
        return self

    def __exit__(self, *_exc: object) -> None:
        pass

    def get_service_type(self) -> str:
        return self.service_type

    def managed_host(self) -> dict:
        return {}

    def clustered_host_name(self) -> None:
        return None


class EsxiSshInventoryTests(unittest.TestCase):
    def setUp(self) -> None:
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        self.host = FakeEsxi(root)
        self.addCleanup(self.host.close)
        self.node = type("Node", (ApiNode,), {})
        for catalog in (HYPERVISORS, RESOURCES_BY_HV):
            catalog.clear()
            self.addCleanup(catalog.clear)
        for patched in (
            patch.object(inventory_management, "_endpoint_reachable", return_value=True),
            patch("python.srv.plugins.vcenter.vcenter.VCenterNode", self.node),
        ):
            patched.start()
            self.addCleanup(patched.stop)

    def add(self, **fields: object) -> dict:
        return inventory_admin.create_inventory_record(
            {
                "name": "free-esxi",
                "type": "esxi-ssh",
                "address": "127.0.0.1",
                "username": "root",
                "password": "secret",
                "insecure": True,
                "ssh_port": self.host.ssh.port,
                **fields,
            }
        )

    def refused(self, call) -> ApiError:
        with self.assertRaises(ApiError) as caught:
            call()
        return caught.exception

    def test_it_is_a_vsphere_inventory_with_the_host_key_pinned(self) -> None:
        created = self.add()

        self.assertEqual((created["type"], created["kind"], created["via_ssh"]), ("vsphere", "vcenter", True))
        own_key = key_line(self.host.ssh.host_keys[0])
        self.assertEqual(created["connection"]["ssh_port"], self.host.ssh.port)
        self.assertEqual(created["connection"]["ssh_host_key"], key_fingerprint(own_key))
        stored = HYPERVISORS[created["id"]]
        self.assertEqual(stored["metadata"]["ssh"], {"port": self.host.ssh.port, "host_key": own_key})
        self.assertEqual(disk_transport.resolve_access(stored, settings={"api": "soap", "vddk_library": None})["api"], "vddk")

    def test_sessions_get_the_ssh_access_and_those_of_other_inventories_do_not(self) -> None:
        stored = HYPERVISORS[self.add()["id"]]
        plain = {**stored, "metadata": {key: value for key, value in stored["metadata"].items() if key != "ssh"}}
        with patch("python.srv.plugins.vcenter.vcenter.VCenterNode") as made:
            build_hypervisor_plugin(stored)
            build_hypervisor_plugin(plain)

        self.assertEqual(made.call_args_list[0].kwargs["ssh"], self.host.access)
        self.assertNotIn("ssh", made.call_args_list[1].kwargs)

    def test_a_host_without_ssh_or_with_another_password_is_not_added(self) -> None:
        wrong = self.refused(lambda: self.add(password="other"))
        self.assertEqual((wrong.code, wrong.details["service"]), ("inventory_unreachable", "ssh"))
        self.assertEqual(wrong.details["port"], self.host.ssh.port)
        off = self.refused(lambda: self.add(ssh_port=1))
        self.assertEqual(off.details["reason"], "unreachable")
        self.assertIn("TSM-SSH", off.message)
        self.assertEqual(list(HYPERVISORS), [])

    def test_a_vcenter_is_refused(self) -> None:
        self.node.service_type = "VirtualCenter"

        error = self.refused(self.add)

        self.assertEqual(error.details["reason"], "not_esxi")
        self.assertEqual(self.host.ssh.logins, [])

    def test_what_does_not_fit_the_type_is_refused(self) -> None:
        for fields in ({"api": "soap"}, {"ssh_port": 70000}, {"type": "vsphere"}):
            with self.subTest(fields=fields):
                self.assertEqual(self.refused(lambda: self.add(**fields)).code, "invalid_inventory")

    def test_a_new_host_key_is_refused_until_the_password_is_entered_again(self) -> None:
        record_id = self.add()["id"]
        self.host.ssh.host_keys[:] = [ed25519_host_key()]

        self.assertEqual(inventory_admin.test_inventory(record_id)["status"], "error")
        self.assertIn("host key", HYPERVISORS[record_id]["status_error"])

        edited = inventory_admin.edit_inventory_record(record_id, {"password": "secret"})
        self.assertEqual(edited["status"], "available")
        self.assertEqual(HYPERVISORS[record_id]["metadata"]["ssh"]["host_key"], key_line(self.host.ssh.host_keys[0]))

    def test_replicas_and_in_place_restores_are_refused(self) -> None:
        inventory = inventory_records.resolve_inventory(record_id=self.add()["id"])

        self.assertIn(
            esxi_ssh.LABEL,
            replication_settings.platform_mismatch({"hypervisor_kind": "vcenter"}, {}, inventory) or "",
        )
        manifest = {"esxi_vm_files": {"vmx": "eA=="}}
        restore_start._ensure_restorable_over_ssh(inventory, manifest, "new_vm")
        in_place = self.refused(lambda: restore_start._ensure_restorable_over_ssh(inventory, manifest, "in_place"))
        self.assertEqual(in_place.code, "restore_mode_unsupported")
        without = self.refused(lambda: restore_start._ensure_restorable_over_ssh(inventory, {}, "new_vm"))
        self.assertEqual(without.code, "restore_option_unsupported")


if __name__ == "__main__":
    unittest.main()
