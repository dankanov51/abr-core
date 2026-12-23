# SPDX-License-Identifier: Apache-2.0
# Copyright © 2026 Norvitex OÜ (AltaStor.com)

"""How the Windows agents keep trusting this server when its certificate or its address changes.

An agent pins the SHA-256 of the server's certificate. The server also has an agent identity: an ECDSA P-256 key of its
own, made once, kept in the catalog beside the agents' records (encrypted with the credential key) and apart from the
HTTPS key. Every answer to a sign-up or a report carries its public half, over the connection the agent has already
checked. An agent that later meets another certificate sends a random nonce to POST /agent/v1/server-proof and accepts
the certificate only when the identity key has signed that nonce together with the certificate it saw on that very
connection. A stranger in between can fetch such a signature from the real server, but only for the real server's
certificate, never for its own.

Agents before 1.4.0 know only the certificate. While the inventory has such agents, a marker beside the certificate
keeps the server from renewing its self-signed one earlier than it must (tls_bootstrap).
"""

from __future__ import annotations

import ipaddress
import logging
import re
import threading
import time
from typing import Any

from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

from python.srv.core import tls_bootstrap
from python.srv.core.credential_encryption import decrypt_secret, encrypt_secret
from python.srv.core.mongo_db_wrapper import AGENTS, catalog_records, load_system_state, persist_system_state
from python.srv.services import tls_certificate_service
from python.srv.services.api_errors import api_error

logger = logging.getLogger(__name__)

STATE_ID = "agent_identity"
# The first agent that knows the identity key.
FOLLOWS_AGENT_VERSION = "1.4.0"
PROOF_CONTEXT = b"SYS-PROTECT agent server proof v1\n"
NONCE = re.compile(r"[0-9a-f]{64}")

MAX_SERVER_URLS = 8
ADDRESSES_CACHE_SECONDS = 300

_LOCK = threading.RLock()
_KEY: ec.EllipticCurvePrivateKey | None = None
_ADDRESSES: tuple[float, list[str]] | None = None


def reset() -> None:
    """Forgets what is cached: for tests, and for a server that starts over a catalog."""
    global _KEY, _ADDRESSES
    with _LOCK:
        _KEY = None
        _ADDRESSES = None


# --------------------------------------------------------------- identity --


def _stored_key() -> ec.EllipticCurvePrivateKey | None:
    record = load_system_state(STATE_ID)
    if not record:
        return None
    pem = decrypt_secret(record.get("private_key"))
    try:
        key = serialization.load_pem_private_key(str(pem).encode("ascii"), password=None)
    except (ValueError, TypeError, UnsupportedAlgorithm):
        key = None
    if isinstance(key, ec.EllipticCurvePrivateKey) and isinstance(key.curve, ec.SECP256R1):
        return key
    logger.error(
        "The key this server proves itself to the Windows agents with cannot be read; a new one is made. Agents learn "
        "it with their next report, unless the server's certificate changes before that."
    )
    return None


def _identity_key() -> ec.EllipticCurvePrivateKey:
    global _KEY
    with _LOCK:
        if _KEY is None:
            key = _stored_key()
            if key is None:
                key = ec.generate_private_key(ec.SECP256R1())
                pem = key.private_bytes(
                    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
                )
                persist_system_state({"id": STATE_ID, "private_key": encrypt_secret(pem.decode("ascii"))})
            _KEY = key
        return _KEY


def public_key() -> str:
    """The identity's public key as the agents keep it: X and Y, 64 bytes in upper-case hex."""
    numbers = _identity_key().public_key().public_numbers()
    return (numbers.x.to_bytes(32, "big") + numbers.y.to_bytes(32, "big")).hex().upper()


def prove(nonce: Any) -> dict[str, str]:
    """Signs an agent's nonce together with the certificate this server serves."""
    text = str(nonce or "").lower()
    if not NONCE.fullmatch(text):
        raise api_error(422, "invalid_nonce", "nonce must be 32 random bytes in hex.", field="nonce")
    fingerprint = tls_certificate_service.served_fingerprint().replace(":", "")
    message = PROOF_CONTEXT + f"{text}\n{fingerprint}\n".encode("ascii")
    r, s = decode_dss_signature(_identity_key().sign(message, ec.ECDSA(hashes.SHA256())))
    return {
        "certificate_sha256": fingerprint,
        "signature": (r.to_bytes(32, "big") + s.to_bytes(32, "big")).hex().upper(),
    }


# -------------------------------------------------------------- addresses --


def _addresses() -> list[str]:
    """This server's names, then its IPv4 and its IPv6 addresses. Kept for a few minutes: looking them up asks DNS."""
    global _ADDRESSES
    with _LOCK:
        if _ADDRESSES is not None and time.monotonic() - _ADDRESSES[0] < ADDRESSES_CACHE_SECONDS:
            return _ADDRESSES[1]
    names: list[str] = []
    v4: list[str] = []
    v6: list[str] = []
    for name in [*tls_certificate_service.served_dns_names(), *tls_certificate_service.appliance_names()]:
        try:
            address = ipaddress.ip_address(name)
        except ValueError:
            lowered = name.lower().rstrip(".")
            if lowered.split(".")[0] != "localhost" and re.fullmatch(r"[a-z0-9]([a-z0-9.-]*[a-z0-9])?", lowered):
                names.append(lowered)
            continue
        if not (address.is_loopback or address.is_link_local):
            (v4 if address.version == 4 else v6).append(str(address) if address.version == 4 else f"[{address}]")
    found = list(dict.fromkeys([*names, *v4, *v6]))
    with _LOCK:
        _ADDRESSES = (time.monotonic(), found)
    return found


def server_urls(port: int | None) -> list[str]:
    """Where else the agents may find this server, for when they no longer reach it at the address they use. An agent
    checks the server there as anywhere."""
    suffix = "" if port in (None, 443) else f":{port}"
    return [f"https://{address}{suffix}" for address in _addresses()[:MAX_SERVER_URLS]]


def introduction(*, secure: bool, port: int | None) -> dict[str, Any]:
    """What the answers to a sign-up and to a report tell the agent about this server."""
    return {"server_key": public_key(), "server_urls": server_urls(port) if secure else []}


# ------------------------------------------- agents that know only the certificate --


def follows(record: dict[str, Any]) -> bool:
    """Whether the agent said that it holds this server's identity key, and so follows a change of the certificate."""
    known = record.get("server_key")
    return bool(known) and known == public_key()


def agents_to_update() -> list[str]:
    """The names of the agents that lose this server when its certificate changes."""
    records = catalog_records(AGENTS)
    return sorted({str(r.get("hostname") or r["id"]) for r in records if not follows(r)}, key=str.lower)


def with_agent_warning(certificate: dict[str, Any]) -> dict[str, Any]:
    """The description of the server's certificate, with a warning that names the agents a change of it would lose."""
    names = agents_to_update()
    if not names:
        return certificate
    warning = {
        "code": "agents_know_only_this_certificate",
        "message": (
            f"{len(names)} Windows agent(s) accept only the certificate they were installed with and lose the "
            f"connection when it changes: {', '.join(names[:10])}{', ...' if len(names) > 10 else ''}. Install "
            f"agent {FOLLOWS_AGENT_VERSION} or later over them before the certificate changes."
        ),
        "agents": names,
    }
    return {**certificate, "warnings": [*certificate["warnings"], warning]}


def sync_renewal_hold() -> None:
    """Notes beside the certificate how many agents know only that certificate, which the renewal goes by, also at the
    next start, before the catalog is open."""
    cert_path = tls_certificate_service.live_certificate_path()
    if cert_path is None:
        return
    waiting = len(agents_to_update())
    try:
        if tls_bootstrap.read_agent_hold(cert_path) != waiting:
            tls_bootstrap.write_agent_hold(cert_path, waiting)
    except OSError as exc:
        logger.warning("Could not note the agents that need the certificate at %s: %s", cert_path, exc)
