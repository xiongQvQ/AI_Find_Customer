PYTHON ?= python
.PHONY: check test-core build-web
check: test-core build-web

test-core:
	cd backend && $(PYTHON) -m pytest -q tests/test_graph.py tests/test_evaluate.py tests/test_automation/test_job_queue.py

build-web:
	cd frontend && npm ci --no-audit --no-fund && npm run build
