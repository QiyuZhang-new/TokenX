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

.PHONY: help build-c2c-core c2c-demo test-c2c c2c-check clean-c2c sim-demo sim-check backtest-quick backtest backtest-full

help:
	@echo "TokenX v0.3.2 C2C Quota Market & Multi-Agent Simulation targets:"
	@echo "  make build-c2c-core  Build C++20 CPython extension"
	@echo "  make c2c-demo        Build and start local simulated trading terminal ($(HOST):$(PORT))"
	@echo "  make sim-demo        Start local terminal with preconfigured v0.3.2 simulation & backtest tab"
	@echo "  make test-c2c        Run C++20 core tests and full v0.1/v0.2/v0.3/v0.3.1/v0.3.2 test suite"
	@echo "  make c2c-check       Run v0.1+v0.2 end-to-end real-HTTP verification on isolated temp SQLite DB"
	@echo "  make sim-check       Run v0.3.2 deterministic cases, isolation, replay, and live HTTP sim verification"
	@echo "  make backtest-quick  Run fast dev-seed (7,11,23) paired backtest across BASE & SELLER_RETURN"
	@echo "  make backtest        Run prespecified 30-seed (1001..1030) BASE primary test (B2 vs B1)"
	@echo "  make backtest-full   Run full configurable multi-shock & ablation paired backtest matrix"
	@echo "  make clean-c2c       Remove compiled artifacts"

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
BT_RESUME ?=

sim-demo: build-c2c-core
	@mkdir -p $(dir $(SIM_DB)) $(SIM_RUNS_DIR) $(SIM_BACKTESTS_DIR)
	PYTHONPATH=src $(PYTHON) -m tokenx.c2c.sim.cli sim-demo --host $(HOST) --port $(PORT) --db $(SIM_DB) --sim-dir $(SIM_RUNS_DIR) --backtest-dir $(SIM_BACKTESTS_DIR)

sim-check: build-c2c-core
	@echo "=== Running TokenX v0.3.2 Simulation & HTTP Verification ==="
	PYTHONPATH=src $(PYTHON) scripts/sim_check.py

backtest-quick: build-c2c-core
	@echo "=== Running TokenX v0.3.2 Quick Paired Backtest (dev seeds 7,11,23) ==="
	PYTHONPATH=src $(PYTHON) -m tokenx.c2c.sim.cli backtest-quick --preset $(BT_PRESET) --workers $(SIM_WORKERS) --out-dir $(BT_QUICK_DIR) $(if $(BT_RESUME),--resume,)

backtest: build-c2c-core
	@echo "=== Running TokenX v0.3.2 Primary Paired Backtest (BASE, 30 eval seeds 1001..1030, B2 vs B1) ==="
	PYTHONPATH=src $(PYTHON) -m tokenx.c2c.sim.cli backtest --preset $(BT_PRESET) --workers $(SIM_WORKERS) --out-dir $(BT_PRIMARY_DIR) $(if $(BT_RESUME),--resume,)

backtest-full: build-c2c-core
	@echo "=== Running TokenX v0.3.2 Full Paired Backtest Matrix ==="
	PYTHONPATH=src $(PYTHON) -m tokenx.c2c.sim.cli backtest-full --preset $(BT_PRESET) --shocks $(BT_SHOCKS) --seeds $(BT_SEEDS) --workers $(SIM_WORKERS) --out-dir $(BT_FULL_DIR) $(if $(BT_RESUME),--resume,)

clean-c2c:
	rm -rf core/build src/tokenx/c2c/_tokenx_c2c_core*.so
