# SPDX-License-Identifier: Apache-2.0
# Copyright © 2026 Norvitex OÜ (AltaStor.com)

from __future__ import annotations

import base64
import os
import shutil
import socket
import struct
import tempfile
import threading
import unittest
import uuid
import zlib
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from pyVmomi import vim

from python.srv.core.nbd_client import NbdError, NbdReader
from python.srv.core.task_executor import TaskStopRequested
from python.srv.plugins.hypervisor import QuiesceFailedError
from python.srv.plugins.vcenter import esxi_restore, esxi_ssh
from python.srv.plugins.vcenter import vcenter as vcenter_module
from python.srv.plugins.vcenter.vcenter import VCenterNode
from python.srv.services.restore_chains import ChainLayer, DiskChain, PluginArguments
from python.tests.srv.pve.fake_ssh import ed25519_host_key, key_line
from python.tests.srv.vcenter.fake_esxi import VMX, FakeEsxi, FakeVm

MIB = 1 << 20
VMX_PATH = "/vmfs/volumes/datastore1/web 01/web 01.vmx"


class NbdServer:
    """The least of an NBD server a read-only client needs: the newstyle handshake and reads of one image."""

    def __init__(self, folder: Path, image: bytes, *, fail_at: int | None = None) -> None:
        self.image = image
        self.fail_at = fail_at
        self.path = str(folder / f"nbd-{uuid.uuid4().hex[:12]}.sock")
        self._listener = socket.socket(socket.AF_UNIX)
        self._listener.bind(self.path)
        self._listener.listen(1)
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        connection, _address = self._listener.accept()
        stream = connection.makefile("rwb")
        stream.write(b"NBDMAGICIHAVEOPT" + struct.pack(">H", 3))
        stream.flush()
        stream.read(4 + 16)
        stream.write(struct.pack(">QH", len(self.image), 1))
        stream.flush()
        while True:
            request = stream.read(28)
            if len(request) < 28:
                return
            _magic, _flags, kind, handle, offset, length = struct.unpack(">IHHQQI", request)
            if kind == 2:
                return
            failed = self.fail_at is not None and offset <= self.fail_at < offset + length
            stream.write(struct.pack(">IIQ", 0x67446698, 5 if failed else 0, handle))
            if not failed:
                stream.write(self.image[offset : offset + length])
            stream.flush()


class EsxiTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.host = FakeEsxi(self.root)
        self.addCleanup(self.host.close)
        for datastore in ("datastore1", "datastore2"):
            self.host.path(f"/vmfs/volumes/{datastore}").mkdir(parents=True)


class VmxTests(unittest.TestCase):
    def test_settings_are_changed_added_and_removed_and_the_rest_stays(self) -> None:
        text = esxi_ssh.edit_vmx('a = "1"\n# note\nCtkEnabled = "FALSE"\nb = "2"\n', {"ctkEnabled": "TRUE", "b": None, "c": "3"})

        self.assertEqual(text, 'a = "1"\n# note\nCtkEnabled = "TRUE"\nc = "3"\n')

    def test_a_restored_vm_is_a_new_one_on_its_restored_disks_and_networks(self) -> None:
        text = esxi_ssh.restored_vmx(
            VMX,
            name='web "02"',
            disk_files={"scsi0:0": "web-02.vmdk", "scsi0:1": "/vmfs/volumes/datastore2/web-02/web-02_1.vmdk"},
            adapters=[
                {"mac": "00:50:56:01:02:03", "network": "DMZ2", "connected": True},
                {"mac": "00:0c:29:aa:bb:cc", "network": "Lab", "connected": False},
            ],
            keep_mac_addresses=False,
            nvram="web-02.nvram",
        )
        entries = esxi_ssh.vmx_entries(text)

        self.assertEqual(entries["displayname"], "web |2202|22")
        self.assertEqual(entries["scsi0:0.filename"], "web-02.vmdk")
        self.assertEqual(entries["scsi0:1.filename"], "/vmfs/volumes/datastore2/web-02/web-02_1.vmdk")
        self.assertFalse([key for key in entries if key.startswith("scsi0:2")], "a disk the backup lacks is left out")
        self.assertEqual(entries["sata0:0.startconnected"], "FALSE")
        self.assertEqual((entries["ethernet0.networkname"], entries["ethernet0.startconnected"]), ("Lab", "FALSE"))
        self.assertEqual(entries["ethernet1.networkname"], "DMZ2")
        self.assertEqual(entries["ethernet1.addresstype"], "generated")
        for key in ("uuid.bios", "uuid.location", "vc.uuid", "ethernet0.generatedaddress", "ethernet1.address"):
            self.assertNotIn(key, entries)
        self.assertEqual((entries["uuid.action"], entries["nvram"], entries["firmware"]), ("create", "web-02.nvram", "efi"))
        self.assertEqual(entries["memsize"], "4096")

    def test_mac_addresses_are_kept_on_request(self) -> None:
        entries = esxi_ssh.vmx_entries(
            esxi_ssh.restored_vmx(VMX, name="x", disk_files={}, adapters=[], keep_mac_addresses=True, nvram=None)
        )

        self.assertEqual((entries["ethernet0.addresstype"], entries["ethernet0.address"]), ("static", "00:0c:29:aa:bb:cc"))
        self.assertEqual(entries["ethernet1.address"], "00:50:56:01:02:03")
        self.assertNotIn("nvram", entries)

    def test_the_slot_of_a_disk_comes_from_its_controller(self) -> None:
        for kind, expected in (("paravirtual", "scsi1:4"), ("sata", "sata1:4"), ("nvme", "nvme1:4"), ("ide", "ide1:4")):
            self.assertEqual(
                esxi_ssh.disk_slot({"controller_type": kind, "controller_bus": 1, "unit_number": 4}), expected
            )
        self.assertIsNone(esxi_ssh.disk_slot({"controller_type": None, "controller_bus": 0, "unit_number": 0}))


class ShellTests(EsxiTestCase):
    def test_the_check_returns_the_key_to_pin(self) -> None:
        with esxi_ssh.EsxiShell(esxi_ssh.EsxiSsh("127.0.0.1", "root", "secret", self.host.ssh.port)) as shell:
            self.assertEqual(shell.prove(), key_line(self.host.ssh.host_keys[0]))

    def test_another_host_key_and_a_wrong_password_are_refused_with_what_to_do(self) -> None:
        good = self.host.access
        for access, expected in (
            (esxi_ssh.EsxiSsh(good.host, "root", "secret", good.port, key_line(ed25519_host_key())), "enter its password again"),
            (esxi_ssh.EsxiSsh(good.host, "root", "wrong", good.port, good.host_key), "refused user root"),
        ):
            with self.subTest(expected=expected), self.assertRaisesRegex(esxi_ssh.SshError, expected):
                esxi_ssh.EsxiShell(access).connect()

    def test_ssh_that_is_off_is_explained(self) -> None:
        with socket.create_server(("127.0.0.1", 0)) as unused:
            port = unused.getsockname()[1]

        with self.assertRaisesRegex(esxi_ssh.SshUnreachableError, "TSM-SSH"):
            esxi_ssh.EsxiShell(esxi_ssh.EsxiSsh("127.0.0.1", "root", "secret", port)).connect()

    def test_the_saved_files_leave_guestinfo_out(self) -> None:
        self.host.add_vm("7", VMX_PATH)
        self.host.path(VMX_PATH).with_name("web 01.nvram").write_bytes(b"\xff" * 4096)

        with esxi_ssh.EsxiShell(self.host.access) as shell:
            files = esxi_ssh.saved_vm_files(shell, "[datastore1] web 01/web 01.vmx")

        vmx, nvram = esxi_ssh.load_vm_files(files)
        self.assertNotIn("hunter2", vmx)
        self.assertIn('guestOS = "debian11-64"', vmx)
        self.assertEqual(nvram, b"\xff" * 4096)


class NodeOverSshTests(EsxiTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.host.add_vm("7", VMX_PATH)
        disk = vim.vm.device.VirtualDisk(key=2000, controllerKey=1000, unitNumber=0)
        controller = vim.vm.device.ParaVirtualSCSIController(key=1000, busNumber=0)
        self.vm = FakeVm(self.host, "7", devices=[controller, disk])
        self.node = VCenterNode("127.0.0.1", "root", "secret", ssh=self.host.access)
        self.node.si = MagicMock()
        self.node.si.CurrentTime.return_value = datetime(2026, 12, 23, tzinfo=timezone.utc)
        self.addCleanup(self.node.disconnect)
        for patched in (
            patch.object(self.node, "_get_vm", side_effect=lambda _name: self.vm),
            patch.object(vcenter_module, "SSH_RESULT_SECONDS", 0.2),
            patch.object(vcenter_module, "TASK_POLL_SECONDS", 0.05),
        ):
            patched.start()
            self.addCleanup(patched.stop)

    def test_a_snapshot_is_made_and_removed_by_the_host(self) -> None:
        self.host.vms["7"]["snapshots"].append({"id": 40, "name": "admin's", "quiesced": False})
        self.host.vms["7"]["next"] = 41

        self.assertEqual(self.node.create_backup_snapshot("web 01", snapshot_name="FullBackup_1"), "FullBackup_1")
        self.assertEqual(self.host.vms["7"]["snapshots"][-1], {"id": 41, "name": "FullBackup_1", "quiesced": True})
        self.node.remove_snapshot("web 01", "FullBackup_1")

        self.assertEqual([item["id"] for item in self.host.vms["7"]["snapshots"]], [40])

    def test_a_snapshot_the_host_did_not_make_is_an_error(self) -> None:
        self.host.fail["vmsvc/snapshot.create"] = (0, "Create Snapshot:\nCreate snapshot failed")

        with self.assertRaisesRegex(RuntimeError, "did not make the snapshot.*Create snapshot failed"):
            self.node.create_backup_snapshot("web 01")

    def test_a_failed_quiesce_is_told_apart(self) -> None:
        self.host.fail["vmsvc/snapshot.create"] = (0, "Create snapshot failed")
        self.vm.recentTask = [
            SimpleNamespace(
                info=SimpleNamespace(
                    descriptionId="VirtualMachine.createSnapshot",
                    state="error",
                    error=vim.fault.ApplicationQuiesceFault(),
                    queueTime=datetime(2026, 12, 23, 1, tzinfo=timezone.utc),
                )
            )
        ]

        with patch.object(self.node, "_quiesce_failure_reason", return_value=None), self.assertRaises(QuiesceFailedError):
            self.node.create_backup_snapshot("web 01")

    def test_a_snapshot_that_stays_is_an_error(self) -> None:
        self.node.create_backup_snapshot("web 01", snapshot_name="FullBackup_1")
        self.host.fail["vmsvc/snapshot.remove"] = (0, "Remove Snapshot:\nRemove snapshot failed")

        with self.assertRaisesRegex(RuntimeError, "did not remove snapshot"):
            self.node.remove_snapshot("web 01", "FullBackup_1")

    def test_cbt_is_switched_on_in_the_file_of_a_powered_off_vm(self) -> None:
        self.assertTrue(self.node.ensure_cbt_enabled("web 01"))

        entries = esxi_ssh.vmx_entries(self.host.path(VMX_PATH).read_text(encoding="utf-8"))
        self.assertEqual((entries["ctkenabled"], entries["scsi0:0.ctkenabled"]), ("TRUE", "TRUE"))
        self.assertEqual(entries["guestinfo.password"], "hunter2")
        self.assertFalse(self.node.ensure_cbt_enabled("web 01"), "it is on already")
        self.assertEqual(self.node.cbt_unavailable, "")

    def test_the_file_of_a_running_vm_or_one_with_snapshots_is_left_alone(self) -> None:
        before = self.host.path(VMX_PATH).read_bytes()
        self.vm._power_state = "poweredOn"
        self.assertFalse(self.node.ensure_cbt_enabled("web 01"))
        self.assertIn("running", self.node.cbt_unavailable)

        self.vm._power_state = "poweredOff"
        self.node.cbt_unavailable = ""
        self.host.vms["7"]["snapshots"].append({"id": 1, "name": "x", "quiesced": False})
        self.assertFalse(self.node.ensure_cbt_enabled("web 01"))

        self.assertIn("snapshots", self.node.cbt_unavailable)
        self.assertEqual(self.host.path(VMX_PATH).read_bytes(), before)

    def test_disks_are_consolidated_only_while_no_snapshot_would_be_lost(self) -> None:
        state = self.host.vms["7"]
        state["needs_consolidation"] = True
        state["snapshots"].append({"id": 1, "name": "admin's", "quiesced": False})
        with self.assertRaisesRegex(RuntimeError, "other snapshots"):
            self.node.consolidate_disks("web 01")
        self.assertEqual(len(state["snapshots"]), 1)

        state["snapshots"].clear()
        self.assertTrue(self.node.consolidate_disks("web 01"))

    def test_an_unpinned_host_gets_no_password(self) -> None:
        self.node.ssh = esxi_ssh.EsxiSsh("127.0.0.1", "root", "secret", self.host.ssh.port)

        with self.assertRaisesRegex(RuntimeError, "not pinned"):
            self.node.create_backup_snapshot("web 01")
        self.assertEqual(self.host.ssh.logins, [])


class RestoreTests(EsxiTestCase):
    def setUp(self) -> None:
        super().setUp()
        first = bytearray(9 * MIB + 512)
        first[0:3] = b"MBR"
        first[5 * MIB + 7 : 5 * MIB + 10] = b"mid"
        first[-4:] = b"last"
        second = bytearray(2 * MIB)
        self.images = [bytes(first), bytes(second)]
        self.fail_at: int | None = None
        self.events: list[dict] = []
        self.on_event = self.events.append
        chains = [
            DiskChain(f"Hard disk {n}", n, f"Hard disk {n}", len(image), False, (ChainLayer("rp", "/b", f"d{n}", "full"),))
            for n, image in enumerate(self.images, start=1)
        ]

        @contextmanager
        def served(index, _chain, _arguments):
            with NbdReader(NbdServer(self.root, self.images[index - 1], fail_at=self.fail_at).path) as reader:
                yield reader

        for patched in (
            patch.object(esxi_restore, "served_chain", served),
            patch.object(esxi_restore.restore_chains, "disk_chains", return_value=chains),
            patch.object(esxi_restore.restore_chains, "plugin_arguments", return_value=[PluginArguments(())] * 2),
        ):
            patched.start()
            self.addCleanup(patched.stop)

    def restore(self, **parameters):
        files = {
            "vmx": base64.b64encode(VMX.encode()).decode(),
            "nvram": base64.b64encode(zlib.compress(b"efi-state")).decode(),
        }
        disk = {"controller_type": "paravirtual", "controller_bus": 0}
        return esxi_restore.run_restore(
            {"id": "task-1", "parameters": parameters},
            ssh=self.host.access,
            manifest={"esxi_vm_files": files, "disks": [{**disk, "unit_number": 0}, {**disk, "unit_number": 1}]},
            point={"id": "rp"},
            repository={"type": "local"},
            manifest_path="",
            encryption_key="",
            target_vm_name="web 02",
            target_host_name="esx",
            datastores=["datastore1", "datastore2"],
            home_datastore="datastore1",
            provisioning=[
                {"thin_provisioned": True, "eager_zeroed": False},
                {"thin_provisioned": False, "eager_zeroed": True},
            ],
            adapters=[],
            progress_callback=self.on_event,
        )

    def test_the_vm_is_made_with_the_data_of_its_backup(self) -> None:
        result = self.restore(power_on=True)

        base = esxi_restore._sanitize_name("web 02")
        first = self.host.path(f"/vmfs/volumes/datastore1/{base}/{base}-flat.vmdk")
        second = self.host.path(f"/vmfs/volumes/datastore2/{base}/{base}_1-flat.vmdk")
        self.assertEqual(first.read_bytes(), self.images[0])
        self.assertEqual(second.read_bytes(), self.images[1])
        self.assertEqual(first.with_name(f"{base}.nvram").read_bytes(), b"efi-state")
        self.assertEqual([words[4] for words in self.host.commands("vmkfstools")], ["thin", "eagerzeroedthick"])
        self.assertEqual(result["transferred_bytes"], 2 * MIB + 512, "blocks of zeros are not sent")
        vm = self.host.vms[result["vm_id"]]
        self.assertEqual(vm["entries"]["displayname"], "web 02")
        self.assertEqual(vm["entries"]["scsi0:0.filename"], f"{base}.vmdk")
        self.assertEqual(vm["entries"]["scsi0:1.filename"], f"/vmfs/volumes/datastore2/{base}/{base}_1.vmdk")
        self.assertEqual(self.host.powered_on, [result["vm_id"]])

    def assert_nothing_left(self) -> None:
        self.assertEqual(self.host.vms, {})
        for datastore in ("datastore1", "datastore2"):
            self.assertEqual(os.listdir(self.host.path(f"/vmfs/volumes/{datastore}")), [])

    def test_a_failure_takes_back_what_was_made(self) -> None:
        def unreadable() -> None:
            self.fail_at = 5 * MIB

        def unregistered() -> None:
            self.fail_at = None
            self.host.fail["solo/registervm"] = (1, "msg.already.exists")

        def without_flat_file() -> None:
            self.host.fail.clear()
            self.host.flat_files = False

        for prepare, expected in (
            (unreadable, "could not be read"),
            (unregistered, "msg.already.exists"),
            (without_flat_file, "VMFS or NFS"),
        ):
            with self.subTest(expected=expected):
                prepare()
                with self.assertRaisesRegex(esxi_restore.EsxiSshRestoreError, expected):
                    self.restore()
                self.assert_nothing_left()

    def test_a_stop_takes_back_what_was_made(self) -> None:
        with patch.object(esxi_restore, "cancel_requested", return_value=True), self.assertRaises(TaskStopRequested):
            self.restore()

        self.assert_nothing_left()

    def test_a_folder_that_is_there_already_is_not_touched(self) -> None:
        base = esxi_restore._sanitize_name("web 02")
        taken = self.host.path(f"/vmfs/volumes/datastore2/{base}")
        taken.mkdir()
        (taken / "keep.txt").write_text("mine")

        with self.assertRaisesRegex(esxi_restore.EsxiSshRestoreError, "restore under another name"):
            self.restore()

        self.assertEqual((taken / "keep.txt").read_text(), "mine")
        self.assertEqual(os.listdir(self.host.path("/vmfs/volumes/datastore1")), [])

    def test_a_vm_that_does_not_start_is_kept_with_a_warning(self) -> None:
        self.host.fail["vmsvc/power.on"] = (1, "Power on failed")

        result = self.restore(power_on=True)

        self.assertIn(result["vm_id"], self.host.vms)
        self.assertIsNone(result["power_state"])
        self.assertEqual([e["warning"]["code"] for e in self.events if e.get("warning")], ["power_on_failed"])

    def test_an_error_of_the_last_write_is_not_lost(self) -> None:
        target = MagicMock()
        order: list[object] = []
        target.set_pipelined.side_effect = lambda value: order.append(value)
        target.write.side_effect = lambda data: order.append(len(data))
        with NbdReader(NbdServer(self.root, b"x" * MIB).path) as reader:
            esxi_restore.copy_disk(reader, target, on_progress=lambda *_: None)

        self.assertEqual(order, [MIB, False, 32768])


class NbdReaderTests(EsxiTestCase):
    def test_a_read_error_is_raised(self) -> None:
        with NbdReader(NbdServer(self.root, b"a" * 4096, fail_at=0).path) as reader:
            self.assertEqual(reader.size, 4096)
            with self.assertRaises(NbdError):
                reader.read(0, 512)


if __name__ == "__main__":
    unittest.main()
