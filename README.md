# Twiggy Genie

Twiggy Genie is a planned food ordering agent built with FastAPI and MCP,
with dietary checks, cart management and order tracking. Phase 3 provides
API health checks, PostgreSQL migrations, a catalogue importer, authentication,
profiles and evaluation tokens.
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
.venv/bin/alembic upgrade head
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

From revision 911e9f260bb9, downgrading to 197725dffab5 removes all account,
profile and token data. Test downgrades only in a disposable schema.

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

## Accounts and profiles

Start the API as above. The examples use a placeholder password. Replace
it with a local test password (12–128 characters). Signup creates a profile
and returns safe account details. Login issues a token. Email addresses
are trimmed and lowercased. Duplicate signup returns 409.

```bash
api=http://127.0.0.1:8000/api
curl -fsS "$api/auth/signup" -H 'Content-Type: application/json' \
  -d '{"email":"user@example.org","password":"<local-password>","profile":{"city":"Pune","address":"Demo address","latitude":18.52,"longitude":73.86,"diet":"jain","allergens":[],"budget":600}}'

token=$(curl -fsS "$api/auth/login" -H 'Content-Type: application/json' \
  -d '{"email":"user@example.org","password":"<local-password>"}' |
  .venv/bin/python -c 'import json,sys; print(json.load(sys.stdin)["token"])')

curl -fsS "$api/me" -H "Authorization: Bearer $token"
curl -fsS -X PATCH "$api/me" -H "Authorization: Bearer $token" \
  -H 'Content-Type: application/json' -d '{"budget":750,"allergens":["peanuts","tree nuts"]}'
curl -fsS -X POST "$api/auth/logout" -H "Authorization: Bearer $token"
unset token
```

PATCH accepts profile fields directly. Changing cities clears the old street
address unless you send a replacement in the same request. Send latitude and
longitude together. If you omit both when changing cities, regular accounts
lose the old coordinates and evaluation accounts use the new city centre.
Budgets are positive integer rupees.

Passwords use Argon2id. The server stores SHA-256 token digests. Tokens
expire after TOKEN_TTL_MINUTES (default 1440). Logout revokes only the
presented token. Missing, invalid, revoked and expired tokens return 401.
Keep tokens private and avoid logging request bodies or authorization headers.

### Evaluation

Each unauthenticated request creates a separate account without login
credentials. The response is HTTP 200 with only `{"token":"<opaque-token>"}`.
Use that token as a bearer credential for /api/me. Omitting budget selects
INR 500. EVAL_REQUESTS_PER_MINUTE defaults to 120 successful validations
per rolling minute per API process across all callers. Excess requests
return 429. Restarting the process resets the counter.

```bash
curl -fsS -X POST http://127.0.0.1:8000/api/eval/token \
  -H 'Content-Type: application/json' \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
```

- Diet must be one of `veg`, `jain`, `eggetarian`, `nonveg`.
- Allergens are `dairy`, `egg`, `gluten`, `peanut`, `shellfish`, `soy`,
  `tree_nut`. An empty list is valid. Case and spacing are normalized.
  Peanuts, eggs, tree nut, tree nuts and tree-nuts are accepted aliases.
  Duplicates are removed. Unsupported allergens return 422.
- City matching ignores case and surrounding whitespace. Bangalore maps
  to Bengaluru. Evaluation coordinates are approximate demo assumptions
  without geocoding.

| City | Latitude | Longitude |
|---|---:|---:|
| Bengaluru | 12.9716 | 77.5946 |
| Mumbai | 19.0760 | 72.8777 |
| Delhi | 28.6139 | 77.2090 |
| Hyderabad | 17.3850 | 78.4867 |
| Chennai | 13.0827 | 80.2707 |
| Pune | 18.5204 | 73.8567 |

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
- Authentication — Codex reviewed the catalogue counts and allergen values,
  implemented accounts and bearer authentication, tested migration reversal
  and real HTTP requests in isolation, and independently compared ordered
  catalogue checksums before and after upgrading development.
- Profile updates — A live check caught a Pune address left on a Delhi
  profile. ChatGPT helped fix the update logic and wrote regression tests.
