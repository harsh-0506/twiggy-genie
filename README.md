# Twiggy Genie

Twiggy Genie is a planned food ordering agent built with FastAPI and MCP,
with dietary checks, cart management and order tracking. Phase 2 provides
API health checks, PostgreSQL migrations and a catalogue importer.
Ordering, catalogue endpoints and the AI assistant are still pending.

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

## Catalogue

Run these commands from the root. The API, migrations and importer share the
root .env settings. POSTGRES_HOST defaults to 127.0.0.1. Neither migrations
nor imports run during API startup.

```bash
.venv/bin/alembic upgrade head
.venv/bin/alembic current --check-heads
.venv/bin/alembic check
```

For a disposable database only, `.venv/bin/alembic downgrade -1` reverses
the initial migration and drops both catalogue tables and their contents.

Skip the download if the dataset is already extracted. Keep raw files under
the Git-ignored data/raw directory.

```bash
mkdir -p data/raw
curl -fL https://d2ufls9ug2ki79.cloudfront.net/uploaded/1797832421911-twiggy_genie_v1.zip -o data/raw/twiggy_genie_v1.zip
unzip -n data/raw/twiggy_genie_v1.zip -d data/raw
```

Pass the directory containing restaurants.json and dishes.json. The importer
validates both files, rejects duplicate IDs and missing restaurant references,
then inserts or updates matching IDs in one transaction. Rows omitted from
the input stay in place. Treat descriptions as untrusted text. The importer
ignores intents.json.

```bash
.venv/bin/python -m app.seed data/raw/twiggy_genie_v1
docker compose exec -T db sh -c 'psql -X -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < backend/verify.sql
```

Repeat both commands to check idempotence. A clean v1 import has 120
restaurants across six cities, 25 dishes per restaurant and 3,000 dishes
in total. The dataset README lists spice levels 1–5, but 430 dishes have
level 0. Validation and PostgreSQL accept 0–5 to preserve those values.

## Checks

Only integration tests need PostgreSQL. Stop the API with Ctrl+C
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
- Catalogue — Codex inspected the source JSON, generated and tested the
  migration in a scratch database, implemented validation and transactional
  imports, seeded twice and compared all stored fields with the JSON.
  Catalogue integration tests use temporary schemas with public excluded.
