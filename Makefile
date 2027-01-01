PYTHON ?= python3
CXX ?= g++
PORT ?= 8765
HOST ?= 127.0.0.1
C2C_DB ?= data/c2c/tokenx_c2c.db

PY_INCLUDES := $(shell $(PYTHON) -c "import sysconfig; print('-I' + sysconfig.get_path('include'))")
EXT_SUFFIX := $(shell $(PYTHON) -c "import sysconfig; print(sysconfig.get_config_var('EXT_SUFFIX'))")

CORE_INC := core/include
CORE_EXT := src/tokenx/c2c/_tokenx_c2c_core$(EXT_SUFFIX)
CORE_TEST_BIN := core/build/tokenx_c2c_core_test

CXXFLAGS := -O3 -std=c++20 -Wall -Wextra -Werror -I$(CORE_INC)

.PHONY: help build-c2c-core c2c-demo test-c2c c2c-check clean-c2c sim-demo sim-check backtest-quick backtest backtest-full backtest-dynamic-quick backtest-v04-suite backtest-v041-suite backtest-v042-suite demo-build demo-serve demo-check check-live-pages business-v05 survey-v05 evidence-v05 verify-v05

help:
	@echo "TokenX v0.5.2 (reusing v0.4.2 engine) C2C Quota Market & Research targets:"
	@echo "  make demo-build           Build static site (site/) & offline double-click HTML (offline/) + SVG charts"
	@echo "  make demo-serve           Serve built site locally under /TokenX/ subpath ($(HOST):$(PORT))"
	@echo "  make demo-check           Run pure calculator tests + real headless Chromium E2E (Desktop+Mobile, 6012 pts)"
	@echo "  make check-live-pages     Explicit online check against deployed Pages URL (LIVE_URL=https://...)"
	@echo "  make business-v05         Recompute v0.5 commercial value & fee stress test from verified v0.4.2 suite"
	@echo "  make survey-v05           Validate/aggregate anonymous survey input (SURVEY_INPUT=..., empty-safe)"
	@echo "  make evidence-v05         Run zero-dependency stdlib recomputation on evidence_v05/public/"
	@echo "  make verify-v05           Run independent v0.5 sampler, doc-table reconciliation & negative tamper tests"
	@echo "  make build-c2c-core       Build C++20 CPython extension"
	@echo "  make c2c-demo             Build and start local simulated trading terminal ($(HOST):$(PORT))"
	@echo "  make sim-demo             Start local terminal with preconfigured v0.4.2 simulation & backtest tab"
	@echo "  make test-c2c             Run C++20 core tests and full v0.1..v0.4.2 test suite"
	@echo "  make c2c-check            Run v0.1+v0.2 end-to-end real-HTTP verification on isolated temp SQLite DB"
	@echo "  make sim-check            Run v0.4.2 deterministic cases, isolation, replay, and live HTTP sim verification"
	@echo "  make backtest-quick       Run LEGACY dev-seed (7,11,23) paired backtest across BASE & SELLER_RETURN"
	@echo "  make backtest             Run LEGACY 30-seed (1001..1030) BASE primary test (B2 vs B1)"
	@echo "  make backtest-full        Run LEGACY multi-shock & ablation paired backtest matrix"
	@echo "  make backtest-dynamic-quick Run DYNAMIC 17-arm dev-seed (7,11,23) quick backtest (102 runs)"
	@echo "  make backtest-v04-suite   Run v0.4.0 8-batch (7,464 runs) suite (BT_V04_DIR, BT_V04_ONLY, BT_RESUME=0|1)"
	@echo "  make backtest-v041-suite  Run v0.4.1 A-D 11-batch (16,368 runs) suite (BT_V041_DIR, BT_V041_ONLY, BT_RESUME=0|1)"
	@echo "  make backtest-v042-suite  Run v0.4.2 A-E 12-batch (16,944 runs) suite (BT_V042_DIR, BT_V042_ONLY, BT_RESUME=0|1)"
	@echo "  make clean-c2c            Remove compiled artifacts"

build-c2c-core: $(CORE_EXT)

$(CORE_EXT): core/src/tokenx_c2c_py.cpp $(wildcard core/include/tokenx_c2c/*.hpp)
	@mkdir -p $(dir $@)
	$(CXX) $(CXXFLAGS) -shared -fPIC $(PY_INCLUDES) core/src/tokenx_c2c_py.cpp -o $@
	@echo "Built C++20 CPython extension: $@"

$(CORE_TEST_BIN): core/src/core_test.cpp $(wildcard core/include/tokenx_c2c/*.hpp)
	@mkdir -p $(dir $@)
	$(CXX) $(CXXFLAGS) core/src/core_test.cpp -o $@

c2c-demo: build-c2c-core
	@mkdir -p $(dir $(C2C_DB))
	PYTHONPATH=src $(PYTHON) -m tokenx.c2c --host $(HOST) --port $(PORT) --db $(C2C_DB)

test-c2c: build-c2c-core $(CORE_TEST_BIN)
	@echo "=== Running C++20 Core Tests ==="
	./$(CORE_TEST_BIN)
	@echo "=== Running Python C2C Test Suite ==="
	PYTHONPATH=src $(PYTHON) -m unittest discover -s tests/c2c -p "test_*.py" -v

c2c-check: build-c2c-core
	@echo "=== Running End-to-End Real-HTTP C2C Verification ==="
	PYTHONPATH=src $(PYTHON) scripts/c2c_check.py

SIM_DB ?= data/c2c/tokenx_c2c_sim_demo.db
SIM_RUNS_DIR ?= data/c2c/sim_runs
SIM_BACKTESTS_DIR ?= data/c2c/backtests
SIM_WORKERS ?= 4
BT_PRESET ?= standard
BT_SHOCKS ?= BASE,DEADLINE_RUSH,SELLER_RETURN,HEAVY_USE,SLOW_DELIVERY
BT_SEEDS ?= 1001-1030
BT_QUICK_DIR ?= data/c2c/backtests/quick_latest
BT_PRIMARY_DIR ?= data/c2c/backtests/primary_base_30
BT_FULL_DIR ?= data/c2c/backtests/full_matrix
BT_RESUME ?= 0

# Strictly parse BT_RESUME (0/false/empty -> off; 1/true -> --resume; anything else -> fail)
ifneq ($(strip $(BT_RESUME)),)
  ifeq ($(filter 0 1 false true FALSE TRUE,$(strip $(BT_RESUME))),)
    $(error Invalid BT_RESUME='$(BT_RESUME)': expected 0 or 1)
  endif
endif
BT_RESUME_FLAG := $(if $(filter 1 true TRUE,$(strip $(BT_RESUME))),--resume,)

sim-demo: build-c2c-core
	@mkdir -p $(dir $(SIM_DB)) $(SIM_RUNS_DIR) $(SIM_BACKTESTS_DIR)
	PYTHONPATH=src $(PYTHON) -m tokenx.c2c.sim.cli sim-demo --host $(HOST) --port $(PORT) --db $(SIM_DB) --sim-dir $(SIM_RUNS_DIR) --backtest-dir $(SIM_BACKTESTS_DIR)

sim-check: build-c2c-core
	@echo "=== Running TokenX v0.4.2 Simulation & HTTP Verification ==="
	PYTHONPATH=src $(PYTHON) scripts/sim_check.py

backtest-quick: build-c2c-core
	@echo "=== Running TokenX Quick Paired Backtest (dev seeds 7,11,23) ==="
	PYTHONPATH=src $(PYTHON) -m tokenx.c2c.sim.cli backtest-quick --preset $(BT_PRESET) --workers $(SIM_WORKERS) --out-dir $(BT_QUICK_DIR) $(BT_RESUME_FLAG)

backtest: build-c2c-core
	@echo "=== Running TokenX Primary Paired Backtest (BASE, 30 eval seeds 1001..1030, B2 vs B1) ==="
	PYTHONPATH=src $(PYTHON) -m tokenx.c2c.sim.cli backtest --preset $(BT_PRESET) --workers $(SIM_WORKERS) --out-dir $(BT_PRIMARY_DIR) $(BT_RESUME_FLAG)

backtest-full: build-c2c-core
	@echo "=== Running TokenX Full Paired Backtest Matrix ==="
	PYTHONPATH=src $(PYTHON) -m tokenx.c2c.sim.cli backtest-full --preset $(BT_PRESET) --shocks $(BT_SHOCKS) --seeds $(BT_SEEDS) --workers $(SIM_WORKERS) --out-dir $(BT_FULL_DIR) $(BT_RESUME_FLAG)

BT_V04_DIR ?= data/c2c/backtests/v040_suite
BT_V04_ONLY ?=
BT_V041_DIR ?= data/c2c/backtests/v041_suite
BT_V041_ONLY ?=
BT_V042_DIR ?= data/c2c/backtests/v042_suite
BT_V042_ONLY ?=
BT_DYN_QUICK_DIR ?= data/c2c/backtests/v042_dynamic_quick

backtest-dynamic-quick: build-c2c-core
	@echo "=== Running TokenX v0.4.2 DYNAMIC Quick Backtest (dev seeds 7,11,23, 17 arms = 102 runs) ==="
	PYTHONPATH=src $(PYTHON) -m tokenx.c2c.sim.cli backtest-stage --stage dynamic_quick --preset $(BT_PRESET) --workers $(SIM_WORKERS) --out-dir $(BT_DYN_QUICK_DIR) $(BT_RESUME_FLAG)

backtest-v04-suite: build-c2c-core
	@echo "=== Running TokenX v0.4.0 Compat 8-Batch Suite (7,464 runs) ==="
	PYTHONPATH=src $(PYTHON) -m tokenx.c2c.sim.cli backtest-v04-suite --preset $(BT_PRESET) --workers $(SIM_WORKERS) --out-dir $(BT_V04_DIR) $(if $(filter command line environment override,$(origin BT_V04_ONLY)),--only "$(BT_V04_ONLY)",$(if $(BT_V04_ONLY),--only "$(BT_V04_ONLY)",)) $(BT_RESUME_FLAG)

backtest-v041-suite: build-c2c-core
	@echo "=== Running TokenX v0.4.1 A-D 11-Batch Suite (16,368 runs) ==="
	PYTHONPATH=src $(PYTHON) -m tokenx.c2c.sim.cli backtest-v041-suite --preset $(BT_PRESET) --workers $(SIM_WORKERS) --out-dir $(BT_V041_DIR) $(if $(filter command line environment override,$(origin BT_V041_ONLY)),--only "$(BT_V041_ONLY)",$(if $(BT_V041_ONLY),--only "$(BT_V041_ONLY)",)) $(BT_RESUME_FLAG)

backtest-v042-suite: build-c2c-core
	@echo "=== Running TokenX v0.4.2 A-E 12-Batch Suite (16,944 runs) ==="
	PYTHONPATH=src $(PYTHON) -m tokenx.c2c.sim.cli backtest-v042-suite --preset $(BT_PRESET) --workers $(SIM_WORKERS) --out-dir $(BT_V042_DIR) $(if $(filter command line environment override,$(origin BT_V042_ONLY)),--only "$(BT_V042_ONLY)",$(if $(BT_V042_ONLY),--only "$(BT_V042_ONLY)",)) $(BT_RESUME_FLAG)

V05_SUITE_DIR ?= data/c2c/backtests/v042-20270101T115659Z-p40-suite
V05_PUBLIC_DIR ?= evidence_v05/public
V05_SITE_DIR ?= site
V05_OFFLINE_DIR ?= offline
SURVEY_INPUT ?=
SURVEY_OUT_DIR ?= data/c2c/survey_responses/report_out
DEMO_PORT ?= 8765

business-v05: build-c2c-core
	@echo "=== Running TokenX v0.5 Business Value & Post-hoc Fee Stress Analysis ==="
	PYTHONPATH=src $(PYTHON) scripts/analyze_v05_business.py --suite-root "$(V05_SUITE_DIR)" --out-dir "$(V05_PUBLIC_DIR)"
	PYTHONPATH=src $(PYTHON) scripts/build_v05_demo_data.py --out "$(V05_PUBLIC_DIR)/exchange_grid.json"

demo-build:
	@echo "=== Building TokenX v0.5 Static Site, Offline HTML & SVG Charts ==="
	$(PYTHON) scripts/build_v05_site.py --public-dir "$(V05_PUBLIC_DIR)" --site-dir "$(V05_SITE_DIR)" --offline-dir "$(V05_OFFLINE_DIR)"
	$(PYTHON) scripts/render_v05_charts.py

demo-serve: demo-build
	@echo "=== Serving TokenX v0.5 Static Site at http://$(HOST):$(DEMO_PORT)/TokenX/ ==="
	$(PYTHON) scripts/serve_v05_subpath.py --site-dir "$(V05_SITE_DIR)" --host "$(HOST)" --port "$(DEMO_PORT)"

LIVE_URL ?=

demo-check: demo-build
	@echo "=== Running TokenX v0.5.2 Calculator Unit Tests & Real Headless Chromium E2E ==="
	node tests/c2c/test_v051_calculator.mjs
	node tests/c2c/test_v052_calculator.mjs
	node tests/browser/verify_v05_browser.mjs

check-live-pages:
	@if [ -z "$(LIVE_URL)" ]; then echo "Usage: make check-live-pages LIVE_URL=https://<owner>.github.io/TokenX/" >&2; exit 2; fi
	node tests/browser/check_live_pages.mjs "$(LIVE_URL)"

survey-v05:
	@echo "=== Running TokenX v0.5 Anonymous Demand Survey Pipeline ==="
	$(PYTHON) scripts/analyze_v05_survey.py $(if $(strip $(SURVEY_INPUT)),--input "$(SURVEY_INPUT)",) --out-dir "$(SURVEY_OUT_DIR)"

evidence-v05:
	@echo "=== Running Zero-Dependency Public Evidence Recomputation ==="
	PYTHONPATH="" $(PYTHON) "$(V05_PUBLIC_DIR)/recompute_v05_public.py"

verify-v05: build-c2c-core
	@echo "=== Running TokenX v0.5 Independent Verifier & Tamper Suite ==="
	PYTHONPATH=src $(PYTHON) scripts/verify_v05.py --public-dir "$(V05_PUBLIC_DIR)" --site-dir "$(V05_SITE_DIR)" --offline-dir "$(V05_OFFLINE_DIR)" --readme README.md

clean-c2c:
	rm -rf core/build src/tokenx/c2c/_tokenx_c2c_core*.so
