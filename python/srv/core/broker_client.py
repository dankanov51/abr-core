# SPDX-License-Identifier: Apache-2.0
# Copyright © 2026 Norvitex OÜ (AltaStor.com)

from __future__ import annotations

import json
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any

MAX_REPLY_BYTES = 64 * 1024
EXIT_SECONDS = 5
SOURCE_ROOT = Path(__file__).resolve().parents[3]


class BrokerUnavailable(Exception):
    pass


class BrokerAbsent(BrokerUnavailable):
    """Nothing listens on the broker's socket."""


class BrokerRefused(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def call(socket_path: str, operation: str, arguments: dict[str, Any], *, timeout: float) -> dict[str, Any]:
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(timeout)
            connection.connect(socket_path)
            line = _exchange(connection, operation, arguments)
    except (FileNotFoundError, ConnectionRefusedError) as exc:
        raise BrokerAbsent(f"nothing listens on {socket_path} ({exc.strerror or exc})") from exc
    except PermissionError as exc:
        raise BrokerUnavailable(f"this server may not connect to {socket_path} ({exc.strerror or exc})") from exc
    except TimeoutError as exc:
        raise BrokerUnavailable(f"{socket_path} did not answer within {timeout:g} s") from exc
    except OSError as exc:
        raise BrokerUnavailable(f"{socket_path} could not be used ({exc.strerror or exc})") from exc
    return _result(line, socket_path)


def run(module: str, operation: str, arguments: dict[str, Any], *, service_user: str, timeout: float) -> dict[str, Any]:
    """Runs a broker for one request as systemd does, with the connection as its stdin, for a server that is root itself."""
    ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    with ours:
        with theirs:
            try:
                process = subprocess.Popen(
                    [sys.executable, "-B", "-m", module, "--service-user", service_user],
                    stdin=theirs,
                    stdout=subprocess.DEVNULL,
                    cwd=SOURCE_ROOT,
                    start_new_session=True,
                )
            except OSError as exc:
                raise BrokerUnavailable(f"{module} could not be started ({exc.strerror or exc})") from exc
        ours.settimeout(timeout)
        try:
            line = _exchange(ours, operation, arguments)
        except TimeoutError as exc:
            raise BrokerUnavailable(f"{module} did not answer within {timeout:g} s") from exc
        except OSError as exc:
            raise BrokerUnavailable(f"{module} could not be used ({exc.strerror or exc})") from exc
    try:
        process.wait(EXIT_SECONDS)
    except subprocess.TimeoutExpired:
        pass
    return _result(line, module)


def _exchange(connection: socket.socket, operation: str, arguments: dict[str, Any]) -> bytes:
    request = json.dumps({"operation": operation, "arguments": arguments}, separators=(",", ":")).encode() + b"\n"
    connection.sendall(request)
    with connection.makefile("rb") as stream:
        return stream.readline(MAX_REPLY_BYTES + 1)


def _result(line: bytes, broker: str) -> dict[str, Any]:
    if len(line) > MAX_REPLY_BYTES or not line.endswith(b"\n"):
        raise BrokerUnavailable(f"{broker} closed the connection without a complete answer")
    try:
        reply = json.loads(line)
    except ValueError as exc:
        raise BrokerUnavailable(f"{broker} answered something other than JSON") from exc

    if isinstance(reply, dict) and reply.get("ok") is True and isinstance(reply.get("result"), dict):
        return reply["result"]
    if isinstance(reply, dict) and reply.get("ok") is False:
        raise BrokerRefused(str(reply.get("code") or "failed"), str(reply.get("message") or "no reason given"))
    raise BrokerUnavailable(f"{broker} answered in a form this server does not know")
