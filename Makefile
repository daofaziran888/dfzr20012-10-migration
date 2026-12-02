.PHONY: install backend frontend test evidence-test evidence-scenario evidence-smoke

install:
	cd backend && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
	cd frontend && npm ci

backend:
	cd backend && ./run.sh

frontend:
	cd frontend && npm run dev

test:
	cd backend && .venv/bin/python -m pytest tests/ -q

evidence-test:
	cd backend && .venv/bin/python -m pytest tests/test_evidence_migration.py -q

evidence-scenario:
	cd backend && .venv/bin/python scripts/evidence_scenario.py

evidence-smoke:
	cd backend && .venv/bin/python scripts/http_evidence_smoke.py --base-url http://127.0.0.1:8000
