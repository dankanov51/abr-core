# SPDX-License-Identifier: Apache-2.0
# Copyright © 2026 Norvitex OÜ (AltaStor.com)

"""What an ESXi host without a licence does over SSH, because its API is read-only.

The free ESXi answers every changing API call with vim.fault.RestrictedVersion, but reads of the inventory and of the
disks work. An inventory of the type "esxi-ssh" is a vSphere inventory whose metadata holds "ssh": the port and the
pinned host key. Its sessions read over the API and the VDDK transport as those of any other host, and make and remove
snapshots, switch on changed block tracking and create VMs with the host's own commands, vim-cmd and vmkfstools.
"""

from __future__ import annotations

import base64
import logging
import re
import zlib
from dataclasses import dataclass
from typing import Any, Iterable, Sequence

from ..pve.ssh import (
    DEFAULT_PORT,
    CommandResult,
    NodeShell,
    SshAuthError,
    SshError,
    SshHostKeyError,
    SshUnreachableError,
    key_fingerprint,
    quote_command,
)

logger = logging.getLogger(__name__)

INVENTORY_TYPE = "esxi-ssh"
LABEL = "VMware Standalone - SSH"
# A command over SSH gets the PATH of sshd, which on some releases lacks /sbin.
COMMAND_PATH = "export PATH=/bin:/sbin:/usr/bin:/usr/sbin;"
VOLUMES = "/vmfs/volumes"
VM_FILES_MAX_BYTES = 4 << 20

_VMX_LINE = re.compile(r'^\s*([^#=\s][^=]*?)\s*=\s*"(.*)"\s*$')
_DATASTORE_PATH = re.compile(r"^\[([^\]]+)\]\s*(.+)$")


@dataclass(frozen=True)
class EsxiSsh:
    """How the host of an inventory is reached over SSH, with the account of its API."""

    host: str
    user: str
    password: str
    port: int = DEFAULT_PORT
    host_key: str = ""


def uses_ssh(record: dict[str, Any] | None) -> bool:
    metadata = record.get("metadata") if isinstance(record, dict) else None
    return isinstance(metadata, dict) and isinstance(metadata.get("ssh"), dict)


def connection(metadata: Any) -> EsxiSsh | None:
    """The SSH access of an inventory's metadata, or None for one that changes its VMs over the API."""
    if not isinstance(metadata, dict) or not isinstance(metadata.get("ssh"), dict):
        return None
    credentials = metadata.get("credentials") if isinstance(metadata.get("credentials"), dict) else {}
    ssh = metadata["ssh"]
    return EsxiSsh(
        host=str(metadata.get("host") or ""),
        user=str(credentials.get("username") or ""),
        password=str(credentials.get("password") or ""),
        port=int(ssh.get("port") or DEFAULT_PORT),
        host_key=str(ssh.get("host_key") or ""),
    )


def node_options(metadata: Any) -> dict[str, EsxiSsh]:
    """The argument VCenterNode takes for an inventory over SSH, and none for any other."""
    ssh = connection(metadata)
    return {"ssh": ssh} if ssh is not None else {}


def host_key_fingerprint(host_key: Any) -> str | None:
    return key_fingerprint(str(host_key)) if host_key else None


def explained(exc: SshError, ssh: EsxiSsh) -> SshError:
    """The same kind of error, saying what to do about it on an ESXi host."""
    if isinstance(exc, SshHostKeyError):
        return SshHostKeyError(
            f"The SSH host key of {ssh.host} is not the one SYS-PROTECT pinned for this host. If ESXi was installed "
            "again there, edit the inventory and enter its password again, which pins the new key; otherwise something "
            "answers in its place",
            port=ssh.port,
        )
    if isinstance(exc, SshAuthError):
        return SshAuthError(
            f"SSH on {ssh.host}:{ssh.port} refused user {ssh.user} with this password. The account needs shell access "
            "on the ESXi host, as root has",
            port=ssh.port,
        )
    if isinstance(exc, SshUnreachableError):
        return SshUnreachableError(
            f"{exc}. ESXi has SSH off by default: in the ESXi Host Client under Manage > Services start TSM-SSH and "
            "set its policy to start and stop with the host",
            port=ssh.port,
        )
    return exc


class EsxiShell:
    """One SSH connection to an ESXi host, for the commands that stand in for the API."""

    def __init__(self, ssh: EsxiSsh) -> None:
        self.ssh = ssh
        self.node = NodeShell(
            ssh.host,
            port=ssh.port,
            user=ssh.user,
            password=ssh.password,
            host_keys=[ssh.host_key] if ssh.host_key else None,
        )

    def __enter__(self) -> "EsxiShell":
        self.connect()
        return self

    def __exit__(self, *exc_info: Any) -> None:
        self.close()

    def connect(self) -> None:
        try:
            self.node.connect()
        except SshError as exc:
            raise explained(exc, self.ssh) from exc

    def close(self) -> None:
        self.node.close()

    def run(self, command: Sequence[str], *, timeout: float = 120.0, check: bool = True) -> CommandResult:
        self.connect()
        return self.node.run(f"{COMMAND_PATH} {quote_command(command)}", timeout=timeout, check=check)

    def vim_cmd(self, *arguments: str, timeout: float = 120.0, check: bool = True) -> CommandResult:
        return self.run(["vim-cmd", *arguments], timeout=timeout, check=check)

    def prove(self) -> str:
        """Logs in and asks the host for its VMs, which needs ESXi and an account that may manage it. Returns the host
        key for pinning."""
        self.connect()
        answer = self.vim_cmd("vmsvc/getallvms", check=False)
        if answer.status != 0:
            raise SshError(
                f"SSH to {self.ssh.host}:{self.ssh.port} works, but vim-cmd cannot list the VMs there: "
                f"{output_of(answer) or f'exit status {answer.status}'}. The account needs the administrator role on an "
                "ESXi host",
                port=self.ssh.port,
            )
        return self.node.host_key

    def create_snapshot(self, vm_id: str, name: str, description: str, *, quiesce: bool, timeout: float) -> CommandResult:
        return self.vim_cmd(
            "vmsvc/snapshot.create", vm_id, name, description, "0", "1" if quiesce else "0", timeout=timeout, check=False
        )

    def remove_snapshot(self, vm_id: str, snapshot_id: int, *, timeout: float) -> CommandResult:
        return self.vim_cmd("vmsvc/snapshot.remove", vm_id, str(snapshot_id), timeout=timeout, check=False)

    def remove_all_snapshots(self, vm_id: str, *, timeout: float) -> CommandResult:
        return self.vim_cmd("vmsvc/snapshot.removeall", vm_id, timeout=timeout, check=False)

    def reload(self, vm_id: str) -> None:
        self.vim_cmd("vmsvc/reload", vm_id)

    def register(self, vmx_path: str) -> str:
        """Registers a VM and returns its ID."""
        answer = self.vim_cmd("solo/registervm", vmx_path, timeout=300.0, check=False)
        lines = answer.text.split()
        if answer.status != 0 or not lines or not lines[-1].isdigit():
            raise SshError(f"ESXi did not register {vmx_path}: {output_of(answer) or f'exit status {answer.status}'}")
        return lines[-1]

    def unregister(self, vm_id: str) -> None:
        self.vim_cmd("vmsvc/unregister", vm_id)

    def read_file(self, path: str) -> bytes | None:
        self.connect()
        return self.node.read_file(path)

    def write_file(self, path: str, data: bytes) -> None:
        self.connect()
        self.node.write_file(path, data, mode=0o755 if path.endswith(".vmx") else 0o600)


def output_of(answer: CommandResult) -> str:
    """What a command said, on one line."""
    return " ".join(f"{answer.error_text} {answer.text}".split())[:500]


# ---- files -------------------------------------------------------------------------------------------------------


def file_path(datastore_path: str) -> str:
    """The path on the host of "[datastore] folder/file"."""
    match = _DATASTORE_PATH.match(str(datastore_path or "").strip())
    if match is None:
        raise ValueError(f"{datastore_path!r} is not a datastore path")
    return f"{VOLUMES}/{match.group(1)}/{match.group(2)}"


def vmx_entries(text: str) -> dict[str, str]:
    """The settings of a .vmx file by their lower-case names, which ESXi compares without regard to case."""
    entries: dict[str, str] = {}
    for line in text.splitlines():
        match = _VMX_LINE.match(line)
        if match:
            entries[match.group(1).lower()] = match.group(2)
    return entries


def vmx_value(text: str) -> str:
    """A text as a value of a .vmx file, where | marks an escaped character."""
    return "".join(f"|{ord(char):02X}" if char in '|"' or ord(char) < 32 else char for char in text)


def edit_vmx(text: str, changes: dict[str, str | None]) -> str:
    """The .vmx file with settings changed, added at its end, or removed where the value is None. Other lines stay."""
    pending = {key.lower(): (key, value) for key, value in changes.items()}
    lines: list[str] = []
    for line in text.splitlines():
        match = _VMX_LINE.match(line)
        change = pending.get(match.group(1).lower()) if match else None
        if match is None or change is None:
            lines.append(line)
            continue
        key, value = change
        if value is not None:
            lines.append(f'{match.group(1)} = "{value}"')
            pending[key.lower()] = (key, None)
    lines.extend(f'{key} = "{value}"' for key, value in pending.values() if value is not None)
    return "\n".join(lines) + "\n"


def decode_vmx(data: bytes) -> str:
    return data.decode("utf-8", "surrogateescape")


def encode_vmx(text: str) -> bytes:
    return text.encode("utf-8", "surrogateescape")


def saved_vm_files(shell: EsxiShell, vmx_datastore_path: str) -> dict[str, str]:
    """The VM's .vmx and .nvram for the manifest of a backup, which a restore over SSH makes the new VM from.

    The guestinfo settings stay out: they can hold passwords, and the manifest is not encrypted.
    """
    path = file_path(vmx_datastore_path)
    data = shell.read_file(path)
    if data is None:
        raise SshError(f"{path} is not on the ESXi host")
    text = decode_vmx(data)
    entries = vmx_entries(text)
    text = edit_vmx(text, {key: None for key in entries if key.startswith("guestinfo.")})
    files = {"vmx": base64.b64encode(encode_vmx(text)).decode()}
    nvram_name = entries.get("nvram", "")
    if nvram_name:
        nvram_path = nvram_name if nvram_name.startswith("/") else f"{path.rsplit('/', 1)[0]}/{nvram_name}"
        nvram = shell.read_file(nvram_path)
        if nvram is not None and len(nvram) <= VM_FILES_MAX_BYTES:
            files["nvram"] = base64.b64encode(zlib.compress(nvram)).decode()
    return files


def load_vm_files(files: Any) -> tuple[str, bytes | None] | None:
    """The .vmx and .nvram a manifest holds, or None for one from before or of another kind of inventory."""
    if not isinstance(files, dict) or not files.get("vmx"):
        return None
    vmx = decode_vmx(base64.b64decode(str(files["vmx"])))
    nvram = zlib.decompress(base64.b64decode(str(files["nvram"]))) if files.get("nvram") else None
    return vmx, nvram


# ---- a restored VM's .vmx ----------------------------------------------------------------------------------------

_SLOT = re.compile(r"^((?:scsi|sata|ide|nvme)\d+:\d+)\.(.+)$")
_ETHERNET = re.compile(r"^(ethernet(\d+))\.(.+)$")
_CONTROLLER_PREFIX = {"sata": "sata", "nvme": "nvme", "ide": "ide"}
# Settings that name the source VM, its place or its state, which ESXi writes anew for the restored one.
_DROPPED = (
    "uuid.bios",
    "uuid.location",
    "vc.uuid",
    "extendedconfigfile",
    "sched.swap.derivedname",
    "sched.swap.dir",
    "workingdir",
    "migrate.hostlog",
    "migrate.migrationid",
    "checkpoint.vmstate",
    "checkpoint.vmstate.readonly",
    "vmxstats.filename",
    "cleanshutdown",
)


def disk_slot(disk: dict[str, Any]) -> str | None:
    """The .vmx name of the place a disk of a manifest had, such as scsi0:1."""
    kind = str(disk.get("controller_type") or "").strip().lower()
    bus, unit = disk.get("controller_bus"), disk.get("unit_number")
    if not kind or bus is None or unit is None:
        return None
    return f"{_CONTROLLER_PREFIX.get(kind, 'scsi')}{int(bus)}:{int(unit)}"


def restored_vmx(
    text: str,
    *,
    name: str,
    disk_files: dict[str, str],
    adapters: Iterable[dict[str, Any]],
    keep_mac_addresses: bool,
    nvram: str | None,
) -> str:
    """The .vmx of the VM a backup is restored as.

    disk_files gives the restored .vmdk for each slot. A disk of the source VM that the backup does not hold is left
    out. adapters are the manifest's network adapters with the networks they are to be on.
    """
    entries = vmx_entries(text)
    changes: dict[str, str | None] = {key: None for key in _DROPPED if key in entries}
    changes["displayName"] = vmx_value(name)
    # A VM without uuid.bios gets a new one. With this setting it does so without asking whether it was moved or copied,
    # a question that would keep it from starting.
    changes["uuid.action"] = "create"
    changes["nvram"] = nvram

    slots: dict[str, set[str]] = {}
    for key in entries:
        match = _SLOT.match(key)
        if match:
            slots.setdefault(match.group(1), set()).add(match.group(2))
    for slot, settings in slots.items():
        kind = entries.get(f"{slot}.devicetype", "")
        if "cdrom" in kind.lower() or "atapi" in kind.lower():
            changes[f"{slot}.startConnected"] = "FALSE"
        elif slot not in disk_files and "filename" in settings:
            changes.update({f"{slot}.{setting}": None for setting in settings})
    for slot, path in disk_files.items():
        changes[f"{slot}.present"] = "TRUE"
        changes[f"{slot}.fileName"] = vmx_value(path)
        changes[f"{slot}.redo"] = None
        if f"{slot}.devicetype" not in entries:
            changes[f"{slot}.deviceType"] = "ata-hardDisk" if slot.startswith("ide") else (
                "scsi-hardDisk" if slot.startswith("scsi") else None
            )

    changes.update(_adapter_changes(entries, adapters, keep_mac_addresses))
    return edit_vmx(text, changes)


def _adapter_changes(
    entries: dict[str, str], adapters: Iterable[dict[str, Any]], keep_mac_addresses: bool
) -> dict[str, str | None]:
    numbers = sorted({int(match.group(2)) for match in map(_ETHERNET.match, entries) if match})
    macs = {
        number: (entries.get(f"ethernet{number}.address") or entries.get(f"ethernet{number}.generatedaddress") or "").lower()
        for number in numbers
    }
    wanted = [adapter for adapter in adapters if isinstance(adapter, dict)]
    chosen: dict[int, dict[str, Any]] = {}
    unmatched: list[dict[str, Any]] = []
    for adapter in wanted:
        mac = str(adapter.get("mac") or "").lower()
        number = next((item for item in numbers if mac and macs[item] == mac and item not in chosen), None)
        if number is None:
            unmatched.append(adapter)
        else:
            chosen[number] = adapter
    present = [n for n in numbers if entries.get(f"ethernet{n}.present", "").upper() == "TRUE" and n not in chosen]
    chosen.update(zip(present, unmatched))

    changes: dict[str, str | None] = {}
    for number in numbers:
        prefix = f"ethernet{number}"
        adapter = chosen.get(number) or {}
        if adapter.get("network"):
            changes[f"{prefix}.networkName"] = vmx_value(str(adapter["network"]))
        if adapter.get("connected") is False:
            changes[f"{prefix}.startConnected"] = "FALSE"
        changes[f"{prefix}.generatedAddress"] = None
        changes[f"{prefix}.generatedAddressOffset"] = None
        if keep_mac_addresses and macs[number]:
            changes[f"{prefix}.addressType"] = "static"
            changes[f"{prefix}.address"] = macs[number]
            changes[f"{prefix}.checkMACAddress"] = "FALSE"
        else:
            changes[f"{prefix}.addressType"] = "generated"
            changes[f"{prefix}.address"] = None
    return changes
