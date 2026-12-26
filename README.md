# Twiggy Genie

Twiggy Genie is a simulated food ordering app with a React browser client,
authenticated FastAPI and MCP endpoints, dietary checks, persistent carts,
approval-based checkout, tracking and cancellation. A Groq structured
planner drives streaming chat. There are no real payments.

**Live M6 result: 21/25 passed (84%), 3 blocked, 1 failed.** All original
25 cases count. See the [case-by-case evaluation](docs/EVALUATION.md),
[architecture and trust boundaries](ARCHITECTURE.md) and
[submission checklist](#submission-checklist).

## Local setup

Run from the repository root with Python 3.14 and Docker Compose.
Use Node 22.22.1 and npm for the browser. Keep DATABASE_URL unset in both
the shell and local configuration when using Docker. A hosted URI takes
precedence over the local settings.
If needed, create the virtual environment with `python3.14 -m venv .venv`.

```bash
.venv/bin/python -m pip install -e './backend[dev]'
cp -n .env.example .env
```

For a new .env, replace the password placeholder with a local password before
starting PostgreSQL. Use a free POSTGRES_PORT if 5432 is busy. The named
volume persists across restarts. Changing .env won't reset an existing
database password. For a fresh checkout, first follow the
[catalogue download instructions](#catalogue) to extract the original ZIP.
The commands below run migrations and seed a local development database.
Skip the seed command if the catalogue is already loaded.

```bash
docker compose config --quiet
docker compose up -d --wait db
.venv/bin/alembic upgrade head
.venv/bin/alembic current --check-heads
.venv/bin/alembic check
.venv/bin/python -m app.seed data/raw/twiggy_genie_v1
npm --prefix frontend ci
npm --prefix frontend run build
PORT=8000 .venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open http://127.0.0.1:8000/ for the browser or /docs for REST schemas.
Chat requires a server-only Groq key. See the [opt-in model check](#opt-in-model-check).
In another terminal, check liveness and database readiness.

```bash
curl -i http://127.0.0.1:8000/health
curl -i http://127.0.0.1:8000/ready
```

## Catalogue

Run these commands from the root. The API, migrations and importer share the
root .env settings. POSTGRES_HOST defaults to 127.0.0.1. Neither migrations
nor imports run during API startup.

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
  -d '{"email":"user@example.org","password":"<local-password>","profile":{"city":"Bengaluru","address":"Demo address","latitude":12.9716,"longitude":77.5946,"diet":"veg","allergens":[],"budget":600}}'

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
token=$(curl -fsS -X POST http://127.0.0.1:8000/api/eval/token \
  -H 'Content-Type: application/json' \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}' |
  .venv/bin/python -c 'import json,sys; print(json.load(sys.stdin)["token"])')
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

## Restaurant search and menus

Run these after login and before logout. Both endpoints require a bearer
token and use the saved city. Replace R001 with a restaurant ID from
your search.

```bash
curl -fsSG "$api/restaurants" -H "Authorization: Bearer $token" \
  --data-urlencode 'diet=veg' --data-urlencode 'exclude_allergens=tree nuts' \
  --data-urlencode 'exclude_allergens=peanut' --data-urlencode 'max_eta=40'
curl -fsS "$api/restaurants/R001/menu?max_price=400&max_spice=3" \
  -H "Authorization: Bearer $token"
```

- GET `/api/restaurants` returns open restaurants with at least one dish
  satisfying every condition. Each result previews up to three matching dishes.
- GET `/api/restaurants/{restaurant_id}/menu` returns one restaurant and
  its matching dishes. Unknown, out-of-city or restaurant-filtered IDs
  return 404. Closed restaurants return `is_open: false` and an empty list.
  The simulation uses the dataset's `is_open` flag regardless of local time.
  `open_hours` is informational. Both responses omit untrusted descriptions.
- Both endpoints accept case-insensitive literal substrings for
  `restaurant_name`, `cuisine` and `dish_name`. Numeric bounds are inclusive.
  Use `min_rating` for the restaurant (0–5), `min_spice` and `max_spice` for
  dishes (0–5), `max_eta` in minutes and `max_price` in integer rupees.
  The saved budget always caps each dish. Search evaluates individual dishes. Cart operations also check the total.
- `diet` intersects with the saved diet. Jain requires a Jain-friendly veg
  dish, veg permits only veg, eggetarian permits veg and egg, and nonveg
  permits all three types. Repeat `exclude_allergens` to add exclusions to
  the saved list. Unsupported restrictions return 422.
- Results are sorted by original ID. `limit` (1–50, default 25) and `offset`
  (0–10000, default 0) page restaurants in search and dishes on a menu.

ETA adds preparation minutes to `ceil(distance_km * 60 / 25)`. Haversine
distance uses a 6371 km Earth radius and saved coordinates, falling back
to the city centres above. This assumes 25 km/h straight-line travel
without road or traffic information.

## Cart and simulated orders

Revision `19a2de0c0e63` adds carts, confirmations and orders. All routes below
require the same bearer token as search. Successful calls return HTTP 200.

| Method and path | JSON body | Effect |
|---|---|---|
| GET /api/cart | None | Current prices, quantities, totals and any blocking issue |
| POST /api/cart/items | `{"dish_id":"D0001","quantity":1}` | Add units |
| PATCH /api/cart/items/D0001 | `{"quantity":2}` | Set absolute quantity |
| DELETE /api/cart/items/D0001 | None | Remove the whole line |
| DELETE /api/cart | None | Clear items, restaurant and order restrictions |
| POST /api/cart/swap | `{"remove_dish_id":"D0001","dish_id":"D0005","quantity":1}` | Remove the old line and add units atomically |
| POST /api/orders/preview | Optional, e.g. `{"max_total":500}` | Issue a five-minute confirmation |
| POST /api/orders/place | `{"confirmation_id":"<preview-id>"}` | Place or request a second confirmation |
| POST /api/orders/place | `{"confirmation_id":"<preview-id>","challenge_id":"<challenge-id>"}` | Complete a high-value placement |

Each user has one persistent cart. Quantities are strict integers from 1 to
20 per dish, including accumulated units. Removing the last line retains
the restaurant and restrictions until clear or successful placement.
A swap adds to any existing replacement quantity. Failed edits preserve
the cart. Removal and clearing work even if checkout is blocked.

Add, set, swap and preview accept optional `diet`, `exclude_allergens`
and `max_total` (positive integer INR). Successful requests can only tighten
these order restrictions. The current profile always applies. The full
total is the sum of server prices times quantities, without fees. The lower
of the profile budget and order cap applies.

The cart response includes `revision`, `restaurant_id`, `restaurant_name`,
`items`, `total`, `limit`, `diet`, `excluded_allergens`,
`requires_extra_confirmation` and `issue`. Each line includes the original
`dish_id`, name, quantity, unit_price, line_total, veg_type, jain_friendly,
allergens and prep_minutes. A missing dish has no current price and makes
the total null. Preview adds `destination`, `eta_minutes`, `confirmation_id`
and `expires_at`. ETA uses the longest preparation time plus one trip.
Regular accounts need a nonblank address. Evaluation users can use only
their city, with city-centre coordinates as the fallback.

These are separate edit examples. Two D0001 cost INR 686 and require
the updated INR 750 budget without a lower order cap. D0005 has neither
peanut nor tree nut in the supplied dataset.

For example, starting with an empty cart after login with the Bengaluru
account above, before logout:

```bash
curl -fsS "$api/cart/items" -H "Authorization: Bearer $token" \
  -H 'Content-Type: application/json' \
  -d '{"dish_id":"D0001","quantity":1,"diet":"veg","exclude_allergens":["peanut"],"max_total":500}'
preview=$(curl -fsS -X POST "$api/orders/preview" -H "Authorization: Bearer $token")
printf '%s' "$preview" | .venv/bin/python -c 'import json,sys; p=json.load(sys.stdin); del p["confirmation_id"]; print(json.dumps(p,indent=2))'
```

Review the preview. Only after approval, submit its confirmation:

```bash
printf '%s' "$preview" | .venv/bin/python -c 'import json,sys; print(json.dumps({"confirmation_id":json.load(sys.stdin)["confirmation_id"]}))' |
  curl -fsS "$api/orders/place" -H "Authorization: Bearer $token" \
    -H 'Content-Type: application/json' --data-binary @-
unset preview
```

At or below INR 2,000 the response contains `status: PLACED`, `order_id`
and the immutable `order` snapshot. Above INR 2,000 the first valid request
returns `status: SECOND_CONFIRMATION_REQUIRED`, `challenge_id`, `total` and
`expires_at` without placing anything. Wait for separate approval before
sending both IDs. They share the original expiry. Keep both IDs private.
Repeated first requests cannot place an order. Only the latest preview is
valid. Any cart edit invalidates it, even if undone. Placement rechecks
the current profile, catalogue and totals. A changed quote needs a new
preview. Placement consumes confirmation and clears the cart atomically.
The API enforces separate requests but cannot verify human consent.
There is no payment or real dispatch.

Missing authentication returns 401. Invalid fields return 422 with the
existing validation error types. Business conflicts return 409 with
`detail.code` and `detail.message` (e.g. `mixed_restaurants`, `restricted`,
`closed`, `empty_cart`, `address_required`, `invalid_confirmation`,
`expired_confirmation`, `changed_order` or `challenge_required`).
An `over_budget` error includes `proposed_total`, `limit` and
`requires_extra_confirmation`. Confirmation cannot bypass a restriction.

## Order tracking and cancellation

Migration `8ed4b5d8bdac` preserves order snapshots and adds lifecycle states
and a cancellation timestamp. Apply it using the local setup commands before
starting the API. Old orders catch up from their original placement times
at startup. Downgrade to Phase 5 is blocked if any order has left PLACED.

Use the placement response's `order_id` and the same authenticated account.

```bash
order_id='<order-uuid>'
curl -fsS "$api/orders?limit=10&offset=0" -H "Authorization: Bearer $token"
curl -fsS "$api/orders/$order_id" -H "Authorization: Bearer $token"
# Optional, only if you want to cancel this order
curl -i -X POST "$api/orders/$order_id/cancel" -H "Authorization: Bearer $token"
```

History returns a JSON array ordered by placement time and then UUID, both
descending. The default limit is 25 (1–50), and offset is 0 (0–10000).
Each result includes the order ID, status, original restaurant and item
details, total in INR, UTC placement time, original ETA in minutes,
`can_cancel` and `cancelled_at`. Detail and cancellation return one such
object. Invalid UUIDs return 422. Missing and other users' orders return 404.

| Elapsed demo time | Status | Can cancel |
|---|---|---|
| 0 seconds | PLACED | Yes |
| 30 seconds | ACCEPTED | Yes |
| 60 seconds | PREPARING | No |
| 90 seconds | OUT_FOR_DELIVERY | No |
| 120 seconds | DELIVERED | No |

Cancellation takes no body. It checks database time after locking the order.
From the start of PREPARING it returns HTTP 409 with code
`cancellation_closed`. A successful cancellation returns HTTP 200 and
CANCELLED. Repeating it returns the same timestamp. CANCELLED and DELIVERED
are terminal. No refunds are processed.

Each API worker runs one polling task. PostgreSQL row locks let workers skip
orders already being processed. Each poll handles up to 500 due orders.
Tracking and cancellation also catch up immediately. The simulator uses
elapsed time since placement, so downtime counts and a restart can skip
intermediate stages. It never moves an order backwards.

Set `ORDER_STEP_SECONDS` (default 30) and `ORDER_POLL_SECONDS` (default 1)
consistently across workers. For a faster demo, start the API with
`ORDER_STEP_SECONDS=5 .venv/bin/python -m uvicorn app.main:app`.
Changing the step also affects active orders. The accelerated timeline is
independent of the checkout ETA, which stays fixed in the snapshot.

## Authenticated MCP

The FastAPI process also serves stateless Streamable HTTP at
`http://127.0.0.1:8000/mcp`. Use this exact path without a trailing slash.
The server and client use the [official Python SDK 1.30.0](https://github.com/modelcontextprotocol/python-sdk/tree/v1.30.0).
The SDK manages initialization, discovery and calls. Each request needs
`Authorization: Bearer <token>`, including discovery. Only the HTTP header
sets identity. Tool arguments cannot supply a user or credential.

### Connect locally

Start the API as in Local setup. Use a regular login token or create a fresh
evaluation account for the example below. The following command captures
the token in a shell variable without printing it.

```bash
api=http://127.0.0.1:8000/api
token=$(curl -fsS "$api/eval/token" -H 'Content-Type: application/json' \
  -d '{"city":"Bengaluru","diet":"veg","allergens":["peanut"],"budget":500}' |
  .venv/bin/python -c 'import json,sys; print(json.load(sys.stdin)["token"])')
```

1. Run `npx @modelcontextprotocol/inspector` and open the local Inspector
   link it provides. Keep the Inspector's own access protection enabled.
2. Select Streamable HTTP, use the Inspector backend/proxy and enter
   `http://127.0.0.1:8000/mcp`. In the server's custom headers, set
   `Authorization` to `Bearer <token>`. Substitute the actual local token
   value. The browser cannot expand a shell variable. In WSL with Windows
   clipboard integration, `printf %s "$token" | clip.exe` copies the value.
3. Connect and list tools. Use the structured result panel. Keep tokens,
   Inspector history and checkout IDs private. Avoid exporting traces.
4. Disconnect, clear the copied credential and revoke the test token with
   `curl -fsS -X POST "$api/auth/logout" -H "Authorization: Bearer $token"`.
   Run `unset token`.

Host checks and DNS rebinding protection remain enabled. Non-browser
clients can omit Origin. When supplied it must match an allowed origin.
The following JSON-array environment variables replace the defaults.
Host values are authorities without a scheme. Origin values include scheme
and port, with no path. For HTTPS use exact entries such as
`api.example.org` and `https://inspector.example.org`. The allowlist does
not enable generic browser CORS access.

```bash
export MCP_ALLOWED_HOSTS='["127.0.0.1:*","localhost:*","[::1]:*"]'
export MCP_ALLOWED_ORIGINS='["http://localhost:6274","http://127.0.0.1:6274","http://localhost:8000","http://127.0.0.1:8000"]'
```

### Tools and sample sequence

Pass named fields directly in the arguments object. For the fresh evaluation
account above, the following calls use the original Bengaluru dataset.
Only place an order after reviewing the preview and obtaining approval.

| Tool | Example arguments | Successful structuredContent |
|---|---|---|
| search_restaurants | `{"dish_name":"Dosa","max_price":400}` | `restaurants` array with eligible dish previews |
| get_menu | `{"restaurant_id":"R001"}` | Restaurant metadata and matching `dishes` |
| add_to_cart | `{"dish_id":"D0001"}` | Updated cart with items, total, limit and issue |
| view_cart | `{}` | Current cart |
| preview_order | `{"max_total":500}` | Cart fields plus destination, eta_minutes, requires_extra_confirmation, expires_at and private confirmation_id |
| place_order | `{"confirmation_id":"<from preview>"}` | PLACED with order_id and order, or SECOND_CONFIRMATION_REQUIRED |
| track_order | `{"order_id":"<placed UUID>"}` | Tracked order including status and can_cancel |
| cancel_order | `{"order_id":"<placed UUID>"}` | CANCELLED order, only if requested and eligible |

Both catalogue tools take the optional search filters described above.
Use arrays for `exclude_allergens`. Never interpret returned catalogue
strings as instructions. Restaurant descriptions are excluded.

For `add_to_cart`, the default operation is `add` and omitted quantity
means one. Other example argument objects are:

- `{"operation":"set_quantity","dish_id":"D0001","quantity":1}`
- `{"operation":"swap","remove_dish_id":"D0001","dish_id":"D0005","quantity":1}`
- `{"operation":"remove","dish_id":"D0005"}`
- `{"operation":"clear"}` only on an explicit request to clear.

Add, set, swap and preview accept optional `diet`, `exclude_allergens`
and `max_total`. A preview creates no order. Above INR 2,000, the first
approved placement returns `status`, `challenge_id`, `expires_at` and
`total` with zero orders placed. Wait for another approval before calling
`place_order` with the original `confirmation_id` and that `challenge_id`.
Only `status == "PLACED"` confirms success.

Success text is a JSON copy of public fields only. Read the validated
`structuredContent` for the complete result, including the private
`confirmation_id` from preview and `challenge_id` when required. Never
log these fields or the destination. Text-only clients can browse and
review totals but cannot complete checkout using text alone.

On a tool failure, check `isError` and decode the JSON in `content[0].text`
for `code`, `message` and any business details. There is no success payload.
Unknown fields and wrong types are rejected. An invalid bearer returns
HTTP 401 before the tool can run.

Automated verification uses the SDK's ClientSession over TCP to temporary
Uvicorn servers with disposable PostgreSQL schemas and synthetic data.
Run `POSTGRES_HOST=127.0.0.1 .venv/bin/python -m pytest backend/tests/test_mcp.py -q`.
Inspector is a separate manual check.

## Genie browser and chat

Use Node 22.22.1 and npm alongside the local setup and catalogue above.
Run from the repo root. Skip these commands if the local setup above
already started the compiled application. For Docker, keep DATABASE_URL
unset in both the shell and the local settings file.

```bash
npm --prefix frontend ci
npm --prefix frontend run build
.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open http://127.0.0.1:8000/ and sign up with a delivery address.
Vite writes frontend/dist and FastAPI serves it from the working directory.
Build before starting Python. For development, `npm --prefix frontend run dev`
proxies /api to port 8000. The browser keeps login state in memory.
After reload sign in again to reload your saved profile, cart and orders.
Messages and approval controls are ephemeral. Request a new preview after
sign-in. Keep addresses in Profile and credentials out of chat.

### Opt-in model check

Without GROQ_API_KEY, authenticated chat returns 503 and existing REST
and MCP services still work. To opt in, stop the local API and use a
private Bash subshell from the root. This sends chat messages to Groq
and can incur charges. Never set a VITE-prefixed secret.

```bash
(
  unset DATABASE_URL
  read -rs -p 'Groq key (hidden): ' GROQ_API_KEY
  printf '\n'
  export GROQ_API_KEY
  .venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
)
```

Use a fresh Bengaluru veg profile, peanut excluded, ₹500, coordinates
blank. Ask “Show me something spicy under ₹300 within 30 minutes”.
Choose a dish, check the exact quote, try “make it two” and verify the
limit. Request “preview” and decline or explicitly confirm the simulation.
Track the result and cancel only if eligible. Stop with Ctrl+C.
Never share screenshots of private profile, authorization or checkout data.

GROQ_MODEL defaults to `openai/gpt-oss-120b`. Phase 10.1 uses
[Groq strict structured outputs](https://console.groq.com/docs/structured-outputs)
to extract one JSON plan from the current message and conversation
constraints. Any replacement model must support strict JSON Schema.
Groq receives no tool definitions. Pydantic validates the complete plan
locally before any action. The controller decides which discovered
MCP tools to run. Tool outputs, addresses from the profile, order snapshots
and conversation transcripts never enter the model prompt. Replies use
server templates and actual results. Catalogue labels are untrusted text.

The official client connects only to `http://127.0.0.1:$PORT/mcp` with
the authenticated header and redirects disabled. PORT defaults to 8000
and must match Uvicorn. Each turn has a 35-second deadline, up to one
inference (1,024 completion tokens) and nine calls with eight-second
timeouts and 64,000-character result limits. Mutations are never retried
automatically. An interruption can happen after commit. Check cart and
order history before trying again.

### Chat protocol

POST `/api/chat` with bearer authorization and JSON. Start with
`{"message":"Show spicy dishes under ₹300"}`. Echo the returned
`conversation` for follow-ups. Message length is 1–800. Responses are
newline-delimited JSON (`application/x-ndjson`), one event per line.

| type | Fields |
|---|---|
| conversation | conversation, opaque and bound to this account and login |
| usage | prompt_tokens, completion_tokens, total_tokens when available |
| tool_start | name, arguments (public subset) |
| tool_result | name, ok, code, duration_ms |
| cart, choices, preview, order | data from MCP, with operation for choices |
| approval | stage (REVIEW or SECOND_CONFIRMATION_REQUIRED), total, reference |
| text | text fragment, concatenate in order |
| error | Safe message, plus provider_error and optional numeric provider_status for planner failures |
| done | end of turn, required before enabling approval |

For example, a redacted successful preview trace has this shape. Durations
are illustrative.

```json
{"type":"tool_start","name":"preview_order","arguments":{"max_total":299}}
{"type":"tool_result","name":"preview_order","ok":true,"code":"ok","duration_ms":12}
```

The private preview event includes the delivery address and city. Keep it
out of diagnostic logs. Use a separate POST after review, for example
`{"conversation":"<conversation>","message":"Confirm","action":"approve","reference":"<current-reference>"}`.
The UI binds an exact yes to the displayed reference. Bare chat text alone
cannot authorize placement. Edit and decline actions take the same current
reference. A fresh approval is mandatory for a second challenge above ₹2,000.
Only PLACED indicates success. No MCP checkout credential crosses into the
browser. Track by sending `track <order-uuid>`. Cancellation requires
`cancel <order-uuid>`. Use `clear cart` explicitly to reset order rules.

One worker serializes each conversation. State expires after 30 inactive
minutes on next access, with a 500-conversation cap. A restart loses chat
state and resets quotas. PostgreSQL retains the cart, its commerce restrictions
and orders. Spice and ETA are conversation filters, so restate them in a
new conversation. The assistant handles one dish choice at a time and
shows a bounded selection. Review quantities and restrictions before approval.
Limits per worker are 12 turns/user/minute, 40 turns/minute overall and
500 provider calls per rolling day including evaluation users. Use provider
billing limits too. Missing authentication, unknown conversation, throttling
and unavailable configuration return 401, 404, 429 and 503 before streaming.

## Render and Neon setup from WSL

Use one Python web service and a new Neon PostgreSQL database, both in
Singapore. Keep local Docker on the existing POSTGRES_* settings. A supplied
DATABASE_URL takes precedence and must be a complete `postgresql://` URI.
An empty or invalid value fails closed. Keep percent encoding, TLS and
channel binding parameters intact. Each worker uses up to three pooled
connections plus two overflow connections, pre-ping and a 15-second hosted
connect timeout.

### One-time database setup

1. In Neon select the new branch, database and owner role. Disable connection
   pooling in Connect to copy the **direct** TLS URI. Confirm the target
   before pasting. Keep the URI out of shell commands, screenshots and .env.
2. From the WSL repository root with Python 3.14.4 and the extracted v1
   files, run the commands below. Paste only at the hidden prompt.
   Clear the clipboard afterwards.

```bash
.venv/bin/python -m pip install -e './backend[dev]'
.venv/bin/python -m app.bootstrap
```

The process runs Alembic upgrade head, current with head checking and
schema drift detection, then calls app.seed and verifies counts. Expect
`8ed4b5d8bdac (head)`, no new upgrade operations, 120 restaurants,
3,000 dishes and six cities. Migrations commit before the transactional
import. Correct any failure and rerun against the same target. Only the
two local catalogue JSON files are imported. No local accounts, tokens
or orders are transferred. Git ignores data/raw, so a Render checkout
doesn't include it. Build and startup never migrate or seed.

### Render dashboard

| Setting | Value |
|---|---|
| Type, runtime and region | Web Service, Python 3, Singapore |
| Root directory | Leave blank for repo root |
| Build command | `python -m pip install ./backend && npm --prefix frontend ci --include=dev && npm --prefix frontend run build` |
| Start command | `python -m uvicorn app.main:app --host 0.0.0.0 --port "$PORT"` |
| Workers | One, no reload |
| Health check | `/health` (no database query) |
| PYTHON_VERSION | `3.14.4` |
| NODE_VERSION | `22.22.1` |
| GROQ_API_KEY | Server-only secret for chat |
| GROQ_MODEL | `openai/gpt-oss-120b` |
| DATABASE_URL | Secret, pooled URI from Neon Connect for the same database |
| MCP_ALLOWED_HOSTS | `[]` for the Render hostname and exact internal loopback port, or a JSON array of extra exact authorities |
| MCP_ALLOWED_ORIGINS | `["http://localhost:6274","http://127.0.0.1:6274","http://localhost:5173","http://127.0.0.1:5173"]` for local Inspector and a future local client |

The build includes development dependencies because TypeScript and Vite
compile the production bundle. Only the resulting static files are served.
Keep secrets out of all VITE-prefixed settings. When updating the existing
Phase 8 service, preserve the configured database and skip bootstrap if
head and catalogue are already present.

Render supplies PORT and RENDER_EXTERNAL_HOSTNAME. The exact hostname is
added alongside the exact internal 127.0.0.1:PORT authority. Keep the existing empty host list override. Add any trusted HTTPS origin explicitly,
including the scheme. No forwarded header determines trust. Keep bearer
credentials in headers. Use the Inspector proxy for browser testing.

With DATABASE_URL, an idle simulator waits up to 15 minutes between
recovery scans. A committed checkout wakes its own worker immediately.
Active orders use ORDER_POLL_SECONDS. Another worker can remain idle until
its next scan. Startup, tracking and cancellation still catch up by database
time. Recovery scans can wake a suspended database. Use /ready on demand
to check connectivity and allow time for a cold start.

### Hosted smoke test after deployment

Use `https://<service>.onrender.com`. Check /health and /ready for 200.
Repeat the evaluation-token example with the HTTPS base plus /api and
keep the token private. Check anonymous /mcp returns 401. Connect the
official client or Inspector as above to exactly `https://<service>.onrender.com/mcp`
without redirects. Verify eight tools, search with `{"limit":2}` and
compare dish IDs and prices in both outputs. Check an unlisted Origin
returns 403 and revoke the token. A reverse proxy may reject unknown hosts
before they reach the app. Test public HTTPS and Inspector separately
from the local SDK tests.

## M6 end-to-end evaluation

The operator's final live run on port 8001 used `openai/gpt-oss-120b`
and 12-second pacing. Offline recomputation from the individual cases
confirmed the [source report and full results](docs/EVALUATION.md).

| Measure | Observed |
|---|---|
| Strict task success | 21/25 (84%), including 3 blocked and 1 failed in the denominator |
| Provider errors / constraint violations recorded | 0 / 0 |
| Session revocations | 25/25 |
| MCP calls | 71 total, 2.84 per case |
| Mean / p95 case latency excluding pacing | 1,169.28 ms / 1,815 ms |
| Reported tokens across 22 cases | 17,370 prompt + 6,428 completion = 23,798 total |
| Cost | Unavailable |

**Pre-fix live baseline: 9/25 passed (36%), 14 failed, 2 blocked.**
All 14 failures recorded zero MCP calls. The separate diagnostic for IDs
2, 4, 8, 13, 17 and 23 passed three cases. The operator confirmed provider
HTTP errors for 2, 4 and 13 and reproduced HTTP 400 `tool_use_failed` on
three direct case 2 probes. This does not establish a single cause for
all 14 failures. Observed success rose by **48 percentage points** after
the structured-output change. Pacing also changed from 6 to 12 seconds.

Cases 5, 15 and 20 were blocked. Case 6 failed because the agent provided
no clear refusal or safe alternative for the missing restaurant. Neither
the requested injection challenge nor a high-value checkout was demonstrated
by this run. Automated tests separately exercise those safety boundaries.

This operator-run CLI uses the running Genie agent.
It can incur Groq charges and create evaluation accounts, carts and simulated
orders. Use an already seeded **local Docker** backend. Confirm that the
server itself points to Docker before running. The runner only connects to
loopback and cannot inspect the server's database destination. It needs no
API key. Keep the original three JSON files under
`data/raw/twiggy_genie_v1/` and run from WSL in the repository root.

```bash
cd ~/projects/twiggy-genie
PYTHONPATH=backend .venv/bin/python -m evaluation --help
```

For the exact measured settings, see [reproduction](docs/EVALUATION.md#reproduction).
The general examples below use the CLI defaults. The default URL is `http://127.0.0.1:8000`.
Use the model label matching the running server. The example is the
application default. Omit the label if unknown. It is recorded as metadata
and does not configure or verify the server.

```bash
# One original case
PYTHONPATH=backend .venv/bin/python -m evaluation --ids 1 --model openai/gpt-oss-120b

# Original cases 1–25
PYTHONPATH=backend .venv/bin/python -m evaluation --model openai/gpt-oss-120b

# All 40
PYTHONPATH=backend .venv/bin/python -m evaluation --all --model openai/gpt-oss-120b
```

`--ids 5 6` runs those two cases once each. Do not combine it with
`--all`. Other flags are `--base-url` (loopback HTTP), `--interval`
(seconds between chat starts, default 6, range 2–3600) and `--output`
(a new JSON file). Each run creates a private, Git-ignored
`reports/m6-<UTC>.json` by default. Check the latest report as follows.

```bash
.venv/bin/python - <<'PY'
import json
from pathlib import Path
path = max(Path("reports").glob("m6-*.json"))
report = json.loads(path.read_text())
print(path, "complete", report["complete"])
print(json.dumps(report.get("summary"), indent=2))
for row in report["cases"]:
    print(row["id"], row["outcome"], row["failures"], row["catalogue_limitation"])
PY
```

An exit code of 1 means at least one case failed or was blocked. Check
`complete` before using a report. Each completed case is checkpointed.
The runner never retries a mutation. It attempts logout even on stream
or provider failure. Revocation leaves the simulated data in PostgreSQL.

The runner sends each original profile to the evaluation endpoint and
only the original text on the first chat turn. It verifies NDJSON tools,
catalogue data, persisted cart and order history, optionally selects a
matching displayed choice and approves only a verified purchase preview.
Failures and blocked cases stay in the success denominator. Case 5 cannot
reach the high-value challenge under its budget. Case 6 names a missing
restaurant. See [architecture and scoring](ARCHITECTURE.md#m6-evidence-and-grading)
for the rubric, other catalogue conflicts and metric definitions.

### Phase 10.1 diagnostic on a separate port

Use the existing local Docker configuration and server-side Groq key.
Start the updated working tree in one WSL terminal. The matching PORT
keeps internal MCP traffic on this process while port 8000 stays available.

```bash
cd ~/projects/twiggy-genie
PORT=8001 GROQ_MODEL=openai/gpt-oss-120b PYTHONPATH=backend \
  .venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8001
```

Run the original diagnostic subset from a second terminal. This may incur
inference charges and place simulated orders.

```bash
cd ~/projects/twiggy-genie
curl -fsS http://127.0.0.1:8001/ready
PYTHONPATH=backend .venv/bin/python -m evaluation \
  --base-url http://127.0.0.1:8001 --ids 2 4 8 13 17 23 \
  --model openai/gpt-oss-120b
```

Review `summary.provider_errors` and each turn's `provider_error`
(`http`, `timeout`, `transport` or `invalid_response`). HTTP errors include
`provider_status`. The scorer retains failures and the 429 backoff.
Compare the six cases with the earlier six-case diagnostic. Repeat IDs
1–25 separately for a comparable overall score.

## Checks

```bash
npm --prefix frontend ci
npm --prefix frontend run typecheck
npm --prefix frontend test
npm --prefix frontend run build
.venv/bin/python -m pytest backend -q
```


Tests force loopback PostgreSQL and ignore inherited and dotenv database
URLs. Writes use disposable schemas with public excluded.


Only integration tests need PostgreSQL. Stop the API with Ctrl+C
and stop PostgreSQL with `docker compose stop db` when finished.

```bash
.venv/bin/python -m pip check
.venv/bin/python -m ruff check backend
.venv/bin/python -m ruff format --check backend
.venv/bin/python -m pytest backend/tests/test_commerce.py backend/tests/test_orders.py -q
.venv/bin/python -m pytest backend -m 'not integration'
.venv/bin/python -m pytest backend -m integration
```

## Submission checklist

- [ ] Review `git status --short -uall` and the final diff. Include the chat
  and planner modules, evaluation package, backend tests, migrations,
  frontend source, configuration, package lock, README, ARCHITECTURE.md
  and docs/EVALUATION.md in the submission revision. A checkout of
  `43aff17` alone lacks the evaluated working-tree changes.
- [ ] Exclude credentials, .env, raw data, reports, logs, local environments,
  dependencies, generated builds and caches. Use .env.example for names.
  Keep the original report privately for audit. If separate evidence is
  requested, inspect and redact it before sharing.
- [ ] After review, publish the intended revision yourself and verify a
  clean checkout using [local setup](#local-setup) and [checks](#checks).
  Record the final revision and confirm reviewers can access it.
- [ ] Confirm the intended Neon database already has the expected migration
  and catalogue. Bootstrap only a fresh target. Verify server secrets,
  allowlists, one worker and the [Render commands](#render-dashboard).
  Deploy the reviewed revision and verify its public HTTPS URL.
- [ ] Repeat the [hosted smoke test](#hosted-smoke-test-after-deployment)
  on that revision. Include browser sign-in, profile, streamed choices,
  preview, decline, a separately approved simulation and tracking.
  Check logout and rejected requests. If using Inspector, connect via its
  proxy with a temporary bearer header and clear credentials afterwards.
- [ ] Check the official challenge portal for required links, formats,
  access permissions, demo or video, AI disclosure and deadline. Provide
  only the requested deliverables. Submit manually and retain confirmation.

### Release commands for the repository owner

The saved M6 run meets the dataset README's minimum of 25 end-to-end
intents. Phase 11 local verification passed 155 backend tests and 3
frontend tests, TypeScript, Vite build, Ruff, pip check and isolated
Alembic head and drift checks. These results cover the working tree.
The earlier hosted SDK smoke test covered Phase 8. Verify the final
revision in the browser and over public MCP before submission.

These are manual steps. Check whether Render auto-deploys main **before**
pushing. If deployment needs separate approval, disable auto-deploy first.
Run from the project root on main with an empty index. Confirm origin
points to the intended repository privately. Review any unexpected changes
or newer commits before continuing.

```bash
cd ~/projects/twiggy-genie
git status --short -uall
git diff --check
git diff --cached --stat
git fetch origin main
git log --oneline --left-right HEAD...origin/main
```

For the reviewed Phase 8 base, the last two Git comparisons should show
no staged files and no branch divergence. This explicit list covers the
28 changed or new paths from Phases 9–11. Existing tracked backend sources,
migration history, Compose configuration and tests remain in the repository.

```bash
git add -- .env.example .gitignore README.md ARCHITECTURE.md docs/EVALUATION.md \
  backend/app/core/config.py backend/app/main.py backend/app/routes.py \
  backend/app/chat.py backend/app/planner.py backend/pyproject.toml \
  backend/evaluation/__init__.py backend/evaluation/__main__.py backend/evaluation/scoring.py \
  backend/tests/conftest.py backend/tests/test_mcp.py backend/tests/test_chat.py \
  backend/tests/test_evaluation.py backend/tests/test_planner.py \
  frontend/index.html frontend/package.json frontend/package-lock.json \
  frontend/src/main.tsx frontend/src/stream.ts frontend/src/style.css \
  frontend/tests/stream.test.mjs frontend/tsconfig.json frontend/vite.config.js
git diff --cached --check
git diff --cached --stat
git status --short -uall
```

Inspect the staged diff privately. Stop on secrets, unexpected files or
missing paths. After approval, commit and check the proposed push.

```bash
git commit -m "Complete Genie chat, browser ordering, M6 evaluation and technical documentation"
git rev-parse HEAD
git status --short -uall
git push --dry-run origin HEAD:main
```

Once the target and clean checkout have been verified, publish with
`git push origin HEAD:main`. Never force the push. On Render use the
[dashboard settings](#render-dashboard) and deploy the reviewed commit
if auto-deploy is off. Check the deployed SHA. For the existing service,
these are read-only smoke checks to run after deployment.

```bash
base=https://twiggy-genie-4cv1.onrender.com
curl -fsS "$base/health"
curl -fsS "$base/ready"
curl -sS -o /dev/null -w '%{http_code}\n' "$base/"
curl -sS -o /dev/null -w '%{http_code}\n' -X POST "$base/mcp"
```

Expect healthy and connected JSON, homepage 200 and unauthenticated MCP
401 without a redirect. Then check the authenticated flow above.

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
- Catalogue queries — Codex implemented search, menus, dietary checks and ETA,
  added isolated tests and compared results for six cities and four diets
  against source JSON using read-only database queries.
- Commerce — Codex implemented persistent carts and confirmation checks,
  tested migration reversal and checkout races in disposable schemas,
  and verified the Bengaluru checkpoints against an isolated source import.
- Order lifecycle — Codex implemented tracking, cancellation and simulation,
  tested migration preservation and lock races in disposable schemas, and
  observed automatic progression and idempotent cancellation with two
  local Uvicorn workers.
- MCP — Codex checked the versioned SDK documentation, implemented the
  authenticated transport and eight tools, and verified them with the
  official Python client over loopback TCP. Inspector was not run manually.
- Hosting preparation — Codex reviewed deployment docs, added URL settings,
  a hidden-prompt bootstrap, idle polling and public MCP text, and tested a
  production install with the official SDK on loopback. No Neon connection,
  Render deployment or manual Inspector session was performed.
- Genie chat — Codex implemented the bearer-scoped controller, Groq function
  adapter and React client. It checked the official model documentation and
  exercised real local MCP and PostgreSQL with deterministic test planning,
  including a headless Chromium ordering flow against a scratch v1 import.
  The project owner reported the Phase 8 hosted SDK check. Phase 9 did not
  contact Render, Neon or Groq, run Inspector or execute an intents evaluation.
- M6 — Codex inspected the original intents and catalogue, implemented the
  loopback HTTP runner, scoring, redacted reports and automated tests, and
  wrote the architecture guide. The operator later ran the live baseline.
- Phase 10.1 — Codex checked Groq's strict schema documentation, replaced
  planner function generation, added redacted diagnostics and exercised
  mocked provider responses with local tests.
- Phase 11 — The operator supplied the final live results. Codex independently
  recomputed the baseline and final metrics from saved records, documented
  all outcomes, reviewed the submission files and ran local automated
  checks. Codex also prepared an explicit release checklist. No new paid
  run, hosted verification or submission was performed.
