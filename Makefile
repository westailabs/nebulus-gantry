# Nebulus Gantry — Phase 1A helpers

.PHONY: smoke start dry-run stop test test-frontend

GANTRY_HOST_BIND ?= 127.0.0.1
GANTRY_HOST_PORT ?= 3002

start:
	python3 scripts/gantry_start.py --detach

dry-run:
	python3 scripts/gantry_start.py --dry-run

stop:
	GANTRY_GATE_OK=1 docker compose down

smoke:
	GANTRY_BASE_URL=http://$(GANTRY_HOST_BIND):$(GANTRY_HOST_PORT) \
		python3 scripts/smoke_mock.py

test:
	PYTHONPATH=. python3 -m pytest backend/tests -v

test-frontend:
	cd frontend && npm test
