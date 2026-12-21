# Windows Client / Server: the backup agent

The inventory source **Windows Client / Server** backs up files of Windows machines through a small agent,
`abr-agent`, that runs on each machine as a Windows service. Agents sign up and show their machines in the inventory,
and file-backup jobs back up folders of a machine into a repository. Restore follows.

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
- The agent pins the server certificate's SHA-256 fingerprint given at installation.
- The server keeps SHA-256 digests of registration tokens and agent keys, never the values. The token is shown once,
  when it is made.
- Making and revoking tokens and removing agents take the inventory rights (`inventory.create`,
  `inventory.delete`); listing takes `inventory.view`.

## The installer on the server

The server offers the MSI from `ALTASTOR_AGENT_MSI_PATH`, else from `tools/abr-agent/abr-agent.msi` of the
installation (`/opt/altastor-backup`) or of this checkout. The MSI is built in the `abr-disk-tools` repository
(`agent/`).

## File-backup jobs

A file-backup job names one agent, the folders to back up (`C:\Users`, `D:\Data`), exclusions (`*.tmp`,
`C:\Users\*\AppData`), one local, SMB or S3 repository and how many backups to keep (14 by default); it runs daily
at 22:00 unless its schedule says otherwise, and with `POST /api/v1/jobs/{id}/start`.

- A run opens an order for the agent and waits. The agent gets it with its next report (within 30 seconds), reads the
  folders, and sends them as a tar (pax) archive in parts of 8 MiB. The session shows what has come in.
- The files go through the server, so they reach any repository the server reaches, a local one included; the agent
  needs nothing but its connection to the server.
- The server writes the parts to a temporary file and checks the archive's size and SHA-256 against the agent's
  report. In a local or SMB repository it then stores the archive as a plain tar file, `.abr-files/<job ID>_<UTC
  time>.tar`, which any tar reads and which needs no disk tool; in an S3 repository the disk tool stores it
  (`meta_save`). Then it removes the job's backups beyond its count there.
- Files the agent could not read are warnings of the session, with their reason; the first 200 are named.
- The run fails when the agent does not take the order within 15 minutes (the machine is off or cannot reach the
  server), sends nothing for 10 minutes, or reports a failure. Stopping the session cancels the order, and the agent
  ends at its next part.
- Orders live in the server's memory, as long as their session: a restart of the server ends the run.
- Each run is a full backup; incremental runs follow.

## Restoring files

Every backup a file-backup job keeps is a restore point of the machine's files, `files:<repository ID>:<name>`;
`GET /api/v1/agents/{id}/backups` lists them, newest first.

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
| `POST /api/v1/jobs/file-backup` | `job.create` | A file-backup job: `name`, `agent_id`, `paths`, `excludes`, `repo` or `repo_id`, `keep`, `schedule` |
| `GET /api/v1/agents/{id}/backups` | `restore.view` | The machine's stored backups, the restore points of its files |
| `POST /api/v1/restore/files/sessions/{id}/restores` | `restore.files_restore` | Write `items` of a file-backup session to a machine: `target_folder`, `overwrite`, `agent_id` |

The agent's own calls need no session:

| Call | Authentication | What |
| --- | --- | --- |
| `POST /agent/v1/register` | the registration token in the body | Sign up: machine ID, host name, domain, Windows version, client or server, volumes. Answers the agent ID and key |
| `POST /agent/v1/heartbeat` | `agent_id` and `agent_key` in the body (the agent sends them only after checking the server's certificate), or `X-ABR-Agent-Id` and `Authorization: Bearer <agent key>` | Report in. Answers when to report again and the agent's orders: `{"id", "type": "file-backup", "paths", "excludes", "part_bytes"}` |
| `POST /agent/v1/orders/{id}/parts` | a first line of JSON in the body: `agent_id`, `agent_key`, `index` | The next part of the order's archive, after that line. A part sent again is taken once; 409 `order_cancelled` stops the agent |
| `POST /agent/v1/orders/{id}/finish` | `agent_id` and `agent_key` in the body | `status` completed or failed with `message`; `files`, `folders`, `bytes`, `skipped_count`, `skipped`, `archive_bytes`, `archive_sha256` |
| `POST /agent/v1/restores/{id}/data` | `agent_id` and `agent_key` in the body, with `offset` | Up to 8 MiB of a restore's archive from `offset`. A restore order in the heartbeat's answer is `{"id", "type": "file-restore", "size", "sha256", "target_folder", "overwrite", "part_bytes"}` |
| `POST /agent/v1/restores/{id}/finish` | `agent_id` and `agent_key` in the body | `status` completed or failed with `message`; `files`, `folders`, `bytes`, `existing_count`, `existing`, `failed_count`, `failed` |
