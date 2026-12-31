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

.PHONY: help build-c2c-core c2c-demo test-c2c c2c-check clean-c2c

help:
	@echo "TokenX v0.1 C2C Quota Market targets:"
	@echo "  make build-c2c-core  Build C++20 CPython extension"
	@echo "  make c2c-demo        Build and start local simulated trading terminal ($(HOST):$(PORT))"
	@echo "  make test-c2c        Run C++20 core tests and Python unit/integration test suite"
	@echo "  make c2c-check       Run end-to-end real-HTTP verification on an isolated temp SQLite DB"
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

clean-c2c:
	rm -rf core/build src/tokenx/c2c/_tokenx_c2c_core*.so
