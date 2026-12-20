# Windows Client / Server: the backup agent

The inventory source **Windows Client / Server** backs up files of Windows machines through a small agent,
`abr-agent`, that runs on each machine as a Windows service. This first stage signs agents up and shows their
machines; file backup and restore follow.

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

The agent's own calls need no session:

| Call | Authentication | What |
| --- | --- | --- |
| `POST /agent/v1/register` | the registration token in the body | Sign up: machine ID, host name, domain, Windows version, client or server, volumes. Answers the agent ID and key |
| `POST /agent/v1/heartbeat` | `agent_id` and `agent_key` in the body (the agent sends them only after checking the server's certificate), or `X-ABR-Agent-Id` and `Authorization: Bearer <agent key>` | Report in. Answers when to report again and the agent's orders (none yet) |
