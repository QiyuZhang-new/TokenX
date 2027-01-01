#!/usr/bin/env bash
# One-command full reproduction script for TokenX v0.4.2 (16,944 formal runs + 74/128 trajectories + strict verify + evidence zip + clean-unzip self-check).
set -euo pipefail

export PYTHONPATH=src
WORKERS="${SIM_WORKERS:-8}"
ROOT="${BT_V042_DIR:-data/c2c/backtests/v042-$(date -u +%Y%m%dT%H%M%SZ)-$$-suite}"
PROTO="src/tokenx/c2c/sim/configs/experiment_protocol_v042.json"

if [ -e "$ROOT" ]; then
  echo "[ERROR] Target ROOT already exists: $ROOT" >&2
  exit 2
fi

echo "=== [1/7] Build C++20 Core & Run Automated Tests ==="
make -B build-c2c-core
make test-c2c
make c2c-check
make sim-check
for js in web/dist/assets/*.js; do node --check "$js"; done

echo "=== [2/7] Generate Protocol Freeze Snapshot ==="
FREEZE_TMP="${ROOT}-freeze-snapshot.json"
python3 - "$PROTO" "$FREEZE_TMP" <<'PY'
import hashlib, json, platform, sys
from datetime import datetime, timezone
from pathlib import Path
from tokenx.c2c.sim.rng import ENGINE_VERSION, PROGRESS_SCHEMA_VERSION, SUITE_SCHEMA_VERSION, compute_analysis_script_checksums, compute_code_fingerprint, get_git_status_info

proto_p = Path(sys.argv[1])
out_p = Path(sys.argv[2])
proto = json.loads(proto_p.read_text(encoding="utf-8"))
cfg_dir = proto_p.parent
cfg_digs = {
    p.name: hashlib.sha256(p.read_bytes()).hexdigest()
    for p in sorted(cfg_dir.glob("*.json"))
}
snap = {
    "frozen_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    "engine_version": ENGINE_VERSION,
    "protocol_version": proto["protocol_version"],
    "progress_schema_version": PROGRESS_SCHEMA_VERSION,
    "suite_schema_version": SUITE_SCHEMA_VERSION,
    "protocol_sha256": hashlib.sha256(proto_p.read_bytes()).hexdigest(),
    "total_planned_runs": proto["total_planned_runs"],
    "git": get_git_status_info(),
    "code_fingerprint": compute_code_fingerprint(),
    "analysis_script_checksums": compute_analysis_script_checksums(),
    "config_digests": cfg_digs,
    "python_version": platform.python_version(),
    "platform": platform.platform(),
}
out_p.parent.mkdir(parents=True, exist_ok=True)
out_p.write_text(json.dumps(snap, ensure_ascii=False, indent=2), encoding="utf-8")
print(f"[freeze] wrote {out_p} (code_fingerprint={snap['code_fingerprint'][:16]}...)")
PY

echo "=== [3/7] Run Full v0.4.2 5-Group 12-Batch Suite (16,944 runs, workers=$WORKERS) ==="
make backtest-v042-suite BT_V042_DIR="$ROOT" SIM_WORKERS="$WORKERS"
cp "$FREEZE_TMP" "$ROOT/protocol_freeze_snapshot.json"

echo "=== [4/7] Run v0.4.2 Research Analysis & 74+128 Trajectories ==="
REF_ARGS=()
if [ -f "TokenX-v0.4.2-Reference-576.csv" ]; then
  REF_ARGS=(--ref-576 "TokenX-v0.4.2-Reference-576.csv")
fi
python3 scripts/analyze_v042_research.py --suite-root "$ROOT" --out-dir "$ROOT/analysis" "${REF_ARGS[@]}"

echo "=== [5/7] Run Independent Strict Verification ==="
HIST_ARGS=()
[ -d "data/c2c/backtests/v041-20270101T0820Z-suite" ] && HIST_ARGS+=(--v041-suite "data/c2c/backtests/v041-20270101T0820Z-suite")
[ -d "data/c2c/backtests/v040-20261231T1532Z-suite" ] && HIST_ARGS+=(--v040-suite "data/c2c/backtests/v040-20261231T1532Z-suite")
[ -d "data/c2c/backtests/v031-20261231T114223Z-40-full" ] && HIST_ARGS+=(--v031-full "data/c2c/backtests/v031-20261231T114223Z-40-full")
[ -d "data/c2c/backtests/v032-20261231T130607Z-40-full" ] && HIST_ARGS+=(--v032-full "data/c2c/backtests/v032-20261231T130607Z-40-full")

python3 scripts/verify_backtests.py \
  --v042-suite-root "$ROOT" \
  --strict-protocol "$PROTO" \
  --check-appendix-digests \
  --check-doc docs/V0.4.2_RESULTS_ZH.md \
  --strict-doc \
  --out "$ROOT/verify_v042_suite.json" \
  "${REF_ARGS[@]}" \
  "${HIST_ARGS[@]}"

echo "=== [6/7] Build Evidence ZIP ==="
ZIP_OUT="${ROOT%-suite}-evidence.zip"
python3 scripts/build_v042_evidence_zip.py --suite-root "$ROOT" --out-zip "$ZIP_OUT"

echo "=== [7/7] Clean-Unzip Offline Self-Audit (PYTHONPATH cleared) ==="
TMP_AUDIT="$(mktemp -d /tmp/tokenx_v042_repro_XXXXXX)"
trap 'rm -rf "$TMP_AUDIT"' EXIT
unzip -q "$ZIP_OUT" -d "$TMP_AUDIT"
(cd "$TMP_AUDIT" && PYTHONPATH="" python3 recompute_core_tables.py)
echo "=== DONE: $ROOT | $ZIP_OUT ==="
