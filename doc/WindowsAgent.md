# Windows Client / Server: the backup agent

The inventory source **Windows Client / Server** backs up files of Windows machines through a small agent,
`abr-agent`, that runs on each machine as a Windows service. Agents sign up and show their machines in the inventory,
and file-backup jobs back up folders of a machine into a repository, from which files go back to a machine.

## How an agent signs up

1. In the console, open **Inventory, Windows Client / Server** and choose **Download agent**. The console makes a
   registration token and downloads `abr-agent.msi` with the server's address, its certificate fingerprint and the
   token written into the MSI's Property table. It also shows them, and the install command.
2. Double-click the MSI on the machine: it installs the agent and signs it up, with nothing to type, until the token
   expires. Writing the settings into the MSI needs `msibuild` (package `msitools`) on the server; without it the
   console downloads the plain MSI. For a software deployment (GPO, Intune, a script) use the plain MSI and the
   command the console shows:

   ```
   msiexec /i abr-agent.msi /qn SERVER="https://backup.example" TOKEN="abrt_..." THUMBPRINT="AB:CD:..."
   ```

3. The service starts, signs up with the token and from then on reports in every 30 seconds. The machine appears in
   the inventory with its volumes, online while it reports and offline after three missed reports.

A registration token signs up any number of machines until it expires (7 days unless the console asks for 1 to 30)
and can be revoked earlier. A machine that signs up again, after a reinstall, keeps its place in the inventory and gets
a new key. Removing an agent from the inventory stops its key; the program stays installed until it is uninstalled.

## Security

- The agent opens every connection itself, over HTTPS to the server; the machine needs no inbound port and the
  server holds no Windows credentials.
- The agent pins the server certificate's SHA-256 fingerprint given at installation, and from 1.4.0 follows the server to
  a new one, see [below](#when-the-servers-certificate-or-address-changes).
- The server keeps SHA-256 digests of registration tokens and agent keys, never the values. The token is shown once,
  when it is made.
- Making and revoking tokens and removing agents take the inventory rights (`inventory.create`,
  `inventory.delete`); listing takes `inventory.view`.

## When the server's certificate or address changes

The server renews its self-signed certificate before it expires and when the machine's addresses change, and an
administrator can install another one. The server therefore has an agent identity beside its HTTPS key: an ECDSA P-256
key, made once and kept in the catalog, encrypted with the credential key.

- Every answer to a sign-up and a report carries the public key (`server_key`) and up to eight addresses of the server
  (`server_urls`: the names in its certificate, its host name, its IP addresses). The agent keeps them in `state.json`.
- An agent that meets another certificate than the pinned one sends 32 random bytes to `POST /agent/v1/server-proof`, and
  nothing else. The server signs them together with the SHA-256 of the certificate it serves. The agent accepts and pins
  the new certificate only when the signature is by the key it knows and over the certificate it saw on its own
  connection. Someone in between can relay the request, but the signature is then over the real server's certificate.
- An agent that does not reach the server at the address in use tries the one in the registry (`Server`), the one it
  signed up at and those the server named, checks the server there in the same way, and stays with the one that answers.
  An address the server got after the agent last reported is found only through a name or the registry.
- An agent reports the key it holds. `follows_certificate` of an agent says whether it is this server's key. While an agent
  in the inventory does not have it (every agent before 1.4.0), the server puts off renewing its self-signed certificate,
  at most until 7 days before it expires, and `GET /api/v1/system/tls-certificate` warns with
  `agents_know_only_this_certificate`. Installing the current MSI over such an agent is enough: with the old certificate
  still in place any MSI does, after a change the one with a new token (or the install command).
- A server whose catalog is lost has a new identity and no longer knows its agents: they have to sign up again.

## The installer on the server

The server offers the MSI from `ALTASTOR_AGENT_MSI_PATH`, else from `tools/abr-agent/abr-agent.msi` of the
installation (`/opt/altastor-backup`) or of this checkout. The MSI is built in the `abr-disk-tools` repository
(`agent/`).

## File-backup jobs

A file-backup job names any number of agents, the folders to back up (`C:\Users`, `D:\Data`), exclusions (`*.tmp`,
`C:\Users\*\AppData`), one local, SMB or S3 repository, the backup mode (full by default) and how many backups to
keep (14 by default); it runs daily at 22:00
unless its schedule says otherwise, and with `POST /api/v1/jobs/{id}/start`.

- Each machine of a job has a session of its own in a run, backups of its own in the repository, its own last result and
  its own `keep` backups. The machines share everything else.
- A job may have no machine yet: it is saved, its schedule passes without a run, and starting it answers 409
  `job_without_machines`. Machines are added and taken out with `agent_ids` (`PATCH /api/v1/jobs/{id}`), which replaces
  the list. The backups of a machine taken out stay and can be restored; it goes on with them when it comes back.
- A run opens an order for the agent and waits. The agent gets it with its next report (within 30 seconds), reads the
  folders, and sends them as a tar (pax) archive in parts of 8 MiB. The session shows what has come in.
- The files go through the server, so they reach any repository the server reaches, a local one included; the agent
  needs nothing but its connection to the server.
- The server writes the parts to a temporary file and checks the archive's size and SHA-256 against the agent's
  report. In a local or SMB repository it then stores the archive as a plain tar file, `.abr-files/<set ID>_<UTC
  time>.tar`, which any tar reads and which needs no disk tool (the set ID is the job's ID for the first machine the job
  had, and one made from the job's and the agent's ID for every other); in an S3 repository the disk tool stores it
  (`meta_save`). Then it removes the job's backups beyond its count there.
- Files the agent could not read are warnings of the session, with their reason; the first 200 are named.
- The run fails when the agent does not take the order within 15 minutes (the machine is off or cannot reach the
  server), sends nothing for 10 minutes, or reports a failure. Stopping the session cancels the order, and the agent
  ends at its next part.
- Orders live in the server's memory, as long as their session: a restart of the server ends the run.

### Group backups

A backup job (`POST /api/v1/jobs`) takes Windows machines beside its VMs, in `file_backup`: `agent_ids`, `paths`,
`excludes`, `keep` and `full_every_days`. One plan then backs up both, on the job's schedule, into its repository and in
its backup mode; an active full makes full backups of the files too, a synthetic full is about the VMs alone.

- The VMs of a job come from one inventory. A job may have VMs, machines, both, or neither yet.
- The job's retention counts for its VM backups, `keep` for the files of each machine.
- The files are not encrypted, also in a job that encrypts its VM backups.
- The repository must be a local, SMB or S3 one once the job has a machine.

### Backup modes

`backup_mode` of the job says what a run backs up; it can be changed at any time and counts from the next run.

| Mode | A run backs up | A restore reads |
| --- | --- | --- |
| `full` | every file | that backup |
| `incremental` | what changed since the previous backup | the last full and every incremental up to that backup |
| `differential` | what changed since the last full | the last full and that backup |

- The first run of an incremental or differential job is a full. `full_every_days` makes a new one after so many days;
  0, the default, never does. A run is also a full when the index or a backup of the chain is gone from the
  repository, or when the agent is older than 1.3.0; the session says why.
- `keep` counts backups, and what these build on is kept as well. An incremental job without further fulls therefore
  keeps every backup it ever made, since the newest one needs them all; give such a job a full every few weeks. A
  differential job keeps its full and the newest `keep` differentials.
- Beside each backup of such a job the server keeps an index of the files the machine had (`<name>.index.gz`, in S3
  `<name>.index`): name, size and time. The agent fetches the index of the backup it builds on and leaves out each file
  whose size and time (to 100 ns) are the same. A program that changes a file and sets its old time back, and keeps its
  size, goes unnoticed until the next full, as with other file backups that go by the time.
- An incremental is stored as `<set ID>_<UTC time>_inc_<time of the backup it builds on>.tar`, a differential with
  `_diff_`. It holds the new and changed files, every folder, and as its last entry `.abr-changes`, which lists the
  files and folders that are gone (`R`) and files whose copy is not whole (`I`), which the next run takes again.
- A file that cannot be read in a run, a folder that cannot be opened or a drive that is away stays in the backup as the
  one before holds it, with a warning. A file that was deleted, or that the job no longer backs up, is gone from the
  later backups and stays in the earlier ones.

## Restoring files

Every backup a file-backup job keeps is a restore point of the machine's files, `files:<repository ID>:<name>`;
`GET /api/v1/agents/{id}/backups` lists them, newest first.

- Each says its `type`, and `restorable` is false when a backup it builds on is no longer in the repository. An
  incremental or differential opens as the machine was at that time: the server lays the backups of its chain over each
  other. A chain in S3 is fetched whole for that.
- `POST /api/v1/restore/files/sessions` with such a point opens it like a VM's restore point, without nbdkit or
  libguestfs: the server reads the archive's members once (from the repository's file, or a copy the disk tool fetches
  from S3) and answers the same calls: the drives as volumes, folder pages, entries, searches, sizes and downloads as
  zip or tar.gz.
- `POST /api/v1/restore/files/sessions/{id}/restores` writes a selection back to a machine with the agent (right
  `restore.files_restore`): to where each file was, or below `target_folder` (`D:\Restore\C\Users\a.txt`), with
  `overwrite` deciding whether files that are there are replaced or left and named. It answers a session of type
  `file-restore`, which Activity follows.
- The server writes the selection as a plain tar and the agent (1.2.0 or later) takes the order with its next report,
  fetches the archive in parts of 8 MiB, checks its SHA-256 and writes each file under a temporary name beside its
  place, moved there once whole, with its time from the backup and the permissions of the folder it lands in. It
  reports the files written, those left as they were and those it could not write (a file in use, for one).
- The restore fails when the agent does not take it within 15 minutes or stops fetching for 10; stopping the session
  cancels it at the agent's next request. Like backups, restores live in the server's memory.

## API

| Call | Right | What |
| --- | --- | --- |
| `GET /api/v1/agents` | `inventory.view` | The agents and their machines |
| `GET /api/v1/agents/{id}` | `inventory.view` | One agent |
| `DELETE /api/v1/agents/{id}` | `inventory.delete` | Forget an agent |
| `GET /api/v1/agents/installer` | `inventory.view` | Download the plain `abr-agent.msi` |
| `POST /api/v1/agents/installer` | `inventory.create` | `{"token": "abrt_..."}`: download `abr-agent.msi` with this server, its fingerprint and the token written in |
| `GET /api/v1/agents/registration-tokens` | `inventory.view` | Tokens that have not expired, without their values |
| `POST /api/v1/agents/registration-tokens` | `inventory.create` | A new token, `{"valid_days": 7}`, with the install command |
| `DELETE /api/v1/agents/registration-tokens/{id}` | `inventory.delete` | Revoke a token |
| `POST /api/v1/jobs/file-backup` | `job.create` | A file-backup job: `name`, `agent_ids` (or one `agent_id`), `paths`, `excludes`, `repo` or `repo_id`, `backup_mode`, `full_every_days`, `keep`, `schedule` |
| `GET /api/v1/agents/{id}/backups` | `restore.view` | The machine's stored backups, the restore points of its files |
| `POST /api/v1/restore/files/sessions/{id}/restores` | `restore.files_restore` | Write `items` of a file-backup session to a machine: `target_folder`, `overwrite`, `agent_id` |

The agent's own calls need no session:

| Call | Authentication | What |
| --- | --- | --- |
| `POST /agent/v1/register` | the registration token in the body | Sign up: machine ID, host name, domain, Windows version, client or server, volumes. Answers the agent ID and key |
| `POST /agent/v1/heartbeat` | `agent_id` and `agent_key` in the body (the agent sends them only after checking the server's certificate), or `X-ABR-Agent-Id` and `Authorization: Bearer <agent key>` | Report in. Answers when to report again and the agent's orders: `{"id", "type": "file-backup", "paths", "excludes", "part_bytes"}`, of an incremental or differential job also `"mode"` and, unless the run is a full, `"base": {"size", "sha256"}` |
| `POST /agent/v1/server-proof` | none | `{"nonce"}`, 32 random bytes in hex. Answers `certificate_sha256` and `signature` (r and s in hex): ECDSA P-256 with SHA-256 over the lines `SYS-PROTECT agent server proof v1`, the nonce and the certificate's SHA-256 in upper-case hex, each ending in a newline |
| `POST /agent/v1/orders/{id}/base` | `agent_id` and `agent_key` in the body, with `offset` | Up to 8 MiB from `offset` of the index of the backup the order builds on: lines `f<tab>size<tab>time<tab>name` and `d<tab><tab><tab>name` |
| `POST /agent/v1/orders/{id}/parts` | a first line of JSON in the body: `agent_id`, `agent_key`, `index` | The next part of the order's archive, after that line. A part sent again is taken once; 409 `order_cancelled` stops the agent |
| `POST /agent/v1/orders/{id}/finish` | `agent_id` and `agent_key` in the body | `status` completed or failed with `message`; `files`, `folders`, `bytes`, `skipped_count`, `skipped`, `archive_bytes`, `archive_sha256`; `used_base`, `unchanged` and `removed` when the archive builds on the order's base |
| `POST /agent/v1/restores/{id}/data` | `agent_id` and `agent_key` in the body, with `offset` | Up to 8 MiB of a restore's archive from `offset`. A restore order in the heartbeat's answer is `{"id", "type": "file-restore", "size", "sha256", "target_folder", "overwrite", "part_bytes"}` |
| `POST /agent/v1/restores/{id}/finish` | `agent_id` and `agent_key` in the body | `status` completed or failed with `message`; `files`, `folders`, `bytes`, `existing_count`, `existing`, `failed_count`, `failed` |
