# Installing the server

One command installs SYS-PROTECT on a fresh Debian 13, as root:

```bash
wget -qO- https://github.com/syslink-it-systems/abr-core/releases/latest/download/install.sh | bash
```

It takes a few minutes and ends with the address of the web console, the user and a password made for this
installation. The same command, run again, updates the server to the newest release; its settings, catalog and backups
stay. An update stops the server, and with it the backups that run, so start it while none does.

## The machine

- Debian 13 (amd64) with systemd, on a machine of its own: a VM or a small server. 4 GiB of memory and 2 processors
  are enough to start with.
- 5 GB free on `/var`, and room for the backups. The Initial Repo is `/var/lib/altastor-backup/repository`; mount a
  disk of its own there before the installation, or add a repository on another disk, a NAS or S3 afterwards.
- A processor that shows AVX, which MongoDB needs. A Hyper-V VM in processor compatibility mode does not:
  `Set-VMProcessor <VM> -CompatibilityForMigrationEnabled $false` while it is off.
- Ports 443 and 80 free. The installation reaches `github.com`, `deb.debian.org`, `repo.mongodb.org` and
  `pgp.mongodb.com` over HTTPS.

A Debian installed from a DVD works too. The installer switches the disc off in apt's sources, which otherwise ask for
it, and when no network mirror was chosen it adds Debian's own servers in
`/etc/apt/sources.list.d/sys-protect-debian.sources`.

Keep the backups off the machines they protect. When the server is a VM on the Hyper-V host it backs up, its
repository belongs on other hardware, such as a NAS; otherwise a broken host takes the backups with it.

## What is installed

| | |
| --- | --- |
| `altastor-backup-server` | The package, from the release: server, web console, `abr` command line, the disk tools for Hyper-V, VMware and S3, and the Windows agent, in `/opt/altastor-backup` |
| `mongodb-org-server` 8.0 | The catalog database, from MongoDB's own package repository, on 127.0.0.1 only |
| Samba, nbdkit, libguestfs and others | From Debian |

`apt upgrade` keeps MongoDB and the Debian packages up to date. The server itself is updated by the command above.

| | |
| --- | --- |
| Settings | `/etc/altastor-backup/server.conf`, over the defaults in `/opt/altastor-backup/python/srv/defaults.env` |
| Data | `/var/lib/altastor-backup`, with the key of the stored passwords, `credentials.key` |
| Logs | `/var/log/altastor-backup`, and `journalctl -u altastor-backup-server` |
| Service | `systemctl status altastor-backup-server`; it starts with the machine and runs as the user `altastor-backup` |

The first password stays in `server.conf`, but is used only while the server has no users. Change it after signing in.

`apt remove altastor-backup-server` removes the server and ends its shares; the settings, the data and the backups
stay.

## Hyper-V

Nothing has to be installed on the Hyper-V hosts. The server signs in to them over WinRM and brings its disk tool
along; the hosts write the backups to the repository themselves. On each host, in PowerShell as an administrator:

```powershell
$cert = New-SelfSignedCertificate -DnsName $env:COMPUTERNAME -CertStoreLocation Cert:\LocalMachine\My
New-Item -Path WSMan:\localhost\Listener -Transport HTTPS -Address * -CertificateThumbPrint $cert.Thumbprint -Force
New-NetFirewallRule -DisplayName 'WinRM HTTPS' -Direction Inbound -Protocol TCP -LocalPort 5986 -Action Allow
```

The server reaches the hosts on TCP 5986, and the hosts reach the repository: this server on TCP 445 for a local one, or
the NAS. Then add the host in the web console under Inventory, with an account that is a local administrator there and
"Skip TLS verification" for the certificate above. [HyperVBackup.md](HyperVBackup.md) has the details.

## Installing from another place

`SYSPROTECT_BASE_URL` names a folder on another web server that has `sys-protect-server_amd64.deb` and `SHA256SUMS`, or
one release instead of the newest:

```bash
wget -qO- https://github.com/syslink-it-systems/abr-core/releases/download/v26.12.1/install.sh \
  | SYSPROTECT_BASE_URL=https://github.com/syslink-it-systems/abr-core/releases/download/v26.12.1 bash
```

## Making a release

The workflow `.github/workflows/release.yml` builds the package on Debian 13 from this repository and the `main`
branches of `abr-webui`, `abr-disk-tools` and `librevddk`, and publishes it as a release. On the repository's Actions
page, choose Release, then Run workflow, and enter a version higher than the last one, like `26.12.1`. A pushed tag
`v26.12.1` does the same. Without a version the workflow only builds the package.

The same build on a Debian 13 machine, as root, with the four repositories beside each other and the submodules of
`abr-disk-tools` fetched:

```bash
packaging/build-deps.sh
packaging/build-package.sh       # build/package/release
```
