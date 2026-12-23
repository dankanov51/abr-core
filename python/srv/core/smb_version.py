# SPDX-License-Identifier: Apache-2.0
# Copyright © 2026 Norvitex OÜ (AltaStor.com)

"""The SMB version of an SMB repository's share.

SMB 3 is the default and always encrypted. SMB 2, for file servers too old for that, has no encryption and is only
used when the repository says so (metadata.smb_version is then "2"); nothing falls back to it."""

from __future__ import annotations

from typing import Any

FIELD = "smb_version"
SMB3 = "3"
SMB2 = "2"
SMB_VERSIONS = (SMB3, SMB2)


def smb_version(record: dict[str, Any] | None) -> str:
    metadata = record.get("metadata") if isinstance(record, dict) else None
    return SMB2 if isinstance(metadata, dict) and str(metadata.get(FIELD) or "") == SMB2 else SMB3


def apply_smb_version(metadata: dict[str, Any], payload: dict[str, Any]) -> bool:
    """Puts a request's smb_version into a repository's metadata; whether one was given. ValueError for another version."""
    if payload.get(FIELD) is None:
        return False
    given = str(payload[FIELD]).strip()
    if given not in SMB_VERSIONS:
        raise ValueError("smb_version must be 3 (the default, encrypted) or 2 (for old file servers, not encrypted)")
    if given == SMB2:
        metadata[FIELD] = SMB2
    else:
        metadata.pop(FIELD, None)
    return True
