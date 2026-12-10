# ThermalHub developer tasks. Run `make help`.
PY ?= python3
VENV := .venv
VERSION := $(shell sed -n 's/^version = "\(.*\)"/\1/p' pyproject.toml | head -1)
SHELL_FILES := install.sh uninstall.sh scripts/*.sh packaging/scripts/*.sh packaging/helpers/*.sh \
               packaging/bin/thermalhub packaging/systemd/thermalhub.sleep

.PHONY: help dev check lint format test web demo wheelhouse deb clean

help:  ## Show this help
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-12s %s\n", $$1, $$2}'

dev:  ## Create .venv with the development tools
	$(PY) -m venv $(VENV) && $(VENV)/bin/pip install -q -e '.[dev]'

check: lint web test  ## Everything CI runs except package builds

lint:  ## ruff + shellcheck
	ruff check . && ruff format --check .
	shellcheck -S warning $(SHELL_FILES)

format:  ## Format Python code
	ruff format . && ruff check --fix .

test:  ## Run the test suite
	$(PY) -m pytest

openapi:  ## Rewrite docs/openapi.json after changing docs/api.md or scripts/openapi.py
	$(PY) scripts/openapi.py

web:  ## Syntax-check the dashboard JavaScript
	$(PY) scripts/check-web.py

demo:  ## Serve the dashboard with simulated hardware on :8777
	@echo "http://localhost:8777/?demo"
	cd src/thermalhub/web && $(PY) -m http.server 8777

wheelhouse:  ## Build the offline wheelhouse for every local Python 3.10-3.14
	scripts/build-wheelhouse.sh

deb: wheelhouse  ## Build a local .deb without nfpm
	VERSION=$(VERSION) $(PY) scripts/build-deb-local.py dist

clean:  ## Remove build output and caches
	rm -rf dist wheelhouse .pytest_cache .ruff_cache build *.egg-info src/*.egg-info
	find . -name __pycache__ -prune -exec rm -rf {} +
