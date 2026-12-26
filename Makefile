# --- Makefile for aqterm ---
# Usage: make [target]

SHELL := bash
.ONESHELL:
.SHELLFLAGS := -eu -o pipefail -c
.DELETE_ON_ERROR:
MAKEFLAGS += --warn-undefined-variables
MAKEFLAGS += --no-builtin-rules

# --- Project ---
# Uses .venv when it exists. Override with: make PYTHON=/path/to/python [target]
PYTHON  ?= $(if $(wildcard .venv/bin/python),.venv/bin/python,python3)
SRC_DIR := aqterm
# Test processes for each Qt binding. Use 0 to run without them, for example to debug.
JOBS    ?= 4

.DEFAULT_GOAL := help

##@ Development

.PHONY: install
install: ## Install aqterm in editable mode, with developer tools
	$(PYTHON) -m pip install -e ".[pyside,test]" build

.PHONY: demo
demo: ## Run the demo with a local shell
	$(PYTHON) demo.py

##@ Checks

.PHONY: smoke
smoke: ## Check that aqterm imports with PyQt6 and PySide6
	for api in pyqt6 pyside6; do
		QT_API=$$api QT_QPA_PLATFORM=offscreen $(PYTHON) -c \
			"import qtpy, aqterm.terminal, aqterm.asyncsshsession, aqterm.shellsession; print(qtpy.API_NAME, 'ok')"
	done

.PHONY: typecheck
typecheck: ## Run mypy
	$(PYTHON) -m mypy --explicit-package-bases --ignore-missing-imports $(SRC_DIR)

.PHONY: test
test: ## Run the tests with PyQt6 and PySide6
	mkdir -p .pytest_cache
	# Background jobs ignore Ctrl+C, so end them here
	trap 'kill $$(jobs -p) 2>/dev/null || true; wait; exit 130' INT TERM
	declare -A pids
	for api in pyqt6 pyside6; do
		QT_API=$$api QT_QPA_PLATFORM=offscreen $(PYTHON) -m pytest -n $(JOBS) \
			-o cache_dir=.pytest_cache/$$api > .pytest_cache/$$api.log 2>&1 &
		pids[$$api]=$$!
	done
	failed=
	for api in pyqt6 pyside6; do
		wait "$${pids[$$api]}" || failed+=" $$api"
		echo "=== $$api ==="
		cat .pytest_cache/$$api.log
	done
	if [[ -n $$failed ]]; then
		echo "Tests failed with:$$failed" >&2
		exit 1
	fi

.PHONY: check
check: smoke typecheck test ## Run all checks

##@ Packaging

.PHONY: build
build: ## Build the wheel and source archive in dist/
	$(PYTHON) -m build --outdir dist

.PHONY: clean
clean: ## Remove build output and caches (keeps .venv)
	rm -rf dist build aqterm.egg-info .mypy_cache .pytest_cache .ruff_cache
	find aqterm $(wildcard tests) -type d -name __pycache__ -prune -exec rm -rf {} +

##@ Help

.PHONY: help
help: ## Show this help
	@awk 'BEGIN {FS = ":.*##"; printf "Usage:\n  make \033[36m<target>\033[0m\n"} \
		/^[a-zA-Z_-]+:.*?## / {printf "  \033[36m%-12s\033[0m %s\n", $$1, $$2} \
		/^##@/ {printf "\n\033[1m%s\033[0m\n", substr($$0, 5)}' $(MAKEFILE_LIST)
