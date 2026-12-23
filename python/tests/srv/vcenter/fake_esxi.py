# SPDX-License-Identifier: Apache-2.0
# Copyright © 2026 Norvitex OÜ (AltaStor.com)

"""An ESXi host over SSH for tests: vim-cmd, vmkfstools and the datastores of FakeSshNode's scratch folder, and the
VM objects its API would show for them."""

from __future__ import annotations

import shlex
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from python.srv.plugins.vcenter.esxi_ssh import COMMAND_PATH, EsxiSsh, vmx_entries
from python.tests.srv.pve.fake_ssh import FakeSshNode, key_line

VMX = """.encoding = "UTF-8"
config.version = "8"
virtualHW.version = "19"
displayName = "web 01"
guestOS = "debian11-64"
firmware = "efi"
nvram = "web 01.nvram"
memSize = "4096"
numvcpus = "2"
scsi0.present = "TRUE"
scsi0.virtualDev = "pvscsi"
scsi0:0.present = "TRUE"
scsi0:0.deviceType = "scsi-hardDisk"
scsi0:0.fileName = "web 01-000001.vmdk"
scsi0:1.present = "TRUE"
scsi0:1.deviceType = "scsi-hardDisk"
scsi0:1.fileName = "/vmfs/volumes/other/data.vmdk"
scsi0:2.present = "TRUE"
scsi0:2.deviceType = "scsi-hardDisk"
scsi0:2.mode = "independent-persistent"
scsi0:2.fileName = "scratch.vmdk"
sata0.present = "TRUE"
sata0:0.present = "TRUE"
sata0:0.deviceType = "cdrom-image"
sata0:0.fileName = "/vmfs/volumes/iso/debian.iso"
ethernet0.present = "TRUE"
ethernet0.virtualDev = "vmxnet3"
ethernet0.networkName = "VM Network"
ethernet0.addressType = "generated"
ethernet0.generatedAddress = "00:0c:29:aa:bb:cc"
ethernet0.generatedAddressOffset = "0"
ethernet1.present = "TRUE"
ethernet1.networkName = "DMZ"
ethernet1.addressType = "static"
ethernet1.address = "00:50:56:01:02:03"
uuid.bios = "56 4d 11 22 33 44 55 66-77 88 99 aa bb cc dd ee"
uuid.location = "56 4d 11 22 33 44 55 66-77 88 99 aa bb cc dd ee"
vc.uuid = "52 11 22 33 44 55 66 77-88 99 aa bb cc dd ee ff"
guestinfo.password = "hunter2"
"""


class FakeEsxi:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.ssh = FakeSshNode(root, password="secret", handler=self._run)
        self.vms: dict[str, dict[str, Any]] = {}
        self.fail: dict[str, tuple[int, str]] = {}
        self.powered_on: list[str] = []
        self.flat_files = True

    @property
    def access(self) -> EsxiSsh:
        return EsxiSsh("127.0.0.1", "root", "secret", self.ssh.port, key_line(self.ssh.host_keys[0]))

    def close(self) -> None:
        self.ssh.close()

    def path(self, path: str) -> Path:
        return self.root / path.lstrip("/")

    def commands(self, name: str) -> list[list[str]]:
        return [words for words in map(self._words, self.ssh.commands) if words[0] == name]

    @staticmethod
    def _words(command: str) -> list[str]:
        assert command.startswith(COMMAND_PATH), command
        return shlex.split(command[len(COMMAND_PATH) :])

    def add_vm(self, vm_id: str, vmx_path: str, text: str = VMX) -> None:
        path = self.path(vmx_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        self.vms[vm_id] = {"vmx": vmx_path, "snapshots": [], "entries": vmx_entries(text), "next": 1}

    def _run(self, command: str, _stdin: bytes) -> tuple[int, bytes, bytes]:
        words = self._words(command)
        action = words[1] if words[0] == "vim-cmd" else words[0]
        if action in self.fail:
            status, message = self.fail[action]
            return status, message.encode(), b""
        if words[0] == "vim-cmd":
            return self._vim_cmd(action, words[2:])
        if words[0] == "vmkfstools":
            size, path = int(words[words.index("-c") + 1]), self.path(words[-1])
            path.write_text("# Disk DescriptorFile\n")
            if self.flat_files:
                with open(path.with_name(f"{path.stem}-flat.vmdk"), "wb") as handle:
                    handle.truncate(size)
            return 0, b"Create: 100% done.\n", b""
        done = subprocess.run(
            [str(self.path(word)) if word.startswith("/vmfs/") else word for word in words], capture_output=True
        )
        return done.returncode, done.stdout, done.stderr

    def _vim_cmd(self, action: str, arguments: list[str]) -> tuple[int, bytes, bytes]:
        if action == "vmsvc/getallvms":
            return 0, b"Vmid Name File Guest OS Version Annotation\n", b""
        if action == "solo/registervm":
            vm_id = str(max([0, *map(int, self.vms)]) + 1)
            text = self.path(arguments[0]).read_text(encoding="utf-8")
            self.vms[vm_id] = {"vmx": arguments[0], "snapshots": [], "entries": vmx_entries(text), "next": 1}
            return 0, f"{vm_id}\n".encode(), b""
        vm = self.vms[arguments[0]]
        if action == "vmsvc/snapshot.create":
            _id, name, _description, memory, quiesce = arguments
            assert memory == "0"
            vm["snapshots"].append({"id": vm["next"], "name": name, "quiesced": quiesce == "1"})
            vm["next"] += 1
            return 0, b"Create Snapshot:\n", b""
        if action == "vmsvc/snapshot.remove":
            vm["snapshots"] = [item for item in vm["snapshots"] if item["id"] != int(arguments[1])]
            return 0, b"Remove Snapshot:\n", b""
        if action == "vmsvc/snapshot.removeall":
            vm["snapshots"] = []
            vm["consolidated"] = True
            return 0, b"Remove All Snapshots:\n", b""
        if action == "vmsvc/reload":
            vm["entries"] = vmx_entries(self.path(vm["vmx"]).read_text(encoding="utf-8"))
            return 0, b"", b""
        if action == "vmsvc/power.on":
            self.powered_on.append(arguments[0])
            return 0, b"Powering on VM:\n", b""
        if action == "vmsvc/unregister":
            del self.vms[arguments[0]]
            return 0, b"", b""
        return 1, b"", f"Invalid command '{action}'.".encode()


class FakeVm:
    """What the read-only API shows of a VM of FakeEsxi."""

    def __init__(self, host: FakeEsxi, vm_id: str, *, power_state: str = "poweredOff", devices: list[Any] | None = None) -> None:
        self._host = host
        self._moId = vm_id
        self._power_state = power_state
        self._devices = devices or []
        self.recentTask: list[Any] = []

    @property
    def _state(self) -> dict[str, Any]:
        return self._host.vms[self._moId]

    @property
    def snapshot(self) -> Any:
        snapshots = [
            SimpleNamespace(name=item["name"], id=item["id"], quiesced=item["quiesced"], childSnapshotList=[])
            for item in self._state["snapshots"]
        ]
        return SimpleNamespace(rootSnapshotList=snapshots) if snapshots else None

    @property
    def runtime(self) -> Any:
        needed = bool(self._state.get("needs_consolidation")) and not self._state.get("consolidated")
        return SimpleNamespace(powerState=self._power_state, consolidationNeeded=needed)

    @property
    def config(self) -> Any:
        entries = self._state["entries"]
        datastore, _, file = self._state["vmx"].removeprefix("/vmfs/volumes/").partition("/")
        return SimpleNamespace(
            files=SimpleNamespace(vmPathName=f"[{datastore}] {file}"),
            changeTrackingEnabled=entries.get("ctkenabled", "").upper() == "TRUE",
            extraConfig=[SimpleNamespace(key=key, value=value) for key, value in entries.items()],
            hardware=SimpleNamespace(device=self._devices),
        )
