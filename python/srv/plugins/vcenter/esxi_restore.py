# SPDX-License-Identifier: Apache-2.0
# Copyright © 2026 Norvitex OÜ (AltaStor.com)

"""Restores a VM to an ESXi host without a licence, over SSH.

The API of such a host makes no VM and the VDDK writes no disk there. So vmkfstools makes the empty disks, this server
reads each disk's backup chain through nbdkit-abr-plugin, as file-level restore does, and writes the data into the
disks' -flat.vmdk files over SFTP, and vim-cmd registers the VM from the .vmx file its backup kept. Blocks of zeros are
not written, so a thin disk stays thin.
"""

from __future__ import annotations

import logging
import shutil
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator

import paramiko

from ...core.nbd_client import NbdError, NbdReader
from ...core.task_executor import TaskStopRequested, cancel_requested
from ...core.utils import utc_now
from ...flr.worker import WorkerError, start_disk
from ...services import restore_chains
from ...services.flr_worker import WorkerSettings
from ..pve.ssh import SshError
from . import esxi_ssh
from .esxi_ssh import EsxiShell
from .vcenter import disk_task_seconds
from .vcenter_backup import VCenterBackupError, _emit_progress, _sanitize_name

logger = logging.getLogger(__name__)

WORKER_MODE = "esxi-ssh"
READ_BYTES = 4 << 20
# The most one SFTP write carries, and the unit in which zeros are left out: 1 MiB is a block of VMFS.
BLOCK_BYTES = 1 << 20
PROGRESS_SECONDS = 1.0
POWER_ON_SECONDS = 120.0


class EsxiSshRestoreError(VCenterBackupError):
    pass


@contextmanager
def served_chain(index: int, chain: restore_chains.DiskChain, arguments: restore_chains.PluginArguments) -> Iterator[NbdReader]:
    """The disk a chain of backups makes up, served by nbdkit on this server for as long as the block runs."""
    settings = WorkerSettings.from_environment()
    if not Path(settings.plugin).exists():
        raise EsxiSshRestoreError(
            f"A restore over SSH reads the backup through nbdkit-abr-plugin, which is not at {settings.plugin}. It comes "
            "with the package altastor-backup-server"
        )
    work = tempfile.mkdtemp(prefix="abr-ssh-restore-")
    server = None
    try:
        try:
            server = start_disk(
                index,
                {"name": chain.name, "parameters": list(arguments.parameters), "secrets": dict(arguments.secrets)},
                {
                    "nbdkit": settings.nbdkit,
                    "plugin": settings.plugin,
                    "cache_size": settings.cache_size,
                    "cache_chunks": settings.cache_chunks,
                },
                work,
            )
            reader = NbdReader(server.socket)
        except (WorkerError, OSError) as exc:
            raise EsxiSshRestoreError(f"The backup of disk {chain.name} cannot be opened: {exc}") from exc
        with reader:
            yield reader
    finally:
        if server is not None:
            server.process.terminate()
            try:
                server.process.wait(timeout=20)
            except Exception:
                server.process.kill()
                server.process.wait()
        shutil.rmtree(work, ignore_errors=True)


def copy_disk(reader: NbdReader, target: paramiko.SFTPFile, *, on_progress: Callable[[int, int], None]) -> int:
    """Writes the disk's data into an empty disk of the same size and returns the bytes written.

    on_progress gets the bytes read and written so far, after each part, and may raise to end the copy.
    """
    zeros = bytes(BLOCK_BYTES)
    written = 0
    last: tuple[int, bytes] | None = None
    for offset in range(0, reader.size, READ_BYTES):
        length = min(READ_BYTES, reader.size - offset)
        view = memoryview(reader.read(offset, length))
        for start in range(0, length, BLOCK_BYTES):
            block = bytes(view[start : start + BLOCK_BYTES])
            if block == zeros[: len(block)]:
                continue
            target.seek(offset + start)
            target.write(block)
            written += len(block)
            last = (offset + start, block[: paramiko.SFTPFile.MAX_REQUEST_SIZE])
        on_progress(offset + length, written)
    if last is not None:
        # Waits for the answers to every write still on its way and raises the first error among them.
        target.set_pipelined(False)
        target.seek(last[0])
        target.write(last[1])
    return written


def _create_disk(shell: EsxiShell, path: str, size: int, provisioning: dict[str, Any], *, ide: bool) -> str:
    """Makes an empty virtual disk and returns the path of the file that holds its data."""
    kind = "thin" if provisioning["thin_provisioned"] else "eagerzeroedthick" if provisioning["eager_zeroed"] else "zeroedthick"
    shell.run(
        ["vmkfstools", "-c", str(size), "-d", kind, *(["-a", "ide"] if ide else []), path], timeout=disk_task_seconds()
    )
    flat = f"{path[: -len('.vmdk')]}-flat.vmdk"
    found = shell.node.file_size(flat)
    if found is None:
        raise EsxiSshRestoreError(
            f"ESXi made {path} without a -flat.vmdk file, as on vSAN and vVols, so its data cannot be written over SSH. "
            "Choose a VMFS or NFS datastore"
        )
    if found != size:
        raise EsxiSshRestoreError(f"ESXi made {flat} with {found} bytes instead of the {size} bytes of the backup")
    return flat


def _remove_leftovers(shell: EsxiShell, vm_id: str, folders: list[str]) -> list[str]:
    """Takes back what a failed restore made; returns what is left. The folders are ones this restore created."""
    if vm_id:
        try:
            shell.unregister(vm_id)
        except Exception:
            logger.exception("The VM %s of a failed restore could not be unregistered", vm_id)
            return folders
    left = []
    for folder in folders:
        try:
            shell.run(["rm", "-rf", folder], timeout=disk_task_seconds())
        except Exception:
            logger.exception("The folder %s of a failed restore could not be removed", folder)
            left.append(folder)
    return left


def run_restore(
    task: dict[str, Any],
    *,
    ssh: esxi_ssh.EsxiSsh,
    manifest: dict[str, Any],
    point: dict[str, Any],
    repository: dict[str, Any],
    manifest_path: str,
    encryption_key: str,
    target_vm_name: str,
    target_host_name: str,
    datastores: list[str],
    home_datastore: str,
    provisioning: list[dict[str, Any]],
    adapters: list[dict[str, Any]],
    progress_callback: Any = None,
) -> dict[str, Any]:
    """Makes a new VM from a restore point. datastores and provisioning are those of each disk, in the manifest's order."""
    parameters = task.get("parameters") if isinstance(task.get("parameters"), dict) else {}
    task_id = str(task.get("id") or "")
    files = esxi_ssh.load_vm_files(manifest.get("esxi_vm_files"))
    if files is None:
        raise EsxiSshRestoreError("The restore point holds no ESXi configuration file to make the VM from")
    vmx, nvram = files
    disks = [disk for disk in manifest.get("disks") or [] if isinstance(disk, dict)]
    slots = [esxi_ssh.disk_slot(disk) for disk in disks]
    if None in slots or len(set(slots)) != len(slots):
        raise EsxiSshRestoreError("The restore point does not record the controller and unit of every disk")

    def emit(stage: str, progress: int, message: str, **extra: Any) -> None:
        _emit_progress(progress_callback, stage, progress, message, worker_mode=WORKER_MODE, **extra)

    def emit_unstoppable(stage: str, progress: int, message: str, **extra: Any) -> None:
        try:
            emit(stage, progress, message, **extra)
        except TaskStopRequested:
            pass

    try:
        chains = restore_chains.disk_chains(point, repository, manifest_path=manifest_path)
        arguments = restore_chains.plugin_arguments(repository, chains, key=encryption_key or None)
    except restore_chains.RestoreChainError as exc:
        raise EsxiSshRestoreError(str(exc)) from exc
    if len(chains) != len(disks):
        raise EsxiSshRestoreError("The restore point's disks and their backup chains do not match")

    base = _sanitize_name(target_vm_name)
    home = f"{esxi_ssh.VOLUMES}/{home_datastore}/{base}"
    created_folders: list[str] = []
    vm_id = ""
    restored: list[dict[str, Any]] = []
    disk_files: dict[str, str] = {}
    read_total = written_total = 0

    with EsxiShell(ssh) as shell:
        try:
            for datastore in dict.fromkeys([home_datastore, *datastores]):
                folder = f"{esxi_ssh.VOLUMES}/{datastore}/{base}"
                answer = shell.run(["mkdir", folder], check=False)
                if answer.status != 0:
                    raise EsxiSshRestoreError(
                        f"The folder {base} cannot be made on datastore {datastore}: {esxi_ssh.output_of(answer)}. If it "
                        "exists, restore under another name"
                    )
                created_folders.append(folder)
            for position, (disk, chain, argument) in enumerate(zip(disks, chains, arguments)):
                number = position + 1
                datastore = datastores[position]
                file_name = f"{base}.vmdk" if position == 0 else f"{base}_{position}.vmdk"
                path = f"{esxi_ssh.VOLUMES}/{datastore}/{base}/{file_name}"
                low, high = 10 + position * 70 // len(disks), 10 + number * 70 // len(disks)
                emit("transfer", low, f"Restoring disk {number}/{len(disks)} to [{datastore}] {base}/{file_name}")
                with served_chain(number, chain, argument) as reader:
                    flat = _create_disk(shell, path, reader.size, provisioning[position], ide=slots[position].startswith("ide"))
                    reported = [time.monotonic()]

                    def report(read: int, written: int) -> None:
                        if cancel_requested(task_id):
                            raise TaskStopRequested("Session stop requested")
                        now = time.monotonic()
                        if now - reported[0] < PROGRESS_SECONDS and read < reader.size:
                            return
                        reported[0] = now
                        share = read / reader.size if reader.size else 1
                        emit(
                            "transfer",
                            low + int((high - low) * share),
                            f"Restoring disk {number}/{len(disks)}: {int(share * 100)}%",
                            processed_bytes=read_total + read,
                            transferred_bytes=written_total + written,
                        )

                    try:
                        with shell.node.open_for_update(flat) as target:
                            written = copy_disk(reader, target, on_progress=report)
                    except NbdError as exc:
                        raise EsxiSshRestoreError(f"The backup of disk {chain.name} could not be read: {exc}") from exc
                    except (OSError, EOFError, paramiko.SSHException) as exc:
                        raise EsxiSshRestoreError(
                            f"Disk {number} could not be written to [{datastore}] over SSH: {exc or 'the connection ended'}"
                        ) from exc
                    read_total += reader.size
                    written_total += written
                    capacity = reader.size
                disk_files[str(slots[position])] = file_name if datastore == home_datastore else path
                restored.append(
                    {
                        "index": number,
                        "restored_datastore_path": f"[{datastore}] {base}/{file_name}",
                        "capacity_bytes": capacity,
                        "written_bytes": written,
                        "slot": slots[position],
                        "backup_mode": manifest.get("backup_mode"),
                    }
                )
            emit("finalize", 82, f"Registering VM {target_vm_name} on {target_host_name}")
            nvram_name = f"{base}.nvram" if nvram is not None else None
            if nvram is not None:
                shell.write_file(f"{home}/{nvram_name}", nvram)
            text = esxi_ssh.restored_vmx(
                vmx,
                name=target_vm_name,
                disk_files=disk_files,
                adapters=adapters,
                keep_mac_addresses=bool(parameters.get("preserve_mac_addresses")),
                nvram=nvram_name,
            )
            shell.write_file(f"{home}/{base}.vmx", esxi_ssh.encode_vmx(text))
            vm_id = shell.register(f"{home}/{base}.vmx")
        except BaseException as exc:
            left = _remove_leftovers(shell, vm_id, created_folders)
            if left:
                emit_unstoppable(
                    "cleanup",
                    96,
                    f"The restore left {', '.join(left)} on the ESXi host; delete it by hand",
                    log_level="warn",
                )
            if isinstance(exc, SshError):
                raise EsxiSshRestoreError(str(exc)) from exc
            raise

        # The VM is complete: what still fails is a warning
        power_state: dict[str, Any] | None = None
        if parameters.get("power_on") and not cancel_requested(task_id):
            emit_unstoppable("finalize", 90, f"Powering on recovered VM {target_vm_name}")
            try:
                answer = shell.vim_cmd("vmsvc/power.on", vm_id, timeout=POWER_ON_SECONDS, check=False)
                problem = esxi_ssh.output_of(answer) or f"exit status {answer.status}" if answer.status != 0 else ""
            except SshError as exc:
                problem = str(exc)
            if problem:
                message = f"{target_vm_name} is restored but did not start: {problem}"
                logger.warning("%s (task %s)", message, task_id)
                emit_unstoppable(
                    "finalize",
                    92,
                    message,
                    warning={"code": "power_on_failed", "message": message, "vm_name": target_vm_name},
                )
            else:
                power_state = {"vm_name": target_vm_name, "vm_moref": vm_id, "power_state": "poweredOn", "changed": True}

    return {
        "vm_id": vm_id,
        "disks": restored,
        "power_state": power_state,
        "processed_bytes": read_total,
        "transferred_bytes": written_total,
        "finished_at": utc_now(),
    }
