# SPDX-License-Identifier: Apache-2.0
# Copyright © 2026 Norvitex OÜ (AltaStor.com)

"""The inventory source "Windows Client / Server": backup agents, the registration tokens they sign up with and the
agent's installer, for the console (/api/v1/agents), and the endpoints the agents themselves call (/agent/v1)."""

from __future__ import annotations

import logging
from typing import Any

import json

from fastapi import APIRouter, Body, Header, Request
from starlette.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, Response
from starlette.background import BackgroundTask
from pydantic import Field

from python.srv.services import agent_trust
from python.srv.services import agents as agent_service
from python.srv.services import tls_certificate_service
from python.srv.services.api_errors import api_error
from python.srv.services.file_backup import orders as file_backup_orders

from ._routing import build_router, register
from .schemas import (
    DocArray,
    DocBool,
    DocInt,
    DocObjectArray,
    DocStr,
    DocStrOrNull,
    RemovedResult,
    _LenientModel,
)

logger = logging.getLogger(__name__)

router = build_router("/agents", tag="agents")
# The agents' own endpoints: no user session, each request carries the agent's ID and key instead.
agent_router = APIRouter(prefix="/agent/v1", tags=["agent"])


class AgentVolumeDTO(_LenientModel):
    mount_point: DocStr = None
    label: DocStr = None
    file_system: DocStr = None
    size_bytes: DocInt = None
    free_bytes: DocInt = None


class AgentDTO(_LenientModel):
    id: DocStr = None
    type: DocStr = Field(default=None, description="Always windows-agent")
    hostname: DocStr = None
    domain: DocStr = Field(default=None, description="The machine's Active Directory domain, empty for a workgroup")
    os_name: DocStr = None
    os_version: DocStr = None
    os_kind: DocStr = Field(default=None, description="client or server, empty when the agent did not say")
    agent_version: DocStr = None
    address: DocStr = Field(default=None, description="The address the agent last reported in from")
    volumes: list[AgentVolumeDTO] | None = None
    registered_at: DocStr = None
    last_seen_at: DocStrOrNull = None
    status: DocStr = Field(default=None, description="online, or offline after three missed reports")
    follows_certificate: bool | None = Field(
        default=None,
        description="Whether the agent goes on when this server's certificate changes. False for an agent before 1.4.0, "
        "which then has to be installed again",
    )


class AgentList(_LenientModel):
    items: list[AgentDTO]


class CreateRegistrationTokenRequest(_LenientModel):
    valid_days: int | None = Field(
        default=None,
        description=f"How many days the token signs up agents, 1 to {agent_service.TOKEN_DAYS_MAX}; "
        f"{agent_service.TOKEN_DAYS_DEFAULT} when omitted",
    )


class RegistrationTokenDTO(_LenientModel):
    id: DocStr = None
    created_at: DocStr = None
    created_by: DocStrOrNull = None
    expires_at: DocStr = None
    registrations: DocInt = Field(default=None, description="How many machines signed up with the token")


class NewRegistrationTokenDTO(RegistrationTokenDTO):
    token: DocStr = Field(default=None, description="The token itself, returned only once")
    server_url: DocStr = Field(default=None, description="The address the agents reach this server at")
    thumbprint: DocStrOrNull = Field(
        default=None, description="SHA-256 fingerprint of the server's certificate, which the agent pins; null when unreadable"
    )
    install_command: DocStr = Field(default=None, description="The msiexec line that installs and signs up an agent")
    installer_available: bool | None = Field(default=None, description="false when the server has no agent installer to download")


class ConfiguredInstallerRequest(_LenientModel):
    token: DocStr = Field(default=None, description="A registration token from POST /agents/registration-tokens")


class RegistrationTokenList(_LenientModel):
    items: list[RegistrationTokenDTO]


class AgentRegisterRequest(_LenientModel):
    token: DocStr = None
    machine_id: DocStr = Field(default=None, description="The machine's stable ID (the Windows MachineGuid)")
    hostname: DocStr = None
    domain: DocStr = None
    os_name: DocStr = None
    os_version: DocStr = None
    os_kind: DocStr = None
    agent_version: DocStr = None
    volumes: DocObjectArray = None
    server_key: DocStr = Field(
        default=None, description="The key of this server's agent identity that the agent holds, from agent 1.4.0"
    )


class AgentRegisterResult(_LenientModel):
    agent_id: DocStr = None
    agent_key: DocStr = Field(default=None, description="The agent's key, returned only once")
    poll_seconds: DocInt = None
    server_key: DocStr = Field(
        default=None,
        description="The public key (ECDSA P-256, X and Y in hex) this server proves itself with when its certificate "
        "changes, see /agent/v1/server-proof",
    )
    server_urls: DocArray = Field(
        default=None, description="Other addresses of this server, to try when it is not reached at the one in use"
    )


class AgentHeartbeatRequest(_LenientModel):
    agent_id: DocStr = Field(default=None, description="The agent's ID, when not in the X-ABR-Agent-Id header")
    agent_key: DocStr = Field(default=None, description="The agent's key, when not in the Authorization header")
    hostname: DocStr = None
    domain: DocStr = None
    os_name: DocStr = None
    os_version: DocStr = None
    os_kind: DocStr = None
    agent_version: DocStr = None
    volumes: DocObjectArray = None
    server_key: DocStr = Field(
        default=None, description="The key of this server's agent identity that the agent holds, from agent 1.4.0"
    )


class AgentHeartbeatResult(_LenientModel):
    poll_seconds: DocInt = Field(default=None, description="When to report in again, in seconds")
    orders: DocArray = Field(
        default=None,
        description="Orders for the agent: each a file-backup with its id, the paths and excludes, and part_bytes, the "
        "size of the parts to send its archive in; of an incremental or differential job also mode, and base, the size and "
        "SHA-256 of the index of the backup it builds on",
    )
    server_key: DocStr = Field(
        default=None,
        description="The public key (ECDSA P-256, X and Y in hex) this server proves itself with when its certificate "
        "changes, see /agent/v1/server-proof",
    )
    server_urls: DocArray = Field(
        default=None, description="Other addresses of this server, to try when it is not reached at the one in use"
    )


class ServerProofRequest(_LenientModel):
    nonce: DocStr = Field(default=None, description="32 random bytes in hex")


class ServerProof(_LenientModel):
    certificate_sha256: DocStr = Field(default=None, description="The SHA-256 of the certificate this server serves, in hex")
    signature: DocStr = Field(
        default=None, description="ECDSA P-256 over SHA-256, r and s in hex, of the nonce and that certificate's SHA-256"
    )


class AgentOrderFinishRequest(_LenientModel):
    agent_id: DocStr = None
    agent_key: DocStr = None
    status: DocStr = Field(default=None, description="completed, or failed with message")
    message: DocStr = None
    files: DocInt = None
    folders: DocInt = None
    bytes: DocInt = Field(default=None, description="The size of the files backed up")
    skipped_count: DocInt = None
    skipped: DocObjectArray = Field(default=None, description="Files and folders that could not be read: path and message")
    used_base: DocBool = Field(default=None, description="The archive holds only what changed since the order's base")
    unchanged: DocInt = Field(default=None, description="Files left out since they did not change")
    removed: DocInt = Field(default=None, description="Files and folders of the base that are gone")
    archive_bytes: DocInt = Field(default=None, description="The size of the archive sent in parts")
    archive_sha256: DocStr = Field(default=None, description="The SHA-256 of the archive sent in parts, in hex")


class AgentPartResult(_LenientModel):
    received_bytes: DocInt = None
    next_index: DocInt = None


class AgentOrderFinishResult(_LenientModel):
    state: DocStr = None
    message: DocStrOrNull = None


def _client_address(request: Request) -> str:
    return request.client.host if request.client else ""


def _server_url(request: Request) -> str:
    return str(request.base_url).rstrip("/")


def _reached_at(request: Request) -> dict[str, Any]:
    """How the agent reached this server: whether over HTTPS, and at which port."""
    try:
        return {"secure": request.url.scheme == "https", "port": request.url.port}
    except ValueError:
        return {"secure": False, "port": None}


def _thumbprint() -> str | None:
    try:
        return tls_certificate_service.get_certificate().get("fingerprint_sha256")
    except Exception as exc:
        logger.warning("Could not read the server certificate's fingerprint for the agent install command: %s", exc)
        return None


# ------------------------------------------------------------------ console --


def list_agents() -> AgentList:
    """The machines whose agents signed up, with what they last reported."""
    return {"items": agent_service.list_agents()}


def get_agent(agent_id: str) -> AgentDTO:
    return agent_service.get_agent(agent_id)


class AgentBackupDTO(_LenientModel):
    id: DocStr = Field(default=None, description="The restore point's ID, files:<repository ID>:<name>: open it with POST /restore/files/sessions")
    name: DocStr = None
    type: DocStr = Field(default=None, description="full, incremental or differential")
    restorable: DocBool = Field(default=None, description="false when a backup that this one builds on is no longer in the repository")
    created_at: DocStrOrNull = None
    size_bytes: DocInt = None
    agent_id: DocStr = None
    agent_name: DocStr = None
    job_id: DocStr = None
    job_name: DocStrOrNull = None
    repository_id: DocStr = None
    repository_name: DocStrOrNull = None
    paths: DocArray = Field(default=None, description="The folders the job backs up")


class AgentBackupList(_LenientModel):
    items: list[AgentBackupDTO]
    problems: DocArray = Field(default=None, description="Repositories whose backups could not be listed, and why")


def list_agent_backups(agent_id: str) -> AgentBackupList:
    """The machine's stored file backups, newest first: the restore points of its files."""
    from python.srv.services.file_backup import points as file_points

    agent_service.get_agent(agent_id)
    found, problems = file_points.points_of_agent(agent_id)
    return {"items": [point.view() for point in found], "problems": problems}


def delete_agent(agent_id: str) -> RemovedResult:
    """Forgets an agent. Its key stops working; the program stays installed on the machine until it is uninstalled."""
    return agent_service.remove_agent(agent_id)


def create_registration_token(
    request: Request,
    payload: CreateRegistrationTokenRequest = Body(default_factory=CreateRegistrationTokenRequest),
) -> NewRegistrationTokenDTO:
    """A token that signs up agents until it expires, with the install command that uses it."""
    created = agent_service.create_registration_token(
        days=payload.valid_days, created_by=getattr(request.state, "user_name", None)
    )
    server_url = _server_url(request)
    thumbprint = _thumbprint()
    return {
        **created,
        "server_url": server_url,
        "thumbprint": thumbprint,
        "install_command": agent_service.install_command(server_url, created["token"], thumbprint),
        "installer_available": agent_service.installer_path() is not None,
    }


def list_registration_tokens() -> RegistrationTokenList:
    """The registration tokens that have not expired. Their values are not kept."""
    return {"items": agent_service.list_registration_tokens()}


def revoke_registration_token(token_id: str) -> RemovedResult:
    return agent_service.revoke_registration_token(token_id)


def download_installer() -> FileResponse:
    """The agent's Windows installer, abr-agent.msi."""
    path = agent_service.require_installer()
    return FileResponse(path, media_type="application/x-msi", filename=agent_service.INSTALLER_NAME)


def download_configured_installer(
    request: Request, payload: ConfiguredInstallerRequest = Body(default_factory=ConfiguredInstallerRequest)
) -> FileResponse:
    """The agent's installer with this server, its certificate's fingerprint and the token written in: a double click
    installs the agent and signs it up, until the token expires."""
    path = agent_service.configured_installer(str(payload.token or ""), _server_url(request), _thumbprint())
    return FileResponse(
        path,
        media_type="application/x-msi",
        filename=agent_service.INSTALLER_NAME,
        background=BackgroundTask(path.unlink, missing_ok=True),
    )


register(router, [
    ("", list_agents, ["GET"], "inventory.view"),
    ("/installer", download_installer, ["GET"], "inventory.view", {200: {"content": {"application/x-msi": {}}}}),
    (
        "/installer",
        download_configured_installer,
        ["POST"],
        "inventory.create",
        {200: {"content": {"application/x-msi": {}}}},
    ),
    ("/registration-tokens", list_registration_tokens, ["GET"], "inventory.view"),
    ("/registration-tokens", create_registration_token, ["POST"], "inventory.create"),
    ("/registration-tokens/{token_id}", revoke_registration_token, ["DELETE"], "inventory.delete"),
    ("/{agent_id}/backups", list_agent_backups, ["GET"], "restore.view"),
    ("/{agent_id}", get_agent, ["GET"], "inventory.view"),
    ("/{agent_id}", delete_agent, ["DELETE"], "inventory.delete"),
])


# ------------------------------------------------------------------- agents --


@agent_router.post("/register", response_model=AgentRegisterResult, response_model_exclude_unset=True)
def agent_register(request: Request, payload: AgentRegisterRequest = Body(...)) -> dict[str, Any]:
    """Signs a machine up with a registration token. Needs no session."""
    result = agent_service.register(payload.model_dump(), address=_client_address(request), **_reached_at(request))
    logger.info("Agent %s signed up from %s.", result["agent_id"], _client_address(request))
    return result


@agent_router.post("/heartbeat", response_model=AgentHeartbeatResult, response_model_exclude_unset=True)
def agent_heartbeat(
    request: Request,
    payload: AgentHeartbeatRequest = Body(default_factory=AgentHeartbeatRequest),
    x_abr_agent_id: str | None = Header(default=None),
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    """An agent reports in: its machine and volumes. Authenticated by agent_id and agent_key in the body, which the
    agent sends only once it has checked the server's certificate, or by X-ABR-Agent-Id and Authorization: Bearer
    with the agent key."""
    key = authorization[7:].strip() if authorization and authorization[:7].lower() == "bearer " else None
    record = agent_service.authenticate(x_abr_agent_id or payload.agent_id, key or payload.agent_key)
    return agent_service.heartbeat(
        record, payload.model_dump(), address=_client_address(request), **_reached_at(request)
    )


@agent_router.post("/server-proof", response_model=ServerProof, response_model_exclude_unset=True)
def agent_server_proof(payload: ServerProofRequest = Body(...)) -> dict[str, Any]:
    """This server proves that the certificate it serves is its own, to an agent that knows another one: it signs the
    agent's nonce and the certificate's SHA-256 with the key of its agent identity. Needs no session, and the agent
    sends no secret to get it."""
    return agent_trust.prove(payload.nonce)


# A part's body: one line of JSON with agent_id, agent_key and index, then the part's bytes. The key travels in the
# body, which the agent sends only once it has checked the server's certificate.
MAX_PART_HEADER_BYTES = 4096


def _split_part(body: bytes) -> tuple[dict[str, Any], bytes]:
    end = body.find(b"\n", 0, MAX_PART_HEADER_BYTES)
    try:
        if end < 0:
            raise ValueError("no header line")
        header = json.loads(body[:end].decode("utf-8"))
        if not isinstance(header, dict):
            raise ValueError("header is not an object")
    except (ValueError, UnicodeDecodeError) as exc:
        raise api_error(
            400, "invalid_part", "A part starts with a line of JSON holding agent_id, agent_key and index."
        ) from exc
    return header, body[end + 1 :]


@agent_router.post("/orders/{order_id}/parts", response_model=AgentPartResult, response_model_exclude_unset=True)
async def agent_order_part(order_id: str, request: Request) -> dict[str, Any]:
    """The agent sends the next part of an order's archive."""
    body = await request.body()
    if len(body) > file_backup_orders.MAX_PART_BYTES + MAX_PART_HEADER_BYTES:
        raise api_error(413, "part_too_large", f"A part holds at most {file_backup_orders.MAX_PART_BYTES} bytes.")
    header, data = _split_part(body)
    record = agent_service.authenticate(header.get("agent_id"), header.get("agent_key"))
    try:
        index = int(header.get("index"))
    except (TypeError, ValueError) as exc:
        raise api_error(400, "invalid_part", "index is the number of the part, from 0.") from exc
    answer = await run_in_threadpool(file_backup_orders.receive_part, record["id"], order_id, index, data)
    await run_in_threadpool(agent_service.touch, record)
    return answer


class AgentOrderBaseRequest(_LenientModel):
    agent_id: DocStr = None
    agent_key: DocStr = None
    offset: DocInt = Field(default=None, description="Where in the index to read from, in bytes")


@agent_router.post("/orders/{order_id}/base", response_class=Response,
                   responses={200: {"content": {"application/octet-stream": {}}}})
def agent_order_base(order_id: str, payload: AgentOrderBaseRequest = Body(...)) -> Response:
    """The agent fetches the next part of the index of the backup that an incremental or differential builds on."""
    record = agent_service.authenticate(payload.agent_id, payload.agent_key)
    agent_service.touch(record)
    try:
        offset = int(payload.offset or 0)
    except (TypeError, ValueError) as exc:
        raise api_error(400, "invalid_offset", "offset is a number of bytes, from 0.") from exc
    return Response(file_backup_orders.read_base(record["id"], order_id, offset), media_type="application/octet-stream")


@agent_router.post("/orders/{order_id}/finish", response_model=AgentOrderFinishResult, response_model_exclude_unset=True)
def agent_order_finish(order_id: str, payload: AgentOrderFinishRequest = Body(...)) -> dict[str, Any]:
    """The agent says that it sent the whole archive of an order, or why it could not."""
    record = agent_service.authenticate(payload.agent_id, payload.agent_key)
    agent_service.touch(record)
    return file_backup_orders.finish(record["id"], order_id, payload.model_dump())


class AgentRestoreDataRequest(_LenientModel):
    agent_id: DocStr = None
    agent_key: DocStr = None
    offset: DocInt = Field(default=None, description="Where in the restore's archive to read from, in bytes")


class AgentRestoreFinishRequest(_LenientModel):
    agent_id: DocStr = None
    agent_key: DocStr = None
    status: DocStr = Field(default=None, description="completed, or failed with message")
    message: DocStr = None
    files: DocInt = None
    folders: DocInt = None
    bytes: DocInt = Field(default=None, description="The size of the files written")
    existing_count: DocInt = Field(default=None, description="Files left as they were, since they were there and overwrite was off")
    existing: DocObjectArray = None
    failed_count: DocInt = None
    failed: DocObjectArray = Field(default=None, description="Files and folders that could not be written: path and message")


@agent_router.post("/restores/{restore_id}/data", response_class=Response,
                   responses={200: {"content": {"application/octet-stream": {}}}})
def agent_restore_data(restore_id: str, payload: AgentRestoreDataRequest = Body(...)) -> Response:
    """The agent fetches the next part of a restore's archive, from offset: at most part_bytes of the order."""
    from python.srv.services.file_backup import restores as file_restores

    record = agent_service.authenticate(payload.agent_id, payload.agent_key)
    agent_service.touch(record)
    try:
        offset = int(payload.offset or 0)
    except (TypeError, ValueError) as exc:
        raise api_error(400, "invalid_offset", "offset is a number of bytes, from 0.") from exc
    return Response(file_restores.read_part(record["id"], restore_id, offset), media_type="application/octet-stream")


@agent_router.post("/restores/{restore_id}/finish", response_model=AgentOrderFinishResult,
                   response_model_exclude_unset=True)
def agent_restore_finish(restore_id: str, payload: AgentRestoreFinishRequest = Body(...)) -> dict[str, Any]:
    """The agent says that it wrote a restore's files, or why it could not."""
    from python.srv.services.file_backup import restores as file_restores

    record = agent_service.authenticate(payload.agent_id, payload.agent_key)
    agent_service.touch(record)
    return file_restores.finish(record["id"], restore_id, payload.model_dump())
