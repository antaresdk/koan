# Vendored-From: https://github.com/Graphify-Labs/graphify
# Commit: d4a5b323ef8501518b82c58a05fe21b35ce24992
# Path: graphify/watch.py#L1888-L1944; graphify/watch.py#L1950-L1964
# SPDX-License-Identifier: Apache-2.0 AND MIT
# Copyright 2026 Safi Shamsi and the Graphify contributors.
# Copyright (c) 2026 Safi Shamsi
# Modified-By-Koan: canonical SHA256 over explicit content/adapter/schema/epoch/clock
# inputs; simple fingerprint manifest; no filesystem scan or pending deletion.
"""Content and pipeline identity, with fail-closed manifest comparison (VB-03)."""

import hashlib
import json
from pathlib import Path
from typing import Mapping


def canonical_json(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False)


def input_fingerprint(*, source_digest: str, adapter_version: str, schema: int,
                      clock_policy: str, ownership_rev: str | int | None = None,
                      identity_rev: str | int | None = None,
                      privacy_epoch: int | None = None, deletion_epoch: int = 0) -> str:
    """Hash all eight versioned inputs; absent revision/epoch values remain null."""
    fields = dict(source_digest=source_digest, adapter_version=adapter_version,
                  schema=schema, ownership_rev=ownership_rev, identity_rev=identity_rev,
                  privacy_epoch=privacy_epoch, deletion_epoch=deletion_epoch,
                  clock_policy=clock_policy)
    return hashlib.sha256(canonical_json(fields).encode("utf-8")).hexdigest()


def _valid_manifest(value: object) -> bool:
    return (isinstance(value, dict) and bool(value)
            and all(isinstance(key, str) and bool(key) and isinstance(digest, str)
                    and len(digest) == 64 and all(char in "0123456789abcdef" for char in digest)
                    for key, digest in value.items()))


def inputs_unchanged(current: Mapping[str, str], manifest_path: str | Path) -> bool:
    """Missing, unreadable or unverifiable rows always force a rebuild.

    The manifest is a JSON object of opaque input IDs to hexadecimal SHA256
    fingerprints. Empty manifests are not evidence that extraction completed.
    Equality checks the full key set so deleted inputs invalidate the cache.
    """
    try:
        previous = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return False
    return _valid_manifest(previous) and _valid_manifest(dict(current)) and dict(current) == previous
