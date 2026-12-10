PY ?= .venv/bin/python
ifeq ($(OS),Windows_NT)
PY = .venv/Scripts/python
endif
SCENARIO ?= greenfield

.PHONY: setup test lint demo demo-all serve dashboard fixtures openapi clean

setup:
	python -m venv .venv
	$(PY) -m pip install -r requirements-dev.txt

test:
	$(PY) -m pytest --cov=shortener --cov=orchestrator --cov=agents --cov-report=term-missing

lint:
	$(PY) -m ruff check .
	$(PY) -m mypy orchestrator agents shortener

demo:
	$(PY) -m orchestrator run $(SCENARIO)

demo-all:
	$(PY) -m orchestrator run greenfield
	$(PY) -m orchestrator run brownfield
	$(PY) -m orchestrator run ambiguous
	$(PY) -m orchestrator report

serve:
	$(PY) -m uvicorn shortener.app:app --reload --port 8000

dashboard:
	$(PY) -m uvicorn dashboard.app:app --port 8001

fixtures:
	$(PY) scripts/build_fixtures.py

openapi:
	$(PY) scripts/export_openapi.py

clean:
	rm -rf .runs shortener.db .pytest_cache .coverage
