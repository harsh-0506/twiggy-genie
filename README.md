# Twiggy Genie

Twiggy Genie is a planned food ordering agent built with FastAPI and MCP,
with dietary checks, cart management and order tracking. This phase provides
the API health checks and a local PostgreSQL database.

## Local setup

Run from the repository root with Python 3.14 and Docker Compose.
If needed, create the virtual environment with `python3.14 -m venv .venv`.

```bash
.venv/bin/python -m pip install -e './backend[dev]'
cp -n .env.example .env
```

For a new .env, replace the password placeholder with a local password before
starting PostgreSQL. Use a free POSTGRES_PORT if 5432 is busy. The named
volume persists across restarts. Changing .env won't reset an existing
database password.

```bash
docker compose config --quiet
docker compose up -d --wait db
.venv/bin/python -m uvicorn app.main:app --reload
```

In another terminal, check liveness and database readiness.

```bash
curl -i http://127.0.0.1:8000/health
curl -i http://127.0.0.1:8000/ready
```

## Checks

Only the integration test needs PostgreSQL. Stop the API with Ctrl+C
and stop PostgreSQL with `docker compose stop db` when finished.

```bash
.venv/bin/python -m pip check
.venv/bin/python -m ruff check backend
.venv/bin/python -m ruff format --check backend
.venv/bin/python -m pytest backend -m 'not integration'
.venv/bin/python -m pytest backend -m integration
```

## AI usage log

- Backend foundation — Codex inspected the workspace, configured dependencies
  and PostgreSQL, implemented the health routes and tests, wrote the setup
  instructions and ran local verification commands.
