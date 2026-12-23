# SPDX-License-Identifier: Apache-2.0
# Copyright © 2026 Norvitex OÜ (AltaStor.com)

"""Reads the default export of an NBD server on a Unix socket, as nbdkit serves a backup chain with nbdkit-abr-plugin."""

from __future__ import annotations

import socket
import struct

NBD_MAGIC = b"NBDMAGIC"
OPTION_MAGIC = b"IHAVEOPT"
FLAG_FIXED_NEWSTYLE = 1
FLAG_NO_ZEROES = 2
OPTION_EXPORT_NAME = 1
REQUEST_MAGIC = 0x25609513
REPLY_MAGIC = 0x67446698
COMMAND_READ = 0
COMMAND_DISCONNECT = 2


class NbdError(OSError):
    pass


class NbdReader:
    def __init__(self, socket_path: str, *, timeout: float = 600.0) -> None:
        self.size = 0
        self._handle = 0
        self._socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._socket.settimeout(timeout)
        try:
            self._socket.connect(socket_path)
            self._handshake()
        except BaseException:
            self._socket.close()
            raise

    def __enter__(self) -> "NbdReader":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def _receive(self, length: int) -> bytearray:
        data = bytearray(length)
        view = memoryview(data)
        received = 0
        while received < length:
            count = self._socket.recv_into(view[received:])
            if not count:
                raise NbdError("the NBD server closed the connection")
            received += count
        return data

    def _handshake(self) -> None:
        greeting = self._receive(18)
        flags = struct.unpack(">H", greeting[16:18])[0]
        if greeting[:8] != NBD_MAGIC or greeting[8:16] != OPTION_MAGIC or not flags & FLAG_FIXED_NEWSTYLE:
            raise NbdError("the server does not speak the newstyle NBD protocol")
        without_zeroes = flags & FLAG_NO_ZEROES
        self._socket.sendall(
            struct.pack(">I", FLAG_FIXED_NEWSTYLE | without_zeroes)
            + OPTION_MAGIC
            + struct.pack(">II", OPTION_EXPORT_NAME, 0)
        )
        self.size = struct.unpack(">Q", self._receive(10)[:8])[0]
        if not without_zeroes:
            self._receive(124)

    def read(self, offset: int, length: int) -> bytearray:
        self._handle += 1
        self._socket.sendall(struct.pack(">IHHQQI", REQUEST_MAGIC, 0, COMMAND_READ, self._handle, offset, length))
        magic, error, handle = struct.unpack(">IIQ", self._receive(16))
        if magic != REPLY_MAGIC or handle != self._handle:
            raise NbdError("the NBD server gave an answer that does not belong to the request")
        if error:
            raise NbdError(error, f"the NBD server could not read {length} bytes at {offset}")
        return self._receive(length)

    def close(self) -> None:
        try:
            self._socket.sendall(struct.pack(">IHHQQI", REQUEST_MAGIC, 0, COMMAND_DISCONNECT, 0, 0, 0))
        except OSError:
            pass
        self._socket.close()
