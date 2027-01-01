"""Deterministic SHA-256 keyed PRNG substreams, canonical hashing, atomic writes, and code fingerprinting."""

from __future__ import annotations

import hashlib
import json
import os
import random
import subprocess
import tempfile
from pathlib import Path
from typing import Any

ENGINE_VERSION = "0.4.2"
PROGRESS_SCHEMA_VERSION = "v0.4.2-prog-1"
AUDIT_SCHEMA_VERSION = "v0.4.2-audit-1"
SUITE_SCHEMA_VERSION = "v0.4.2-suite-1"

# Source files that directly determine simulation economics, matching, strategies, accounting, and checkpoint recovery.
# Intentionally excludes docs/, README.md, web/, report.py wording, output paths, and worker counts.
_CODE_FINGERPRINT_RELPATHS: tuple[str, ...] = (
    "core/include/tokenx_c2c/matching_engine.hpp",
    "core/include/tokenx_c2c/order_book.hpp",
    "core/include/tokenx_c2c/settlement_engine.hpp",
    "core/include/tokenx_c2c/types.hpp",
    "core/include/tokenx_c2c/valuation.hpp",
    "core/src/tokenx_c2c_py.cpp",
    "src/tokenx/c2c/clock.py",
    "src/tokenx/c2c/db.py",
    "src/tokenx/c2c/errors.py",
    "src/tokenx/c2c/models.py",
    "src/tokenx/c2c/service.py",
    "src/tokenx/c2c/valuation.py",
    "src/tokenx/c2c/sim/__init__.py",
    "src/tokenx/c2c/sim/accounting.py",
    "src/tokenx/c2c/sim/adapter.py",
    "src/tokenx/c2c/sim/engine.py",
    "src/tokenx/c2c/sim/experiment.py",
    "src/tokenx/c2c/sim/rng.py",
    "src/tokenx/c2c/sim/scenario.py",
    "src/tokenx/c2c/sim/strategies.py",
    "src/tokenx/c2c/sim/web_api.py",
    "src/tokenx/c2c/sim/workload.py",
    "src/tokenx/c2c/sim/configs/scenarios_v1.json",
    "src/tokenx/c2c/sim/configs/scenarios_v2_dynamic.json",
    "src/tokenx/c2c/sim/configs/strategy_params_v1.json",
    "src/tokenx/c2c/sim/configs/strategy_params_v2.json",
    "src/tokenx/c2c/sim/configs/experiment_protocol_v04.json",
    "src/tokenx/c2c/sim/configs/experiment_protocol_v041.json",
    "src/tokenx/c2c/sim/configs/experiment_protocol_v042.json",
)

# Verification, analysis, reporting, and packaging scripts hashed separately from economic code_fingerprint.
_ANALYSIS_SCRIPT_RELPATHS: tuple[str, ...] = (
    "src/tokenx/c2c/sim/report.py",
    "scripts/verify_backtests.py",
    "scripts/analyze_v04_research.py",
    "scripts/analyze_v041_research.py",
    "scripts/build_v041_evidence_zip.py",
    "scripts/analyze_v042_research.py",
    "scripts/build_v042_evidence_zip.py",
)


def derive_seed(*parts: Any) -> int:
    """Derive a stable 64-bit unsigned integer seed from arbitrary primitives via SHA-256."""
    encoded = "|".join(str(p) for p in parts).encode("utf-8")
    digest = hashlib.sha256(encoded).digest()
    return int.from_bytes(digest[:8], "big", signed=False)


def substream(*parts: Any) -> random.Random:
    """Return an isolated deterministic random.Random instance keyed strictly by parts."""
    return random.Random(derive_seed(*parts))


def canonical_sha256(obj: Any) -> str:
    """Compute a deterministic SHA-256 hex digest over JSON-serializable structured data."""
    payload = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def repo_root_path() -> Path:
    return Path(__file__).resolve().parents[4]


def compute_code_fingerprint(root: Path | None = None) -> str:
    """Compute SHA-256 over actual contents of all simulation-affecting C++/Python/config files."""
    base = root or repo_root_path()
    h = hashlib.sha256()
    h.update(f"engine_version={ENGINE_VERSION}\n".encode("utf-8"))
    for rel in sorted(_CODE_FINGERPRINT_RELPATHS):
        p = base / rel
        h.update(f"FILE:{rel}\n".encode("utf-8"))
        if p.exists():
            h.update(p.read_bytes())
        else:
            h.update(b"<MISSING>")
        h.update(b"\n---END---\n")
    return h.hexdigest()


def compute_analysis_script_checksums(root: Path | None = None) -> dict[str, str | None]:
    """Compute individual SHA-256 checksums for verification, analysis, reporting, and packaging scripts."""
    base = root or repo_root_path()
    out: dict[str, str | None] = {}
    for rel in _ANALYSIS_SCRIPT_RELPATHS:
        p = base / rel
        if p.exists():
            out[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
        else:
            out[rel] = None
    return out


def get_git_status_info(root: Path | None = None) -> dict[str, Any]:
    """Return HEAD revision and dirty-tree flag cleanly without failing outside git."""
    cwd = str(root or repo_root_path())
    head = "unknown"
    dirty: bool | None = None
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "--short=12", "HEAD"],
            cwd=cwd,
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
        if out:
            head = out
        st = subprocess.check_output(
            ["git", "status", "--porcelain", "--untracked-files=no"],
            cwd=cwd,
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
        dirty = bool(st)
    except Exception:
        pass
    return {"git_head": head, "git_dirty": dirty}


def atomic_write_text(path: Path, text: str, encoding: str = "utf-8") -> None:
    """Atomically write text to path via same-directory temporary file + os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding=encoding) as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(str(tmp_path), str(path))
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except Exception:
            pass
        raise
