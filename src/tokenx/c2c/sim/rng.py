"""Cryptographic deterministic RNG substreams invariant to PYTHONHASHSEED and strategy order."""

from __future__ import annotations

import hashlib
import json
import random
from typing import Any


def derive_seed(master_seed: int, *parts: Any) -> int:
    """Derive a stable 64-bit integer seed from master_seed and canonical key components."""
    payload = "|".join(str(p) for p in (int(master_seed), *parts)).encode("utf-8")
    digest = hashlib.sha256(payload).digest()
    return int.from_bytes(digest[:8], byteorder="big", signed=False)


def substream(master_seed: int, *parts: Any) -> random.Random:
    """Return an isolated random.Random instance seeded deterministically from key components."""
    return random.Random(derive_seed(master_seed, *parts))


def canonical_sha256(obj: Any) -> str:
    """Compute a deterministic SHA-256 hex digest of any JSON-serializable object."""
    text = json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
