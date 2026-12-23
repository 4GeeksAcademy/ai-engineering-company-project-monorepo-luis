# Nexova Operations API

## Inventory signals for frontend telemetry — stage 3

Configure `INVENTORY_TELEMETRY_CATALOG` as a JSON array at startup. Each entry
identifies an existing asset and office and defines its approved opaque programme
and telemetry category, independently of the legacy inventory category. Stock
minimum and cost-variance percentage are optional and have no inferred defaults.
Example for a synthetic local asset (replace the ID with its actual local ID):

```powershell
$env:INVENTORY_TELEMETRY_CATALOG = '[{"asset_id":1,"office":"Valencia","programme_id":"demo-1","product_category":"training_kit","minimum_stock":5,"variance_threshold_percent":20}]'
```

No configured asset/office means no inventory telemetry for that pair. Existing
orders are not backfilled. Entries can add a verified directory `supplier_id`
and `unit_cost_cents` together; exits can add the controlled `recipient_type`.
Legacy requests and order response bodies remain compatible. The new business
table `assetentrycost` is created at startup without altering the existing order
tables; it stores only confirmed cost history, not telemetry events.

The API attaches allowlisted properties to `X-Inventory-Telemetry` after order
commit, alongside a server-generated `X-Request-ID`. Both headers are exposed
via CORS. Threshold signals require `before >= minimum > after`. Cost variance
must strictly exceed the configured percentage, relative to the most recent
confirmed cost for the same product, supplier and office. Missing or zero
baselines do not produce a variance signal. `PATCH /inventory/products/{id}/stock`
requires authentication and rejects a valid direct-change request with HTTP 409
without writing stock; `quantity` is the signed requested change.
No supplier names or recipient names are included in these signals.

Inventory API writes are serialized within one process for reliable stock
crossings and cost comparisons in local/demo use. Multi-worker ordering,
inventory request idempotency and reliable telemetry delivery are not provided.
The inventory API never forwards telemetry itself; the frontend is the sole
producer. The temporary telemetry receiver remains non-persistent.

## Telemetry capture — stage 1

`POST /telemetry/events` is a temporary, local/demo receiver. It accepts a JSON
object with only `events`, an array of 0–500 events. Empty batches return
`200 {"received": 0}`. Valid batches return `200 {"received": N}`.
The endpoint is intentionally anonymous so events before authentication can be
received without sending credentials. This does not authorize public deployment.

`services/api/telemetry.py` defines `TelemetryEvent`, `TelemetryBatch` and
`TelemetryReceived`. Each event requires exactly the eight approved envelope
fields, a UUID event ID, a timezone-aware ISO timestamp, version `1.0`, and a
nonempty request ID. Unknown fields and event types are rejected.
Property allowlists, required fields, types, enums, numeric/string bounds and
array-item constraints come from the custom registry
[`event-schemas.json`](../../docs/telemetry/event-schemas.json).
Keep that file available at its repository path when running the API.
Office/currency pairs must be Valencia/EUR or Miami/USD.

An invalid event rejects the entire batch with HTTP 422 and only
`{"detail": "Invalid telemetry batch"}`; invalid keys, values and validation
messages are never echoed. The application logger records only batch count
and controlled event types, not event bodies or identifiers. Producers must
still supply only approved opaque identifiers, never personal data: contract
validation is not a general-purpose detector of PII inside string values.

`TELEMETRY_ENDPOINT` is read from the process environment during API startup.
Absent/blank means `None` and does not prevent startup. If configured, it must
be an HTTP(S) URL without credentials, query or fragment; invalid configuration
fails startup naming only the variable. The loaded value is available as
`app.state.telemetry_endpoint`, but this stub never forwards requests.
For local synthetic checks, a nonsecret example in PowerShell is:

```powershell
$env:TELEMETRY_ENDPOINT = "http://127.0.0.1:8000/telemetry/events"
```

Existing JWT startup requirements remain unchanged. No `.env` file is needed
or modified. Telemetry has **no persistence, event-ID deduplication, consumers
or delivery guarantee** in this stage. Repeated IDs are accepted; HTTP 200
confirms contract validation only. Inventory and frontend remain unchanged.

Verification on 2026-11-13: 48 focused telemetry/JWT tests passed, with the
existing Starlette/httpx deprecation warning. The telemetry tests replace
database initialization and use only synthetic events. One pre-existing
missing `DetailErrorResponse` import in the incidents router blocked application
loading; the user authorized restoring that import without other incident changes.

```powershell
uv run --locked --project services\api python -m pytest services\api\tests\test_telemetry_api.py services\api\tests\test_security.py -q
```

No Python lint/typecheck/build command is declared for this API. Frontend,
browser evidence and end-to-end capture belong to the following stages.

## Application Telemetry — Storage (Supabase / PostgreSQL)

`POST /telemetry/events` replaces the temporary stub with persistent atomic bulk
storage in Supabase / PostgreSQL.

### Architecture and Isolation
- **Table:** `telemetry_events` defined in [`services/api/migrations/001_telemetry_events.sql`](migrations/001_telemetry_events.sql).
  Contains exactly 8 columns: `id` (UUID), `timestamp` (timestamptz UTC), `service` (text),
  `event_type` (text), `level` (text: info/warn/error), `value` (numeric or NULL),
  `message` (text or NULL), `tags` (jsonb).
- **Indexes:** B-tree on `timestamp`, B-tree on `event_type`, and GIN on `tags` (`USING gin (tags)`).
- **Inmutability:** Append-only event store. RLS is enabled; no UPDATE or DELETE policies are granted.
- **Engine Isolation:** Telemetry uses an isolated `MetaData` instance in [`services/api/telemetry_storage.py`](telemetry_storage.py)
  completely independent of `SQLModel.metadata`. Telemetry never pollutes inventory/auth tables,
  and local SQLite fallback is strictly prohibited. `SUPABASE_DB_URL` (or PostgreSQL `DATABASE_URL`)
  is required for persistence.

### Batch Processing and Response Contract
- Accepts a JSON object `{ "events": [...] }` (0 to 500 items).
- Each item is validated individually via `TelemetryEvent.model_validate(raw)`.
  Invalid items increment `rejected` and do not cancel the batch.
- Valid items are mapped to database rows and inserted in a single atomic bulk operation
  inside one transaction (`store_telemetry_events`).
- Response format (HTTP 200):
  ```json
  {"received": N, "stored": M, "rejected": R}
  ```
- Empty batch returns `200 {"received": 0, "stored": 0, "rejected": 0}` with zero DB calls.
- If database insertion fails, transaction is rolled back completely and returns HTTP 503.
- Malformed containers (missing `events`, non-array, exceeding 500 items, invalid JSON) return HTTP 422.

### Controlled Mapping and Privacy
- `service`: Fixed constant `"backoffice"` (never arbitrary client input).
- `level`: Deterministic mapping (`error` for failed requests, uncaught errors, login failures, rejected edits;
  `warn` for stock thresholds, cost variance, session expiration, abandoned flows; `info` by default).
- `value`: Unambiguous latency in milliseconds (`duration_ms`) for performance events; `None` for business events.
- `message`: `None` by default to prevent leaking free text or PII.
- `tags`: Validated `properties` adhering to allowlist from [`event-schemas.json`](../../docs/telemetry/event-schemas.json).
- Application logging records only `received`, `stored`, `rejected` and controlled `event_type` names.
  Bodies, tags, headers, event/user IDs, and database credentials are never logged.

### Verification
Execute telemetry tests with:
```powershell
uv run --locked --project services\api python -m pytest services\api\tests\test_telemetry_api.py services\api\tests\test_telemetry_mapping.py services\api\tests\test_telemetry_storage.py services\api\tests\test_security.py -q
```
75 focused telemetry and security tests passed. Frontend remains completely unchanged.

## Application Telemetry — Technical Report (`GET /telemetry/report`)

Provides an operational and technical metrics pipeline in Python/Pandas for engineering analysis (no business/conversion KPIs). `GET /telemetry/report` enqueues the report; the previous synchronous behavior is available at `GET /telemetry/report/sync`.

### Architecture and Pipeline Design
- **Separation of Concerns:** Data aggregation logic is isolated in `services/telemetry/analysis.py`. The asynchronous endpoint validates and enqueues; the worker generates the report.
- **Strict Query Order:**
  `cargar (SQL) -> refinar (Pandas) -> convertir tipos -> agrupar -> agregar -> servir`
- **SQL Push-Down:** Boundary filters (`timestamp >= start_date AND timestamp < end_date` in UTC) and `event_type` filters (`=` or `IN (...)`) are performed strictly in SQL. Only required columns (`timestamp`, `event_type`, `level`, `tags`, `value`) are loaded into memory.
- **Pandas Vectorization:** Aggregations (`groupby`, `size`, `sum`, `mean`) use vectorized operations without procedural loops. Timestamps are converted via `pd.to_datetime(..., utc=True)` before grouping.
- **In-Memory Cache (60s TTL):** The synchronous compatibility endpoint reuses `services/api/response_cache.py` (`TTLResponseCache`). The asynchronous endpoint does not use this process-local cache.
- **Privacy & Safety:** Zero PII, secrets, `userId`, `sessionId`, or raw payloads. Zero division-by-zero errors (handled as `null`). Returns clean JSON-serializable primitives (no `NaN` or `Infinity`).

### Technical Metrics Catalog
1. **`events_per_day`**: Volume of events grouped by UTC date and `event_type` (`count`). Answers what operational signals the system receives and trends over time.
2. **`error_rate_by_type`**: Error occurrences (`level == 'error'` or canonical failure types), total attempts, and ratio (`rate`). Answers error distribution across event types.
3. **`latency_by_route_group`**: Mean API duration in milliseconds (`mean_duration_ms`) grouped by UTC date and `route_group` for `api_latency_recorded` events. Answers performance per service route.
4. **`auth_failure_rate`**: Daily access failure ratio: `login_failed / (login_failed + login_succeeded)`. Query executes via single SQL `IN ('auth_login_failed', 'auth_login_succeeded')`.

### Endpoint Contract
- **Method & Route:** `GET /telemetry/report` returns HTTP `202` with `{"task_id":"..."}`. Poll `GET /tasks/{task_id}` for the result.
- **Query Parameters:**
  - `start_date` (optional): ISO 8601 with timezone (e.g. `2026-11-16T00:00:00Z`).
  - `end_date` (optional): ISO 8601 with timezone.
  - **Defaults:** If omitted, defaults to the last 7 days UTC window ending at `now`.
  - **Validation:** Both dates must be provided for custom ranges; invalid ISO strings, naive datetimes without timezone, or inverted ranges (`start_date >= end_date`) return HTTP 400.
- **Report Format:** Returned in the `result` field when the task succeeds, or directly with HTTP 200 from `GET /telemetry/report/sync`:
  ```json
  {
    "period": {
      "from": "2026-11-16T18:00:00Z",
      "to": "2026-11-23T18:00:00Z"
    },
    "metrics": {
      "events_per_day": [{"date": "2026-11-20", "event_type": "inventory_item_viewed", "count": 12}],
      "error_rate_by_type": [{"event_type": "api_request_failed", "errors": 2, "total": 8, "rate": 0.25}],
      "latency_by_route_group": [{"date": "2026-11-20", "route_group": "inventory_read", "mean_duration_ms": 115.4}],
      "auth_failure_rate": [{"date": "2026-11-20", "failures": 1, "successes": 9, "total": 10, "failure_rate": 0.1}]
    }
  }
  ```

### Verification and Test Suite
Run the full telemetry test suite:
```powershell
uv run --locked --project services\api python -m pytest services\api\tests\test_telemetry_report.py services\api\tests\test_telemetry_api.py services\api\tests\test_telemetry_storage.py services\api\tests\test_telemetry_mapping.py -q
```
84 passing tests covering boundary conditions, midnight crossing, cache hit/miss/expiry, zero-division, and privacy.

For live Supabase verification:
```powershell
uv run --locked --project services\api python -m services.telemetry.verify_report
```
Requires `SUPABASE_DB_URL` configured in `services/api/.env` and at least 20 events in `telemetry_events`.


Centralized FastAPI backend service for Nexova operations and incident analysis.

## Backend serialization audit

The current audit baseline and eight-stage delivery plan are documented in
[docs/serialization-audit.md](../../docs/serialization-audit.md), with
[auditoria-back.md](../../auditoria-back.md) as the contextual assignment guide.
Work stays on `docs/auditoria-back`; each completed stage includes documentation,
relevant verification, one commit and a push.

Stage 1 (2026-11-02) confirmed 32 operations through OpenAPI and source/consumer
inspection. It changes documentation only: implementation and business-response
verification remain pending. Existing JSON dictionaries need explicit field
contracts; the CSV export must retain its real format and receive accurate
OpenAPI documentation. Historical stage descriptions below are not a statement
that the current API lacks authentication.

Stage 2 separates public registration from authenticated user management:
`POST /users` still returns HTTP 201, now with
`{"message": "User registered successfully"}` using `AuthActionResponse`.
It does not echo email, user metadata, contact fields or credentials. Clients
should log in using their registration input and retrieve their own identity
through `/auth/me`, which still includes the caller's email, role and profile.
Registration errors and account/profile creation are unchanged.

Authenticated user list/detail/update responses retain `UserResponse`.
The admin list stays flat; user IDs identify management routes, email identifies
the account, role/activation describe the managed state and `created_at` preserves
the established creation metadata. Self-profile responses retain their explicit
profile ID and related user ID; these are read-only identifiers, not writable
ownership fields. Contact updates preserve omitted versus null semantics.
No permissions, storage or login/password-recovery behavior changes in this stage.

Stage 3 (2026-11-04) adds shared contracts in `response_models.py`:

- `GET /health`: explicit `HealthResponse`, HTTP 200,
  `{"status": "ok", "service": "nexova-api"}`; still public.
- Both `DELETE /users/{user_id}` and
  `DELETE /api/suppliers/{supplier_id}`: explicit `DeletionResponse`, HTTP 200,
  `{"id": <positive integer>, "deleted": true}`. Both fields are required;
  additional fields are forbidden. Existing permissions, deletion semantics
  and errors are unchanged; these endpoints do not switch to HTTP 204.

Stage 3 verification: 28 focused tests passed, including authorization/deletion,
health and the explicit OpenAPI schemas. The API still has 32 operations;
analysis JSON and CSV export remain for stage 4, not part of this delivery.

Stage 4 (2026-11-04) completes the analysis/export success contracts:

- `POST /api/incidents/analyze` retains multipart upload (`file`) and now
  declares `IncidentAnalysisResponse`. Required fields: `total_records`,
  `valid_records`, `invalid_records`, `category_counts`, `status_counts`,
  `invalid_breakdown`, `satisfaction`, `errors_count`. Counts are nonnegative;
  satisfaction contains `scored_tickets`, `total_closed_tickets`,
  `average_score` (null when no scores, otherwise 1-5), and
  `score_distribution` (keys `"1"` through `"5"` in JSON).
  `errors_count` counts rule violations, not invalid rows.
  The response excludes raw rows and `row_errors`; all existing consumer fields
  remain. The aggregate is validated before replacing the latest export result.
- Analysis errors remain JSON: 400 invalid CSV/multipart (including field/message
  validation issues when applicable), 401 authentication, 413 files above 25 MiB,
  500 analysis/internal failure. OpenAPI documents a `4XX` fallback so it does not
  incorrectly infer a 422 validation response; the actual handlers are unchanged.
- `GET /api/incidents/results/export` remains HTTP 200
  `text/csv; charset=utf-8`, attachment `results.csv`, `Cache-Control: no-cache`.
  OpenAPI now documents only `text/csv` for success, with columns `metric,value`;
  authentication/no-result/internal errors are JSON (401/404/500).
  Metrics retain totals, `category_<lowercase category>`,
  `status_<lowercase status>`, `satisfaction_scored_tickets`,
  `satisfaction_total_closed`, `satisfaction_average_score`,
  `satisfaction_score_1` through `satisfaction_score_5`, and
  `invalid_reason_<normalized rule label>`. Average scores use two decimals or
  `N/A`; rule labels are lowercased with spaces/slashes replaced by underscores.

Stage 4 verification: 26 focused HTTP/domain/analyzer tests passed, including
empty datasets, missing scores, multiple errors per row, unchanged fixture
metrics, privacy and real CSV responses through TestClient. All 32 operations
have explicit success documentation: 31 JSON models and one non-JSON CSV
exception. Swagger manual acceptance/full regression remain in stage 8; confirm
the assignment's acceptance of the CSV exception with the instructor.

Stage 5 (2026-11-05) separates incident list rows from detail:

- `GET /api/incidents` returns `IncidentListItem[]`: `id`, `title`,
  `description`, `category`, `origin`, `branch`, `status`, `created_at`.
  **Intentional contract reduction:** `updated_at` is no longer returned by the
  list. The backoffice table does not use it; description and creation date are
  retained because the table does display them. Consumers needing the last
  update time should use `GET /api/incidents/{id}`.
- Creation (201), detail (200) and status updates (200) still return the complete
  `IncidentRecord`, including `updated_at`. The status action retains its
  established resource response even though the current selector only reads
  `status`; this avoids an unnecessary second breaking contract change.
- List and detail share explicit base fields and UTC creation-time normalization;
  the detail model adds the update timestamp. Requests remain distinct from
  responses; IDs/timestamps/internal fields are not writable.
- Summary retains `total`, `by_status`, `by_category`, `by_origin`, `by_branch`,
  including all dimension keys and zero counts on an empty database.
- CRUD OpenAPI now documents actual HTTP 400 validation/filter/transition errors,
  404 where applicable and 500 errors, rather than automatically suggesting 422.
  Existing handlers, public CRUD/summary access, filters and lifecycle are unchanged.

Stage 5 verification: 32 focused CRUD/model/analysis HTTP tests passed. Assertions
cover exact fields and OpenAPI models, smaller list output, all four combined
filters, server-managed input rejection, unchanged detail/update fields,
summary consistency and terminal transitions. No frontend or storage changes;
manual UI/Swagger acceptance and the full suite remain in stage 8.

Stage 6 (2026-11-05) separates supplier card rows from detail:

- `GET /api/suppliers` returns `SupplierListItem[]`: `id`, `name`, `country`,
  `categories`, `monthly_rate`, `currency`, `status`, `contract_renewal_date`,
  `contact_email`, `notes`. **Intentional contract reduction:** `updated_at`
  is omitted only from the list; the backoffice never reads it.
  Contact/notes and renewal date remain because the cards use them.
- Creation, detail, rate and status updates retain `SupplierRecord` with the
  same ten fields plus `updated_at`. Clients needing that timestamp should use
  detail. The timestamp changes on rate update, not on status update.
  PATCH keeps the full resource response for compatibility, even though the
  backoffice discards it and reloads the list.
- `SupplierListItem` reuses the established supplier field validation and adds
  the read-only identifier; `SupplierRecord` adds the UTC timestamp.
  `SupplierCreate` and the rate/status inputs still exclude server-managed fields.
- Router OpenAPI documents existing 401/500 JSON errors and 404 for detail,
  updates and deletion. Existing 422 validation, filters combined with AND,
  authentication and storage semantics are unchanged.

Stage 6 verification: 20 focused API/model/seed tests passed. Exact list/detail
fields, nullable contact data, smaller serialized list output, empty list,
full PATCH confirmations, timestamp semantics, invalid writes, authentication
and deletion remain covered. No frontend or dependency changes; manual
backoffice/Swagger checks and full regression remain in stage 8.

Stage 7 (2026-11-05) verifies all six inventory operations without reducing
their established success contracts:

- Catalog/create/detail retain `AssetRead` (six fields). The catalog and movement
  forms use every field; stock is derived per asset/office and starts at zero.
- Inbound/outbound confirmations retain `AssetEntryRead` / `AssetExitRead`
  (seven/eight fields), including movement/asset IDs, timestamp and authenticated
  author. Full confirmations remain compatible even though the form reloads the
  catalog rather than using the response body.
- History retains flat `OrderItemRead` (twelve fields), not nested ORM objects.
  The backoffice now reads canonical `movement_type`, `asset_name`, `asset_sku`;
  it previously read nonexistent aliases and displayed empty cells. Supplier,
  allocation destination, null consumption destination, date and author remain.
- `user_uuid` is the authenticated numeric user ID encoded as a string, not an
  actual UUID. Clients cannot write it. Movement IDs are scoped by
  `movement_type` because inbound/outbound tables can share an ID.
- OpenAPI documents existing 400 duplicate-SKU/insufficient-stock, 404 missing
  asset, 401 write authentication and 500 errors with `DetailErrorResponse`.
  Existing 422 validation remains. GET routes stay public; POST routes require
  authentication. This audit does not broaden permissions or claim production
  suitability of public history containing author/destination information.

Stage 7 verification: 33 inventory API/schema/service/seed tests and seven
backoffice Node tests passed; the existing client test also checks history
rendering with canonical inbound/allocation/consumption fixtures. No dependency,
database, calculation or query changes. Browser/Swagger acceptance and the full
backend suite remain in stage 8.

Stage 8 (2026-11-05) completes technical verification:

- 244 API tests and 121 subtests pass, with two explicit Windows/environment
  skips; nine analyzer-library tests and seven backoffice tests pass.
  The installed Windows admin CLI was also checked directly on a temporary DB.
- Use `uv run --locked --project services\api python -m pytest services\api\tests -q`
  from the repository root for the whole API suite. Unlike unittest discovery
  alone, this includes the inventory pytest functions and fixtures.
- All 32 operations match OpenAPI/route declarations: 31 JSON models and one
  documented CSV. Six distinct endpoints were exercised through Swagger,
  including registration/login, supplier/history lists and analysis/export.
- Backoffice session integration was corrected with user approval: supplier
  requests and analysis/export reuse the existing authenticated client; CSV is
  returned as a Blob. Backend permissions and response contracts are unchanged.
- Tracker lint/build/TypeScript pass on the hash-matched C: replica; browser
  registration/login/profile and reset-token handling were verified locally.
- CSV instructor acceptance was confirmed by the user. The user will create the
  PR to `main` manually; [final audit and PR link](../../docs/serialization-audit.md#publicacion-y-accion-manual-pendiente)
  record the remaining delivery action. No PR is claimed to exist.

## Endpoints

### 1. `POST /api/incidents/analyze`

- **Method**: `POST`
- **Content-Type**: `multipart/form-data`
- **Body**: File field `file` containing an incidents `.csv` file.
- **Response**: JSON summary with total, valid, invalid records, categories breakdown, status breakdown, and satisfaction score statistics without any customer PII.

### 2. `GET /api/incidents/results/export`

- **Method**: `GET`
- **Response**: `text/csv` attachment `results.csv` containing aggregated metrics for the latest completed analysis (one metric per row). Returns `404` if no analysis has been run yet.

### 3. `GET /health`

- **Method**: `GET`
- **Response**: `{"status": "ok", "service": "nexova-api"}`

### 4. Supplier directory (`/api/suppliers`)

- `POST /api/suppliers`: create a supplier; returns `201` with the TinyDB ID and
	server-generated `updated_at`.
- `GET /api/suppliers`: list suppliers; optional `country` and `category` filters
	can be combined and are applied together (AND).
- `GET /api/suppliers/{id}`: retrieve a supplier; returns `404` when it does not
	exist.
- `PATCH /api/suppliers/{id}/rate`: update a positive `monthly_rate` and refresh
	`updated_at`; returns `404` for an unknown ID.
- `PATCH /api/suppliers/{id}/status`: set `active` or `suspended`; returns `404`
	for an unknown ID.
- `DELETE /api/suppliers/{id}`: remove a supplier; returns `200`, or `404` if it
	does not exist.

Pydantic rejects invalid payloads and filter values with `422`. The client cannot
set the TinyDB ID or `updated_at`; changing status does not change the rate
timestamp.

## Running the API locally

```bash
uvicorn services.api.main:app --reload --port 8000
```

Interactive Swagger API documentation is available at `http://127.0.0.1:8000/docs`.

## Supplier storage and seed

The supplier directory uses TinyDB. Its default JSON database is created at
`services/api/data/suppliers.json`, which is local runtime data and is ignored by Git.
Set `NEXOVA_SUPPLIERS_DB_PATH` to use another database file, for example a temporary
path in tests. Keep this API and its commercial supplier data on the local/demo
environment; the current CORS configuration is not authentication.

Install and run the idempotent seed from this directory:

```bash
cd services/api
uv run seed
```

The command reports inserted and already-existing suppliers. It does not replace
records that match by supplier name and country.

## Local queue infrastructure

The optional `queues` Compose profile starts Redis, a separate Celery worker,
an outbox dispatcher, and Flower. From the monorepo root:

```bash
docker compose --profile queues up -d --build backend redis worker task-dispatcher flower
docker compose exec worker celery -A services.celery_app:app inspect ping
docker compose --profile queues logs -f redis worker task-dispatcher flower
docker compose --profile queues stop backend redis worker task-dispatcher flower
```

Flower is available at `http://127.0.0.1:5555` and Redis at
`127.0.0.1:6379`. Both are intended only for local development and have no
authentication configured; do not expose them externally. The backend uses
`services/api/.env.example`, including its development-only JWT placeholder.
Do not use these example settings in production.

The API, worker, dispatcher, and Flower receive the same `REDIS_URL`, which defaults in
Compose to `redis://redis:6379/0`. Override it through the environment when
needed; never commit production credentials. The worker and Flower wait for
Redis's healthcheck, which indicates broker availability, not application
readiness. Celery uses Redis as both broker and result backend and accepts
JSON only. The worker runs with two processes and emits events for Flower.

#### Supabase PostgreSQL configuration

For a Supabase-backed task registry, copy the root `.env.queues.example` to
`.env.queues` and set `DATABASE_URL` to the server-side PostgreSQL URI. The
Compose configuration uses it for the inventory database and telemetry source,
and as the default `TASK_DATABASE_URL`; set `TASK_DATABASE_URL` separately if
task records should use another database. `SUPABASE_DB_URL` can override the
telemetry source. The root `.env.queues` file is ignored by Git. Never use a
Supabase anon key or put database credentials in frontend configuration.

Use the Supabase PostgreSQL connection details from the dashboard. For these
long-running Docker services, use a direct connection if IPv6 is available, or
the session pooler on port 5432 if it is not. Do not default to transaction
pooling for this persistent worker; use it only after confirming the app and
driver are compatible with its session limitations. See
[Supabase connection options](https://supabase.com/docs/guides/database/connecting-to-postgres).
URL-encode special characters in passwords. Keep the URI server-side and
restrict network access where the hosting platform permits it.

Before migration, back up the target database and check that these four table
names do not already exist with incompatible definitions. Apply
`004_async_tasks.sql`, `005_async_telemetry_reports.sql`, and
`006_async_telemetry_outbox.sql` in that order using the Supabase SQL Editor
or a trusted `psql` session. `001_telemetry_events.sql` is needed only if the
telemetry source database does not already contain `public.telemetry_events`.
Check existing tables in the SQL Editor before applying migrations:

```sql
SELECT table_schema, table_name
FROM information_schema.tables
WHERE table_schema = 'public'
  AND table_name IN (
    'async_tasks',
    'async_task_dead_letters',
    'async_telemetry_reports',
    'async_telemetry_outbox',
    'telemetry_events'
  )
ORDER BY table_name;
```

If any queue table is already present, inspect its columns and constraints
before applying `CREATE TABLE IF NOT EXISTS`; that statement does not upgrade
an existing table to a newer definition.
When `DATABASE_URL` is set, API startup also runs `SQLModel.metadata.create_all`
for inventory tables. Review the existing project schema and back it up before
pointing the API at a database containing other applications' data.
The migrations enable row-level security on queue tables. The server-side
PostgreSQL role must be able to access those tables; keep them unavailable to
anonymous/client roles. Do not expose the database URI to the browser.

For local Docker validation with Supabase PostgreSQL and a local Redis broker:

```powershell
Copy-Item .env.queues.example .env.queues
# Edit .env.queues locally; do not paste or commit its credentials.
docker compose --env-file .env.queues --profile queues up -d --build backend redis worker task-dispatcher flower
docker compose --env-file .env.queues --profile queues exec worker celery -A services.celery_app:app inspect ping
```

Apply the migrations before sending tasks. The Redis broker remains a separate
service; a Supabase database alone does not provide the Redis broker required
by Celery. For production, provide a managed Redis-compatible broker and secure
network access instead of exposing local development ports.

Redis uses append-only persistence in the `redis-data` volume and a 256 MB
`noeviction` limit. At that limit writes can fail; monitor memory and handle
enqueue errors explicitly when endpoints are integrated. Stopping services
does not delete volumes. Persistence does not guarantee that every recent
write survives a host failure. Rebuild worker and Flower after changing
their Python code or dependencies.

The API enqueues telemetry reports asynchronously; the former synchronous
report is available separately at `/telemetry/report/sync`.

### Task storage and retention

The API and worker share `TASK_DATABASE_URL`. Compose defaults to an isolated
SQLite database in the `task-data` volume. Before using task storage locally,
initialize it after starting the worker, including when upgrading an existing
task database to add the outbox table:

```bash
docker compose --profile queues exec worker python -m services.api.task_storage init-sqlite
```

For deployments or workers on different hosts, configure a shared PostgreSQL
`TASK_DATABASE_URL` instead; do not use a local SQLite volume across hosts.
Apply [migration 004](migrations/004_async_tasks.sql),
[migration 005](migrations/005_async_telemetry_reports.sql), and
[migration 006](migrations/006_async_telemetry_outbox.sql) in order to that database
before starting task processing. They enable row-level security: configure an
appropriately privileged service role and policies, and do not grant anonymous
access. Do not commit credentials. SQLite initialization deliberately refuses
to create PostgreSQL tables; migration and access control are operator tasks.

The registry records the task ID, name, visibility and optional owner. Report
date ranges and aggregated results are stored separately in
`async_telemetry_reports`; broker messages and Celery results contain only the
task ID. Public tasks have no owner; private tasks require
an owner. These fields do not themselves authorize access: the task endpoint
only exposes public telemetry reports and returns 404 for private tasks.
The current telemetry report does not require shared upload storage.

Celery result keys expire after 24 hours. Report results are no longer returned
after 24 hours, and the cleanup command removes their stored contents. Terminal registry records and DLQ
entries become eligible for removal 30 days after completion. Until removal,
the registry can distinguish an expired result from an unknown ID; afterward,
the ID is unknown. Unfinished records have no automatic expiry and require
operational monitoring. The caller must pass a sanitized, non-sensitive error
message to `finish_task`; report failures and their DLQ records are also committed
together. Database failures are propagated and logged without claiming that
the DLQ write succeeded.

Run the cleanup command against the same database using an operator-managed
schedule, for example daily:

```bash
docker compose --profile queues exec worker python -m services.api.task_storage purge-expired
```

No scheduler is started by this project. Expired report contents and records
can remain physically stored until the scheduled cleanup succeeds; monitor its
exit status and retry failures.
Stopping services does not remove the task volume.

### Telemetry report worker

The worker reads telemetry from `SUPABASE_DB_URL` or `DATABASE_URL`, independently
of `TASK_DATABASE_URL`. Provide the appropriate PostgreSQL URL to the Compose
environment without committing credentials. SQLite task storage must be
initialized again after this stage to create the new report table.

The API registers the report and its outbox entry in one transaction, then
enqueues `telemetry.generate_report` with the registered UUID as both Celery
task ID and its only argument. After a confirmed publication the outbox entry
is removed. The dispatcher retries entries at least 30 seconds old every
5 seconds, in batches of at most 100. It must remain running with access to
the same task database and Redis; monitor its logs and service availability.
If the API or dispatcher stops after publication but before removing the
entry, a duplicate delivery is possible. The task lease and conditional
completion protect the report result. This mechanism covers entries created
after migration 006; older unfinished tasks require operator investigation.
It does not guarantee recovery of a message that Redis acknowledged and
subsequently lost. The task calls the existing report builder and persists
the aggregated output. The compatibility endpoint retains its cache.

`GET /tasks/{task_id}` returns `task_id`, `status` and `result` (null until
success). Celery `PENDING`, `RECEIVED` and `RETRY` map to `pending`; `STARTED`
maps to `started`; `FAILURE` and `REVOKED` map to `failure`. Persisted terminal
outcomes take precedence over Redis state. Unknown and private task IDs return
404; expired results return 410 for as long as their registry entries remain.
Only public telemetry tasks are exposed; private task authorization is not
implemented. Database or broker failures return 503 without internal errors.
If enqueue returns 503 with a `task_id`, publication is uncertain: Redis may
have received the message despite the error. Keep that ID and do not blindly
resubmit: the dispatcher can publish the same task later when Redis recovers.
An unavailable dispatcher or task database prevents automatic recovery.

An execution has a 70-second soft limit and a 90-second hard limit; PostgreSQL
connections time out after 5 seconds and statements after 60 seconds. Redis
connection and socket timeouts are 5 seconds. Transient
database errors and soft timeouts are retried after 2, 4 and 8 seconds, for at
most four executions. Permanent processing errors fail without those retries.
A task lease and conditional completion prevent duplicate deliveries from
writing the result twice. Late acknowledgement and Redis redelivery allow a
lost worker to be recovered; the 110-second lease and 300-second broker
visibility timeout can delay recovery. If persistence itself is unavailable
after retries, inspect the logged storage failure: a DLQ record is not assured.
In an isolated Docker test, killing the worker during a blocked report led to
successful redelivery of the same task on attempt 2, approximately 317 seconds
after attempt 1 started. This is not a host-failure or Redis durability test.

### Monitoring and recovery

- Open Flower at `http://127.0.0.1:5555` and inspect the Tasks and Workers
  pages. Flower displays Celery events; a failed task there does **not** prove
  that the database DLQ write succeeded. Flower event history is in memory and
  can be lost when Flower restarts. Its API is not enabled for unauthenticated
  use. Do not expose the development instance or its task details publicly.
- Correlate the task ID across API and worker logs:
  `docker compose --profile queues logs --since 15m backend worker task-dispatcher flower`.
  The API logs enqueue or an unconfirmed enqueue. The worker logs `started`,
  `retry`, `success`, `failed`, `dlq`, and `storage_failed` as applicable.
  `attempt_finished` includes the attempt outcome and elapsed seconds;
  attempt 0 means no execution was claimed. A hard-killed worker cannot emit
  its final log. Failure and retry logs include a complete application-defined
  safe message and, where available, the exception type. DLQ logs include the
  same sanitized message stored in the database. Raw external exception text
  is intentionally omitted because it may contain secrets or personal data;
  consequently this does not meet a literal requirement to log that raw text.
- Inspect the most recent DLQ rows in the configured task database:

  ```bash
  docker compose --profile queues exec worker python -c "from sqlalchemy import select; from services.api.task_storage import get_task_engine, dead_letters_table as t; c=get_task_engine().connect(); rows=c.execute(select(t.c.task_id,t.c.attempt_number,t.c.error_message,t.c.failed_at).order_by(t.c.failed_at.desc()).limit(20)); [print(*row) for row in rows]; c.close()"
  ```

  If `storage_failed` appears, check task database availability and permissions;
  the transaction may have rolled back and no DLQ entry is guaranteed.
  Investigate unfinished registry entries separately; they do not expire
  automatically.
- Check Redis with `docker compose --profile queues exec redis redis-cli ping`
  and `docker compose --profile queues exec redis redis-cli INFO memory`.
  Monitor `used_memory` against `maxmemory` and alert before saturation;
  `noeviction` rejects writes at the limit. Investigate memory and retention
  before retrying. Do not flush Redis or delete volumes as a recovery step.
- After restoring a failed dependency, use
  `docker compose --profile queues up -d backend redis worker task-dispatcher flower` and
  `docker compose --profile queues exec worker celery -A services.celery_app:app inspect ping`.
  Inspect logs, task state and the DLQ. Unacknowledged messages may be redelivered
  after the configured visibility timeout; duplicates are possible. A 503
  with an unconfirmed task ID may or may not have been published: do not
  blindly resubmit. Inspect the dispatcher logs for `outbox_recovery_failed`
  or `outbox_cleanup_failed`, and restore the task database and broker.

## AUTH-01: authentication delivery plan

### Stage 1 status and sources

Stage 1 prepares dependencies and documents the implementation contract. **No
authentication endpoints or route restrictions are implemented yet.** The existing
API and backoffice continue to behave as before this stage.

The local requirements are in [autenticacion.md](../../autenticacion.md). On
2026-10-13, they were checked against the complete
[official Spanish assignment](https://github.com/4GeeksAcademy/ai-engineering-syllabus/blob/main/content/projects/ai-eng-user-authentication-api/README.es.md):
no substantive requirement discrepancies were found. The official assignment takes
precedence if it changes or a discrepancy appears. `ingenieria-ia.md` was retired
intentionally, as recorded in the memory bank; do not recreate it for this milestone.

All work extends this service on `feature/auth-api`, based on `main` at `12ef190`.
Each stage includes tests, documentation, one commit and a push; the final delivery
is a pull request to `main`. Pre-existing README formatting changes are not part of
the stage 1 commit.

### Dependencies and reproducible checks

The required packages were added with `uv`, not `pip` or `pipenv`:

```bash
# From the monorepo root; equivalent to uv add from services/api.
uv add --project services/api "python-jose[cryptography]" "libpass[bcrypt]"

# Existing backend suite, using the committed lockfile.
uv run --locked --project services/api python -m unittest discover -s services/api/tests -v

# Local API, from the monorepo root.
uv run --locked --project services/api uvicorn services.api.main:app --reload --port 8000
```

`pyproject.toml` defines dependencies; `uv.lock` fixes their resolved versions.
Keep the compatibility manifest `requirements.txt` consistent with the project
dependencies. `libpass` provides the Python import `from passlib.hash import bcrypt`.
Stage 1 resolved `libpass==1.9.3`, `bcrypt==5.0.0` and `python-jose==3.5.0`.

Stage 1 checks on 2026-10-13: all 24 existing tests passed before and after the
dependency change. A runtime smoke check passed bcrypt hashing, verification of
correct/incorrect passwords and HS256 JWT encode/decode with an expiration claim.
It used disposable in-memory values and printed no passwords, hashes, keys or tokens.
This validates the packages, not a completed authentication implementation.

The suite emits an existing Starlette warning about `httpx` test-client support;
tests still pass. `uv` also reported a cross-filesystem hardlink fallback to copying,
which did not prevent installation. Neither warning is an authentication change.
No Python lint/typecheck/build commands are currently declared for this service.

### Agreed security contract (not yet implemented)

- Public registration always creates `role=user`. Allowed roles are `admin`,
  `manager`, `user`; invalid roles are rejected and registration cannot elevate
  privileges. Only an admin can change roles or account activation state.
- The first admin is provisioned by a safe, explicit, idempotent local command,
  not by a public privileged endpoint or a seeded password. Its packaging must be
  added alongside the existing `seed` entry point when implemented.
- User credentials and profiles remain exclusively in TinyDB, including after
  any future Supabase integration. Contact data belongs only in `Profile`.
- Registration creates the linked profile even when its optional fields are
  absent; deleting a user also deletes its profile. Coordinate failures and test
  compensation, without claiming that TinyDB offers database transactions.
- The TinyDB user `doc_id` is an integer, exposed as `id`; `Profile.user_id` and
  the JWT `id` claim use that same identity. Any future `user_uuid` reference uses
  its decimal string representation, not a new UUID. Prevent ID reuse from
  granting an old token access to a newly created account.
- Separate input/output schemas; reject client-managed fields and never expose
  password hashes. Normalize emails consistently and reject duplicates. Hash
  passwords on creation and update; do not silently truncate bcrypt input.
- Login accepts JSON `email`/`password` and OAuth2 form data with `username=email`
  and `password`, using the same credential verification. Swagger `Authorize`
  must work with `OAuth2PasswordBearer` pointing to `/auth/login`.
- JWT authentication is stateless: no cookies, sessions or refresh-token workflow.
  Decode only the configured algorithm (HS256) and check expiration; retrieve the
  current user, active state and permissions from TinyDB on every protected request.
- Missing, malformed, expired or invalid credentials return `401` with a Bearer
  challenge; a valid user without authorization receives `403`. Invalid payloads
  return `422`, duplicate emails `409`, and authorized missing resources `404`.
- Suppliers and the latest incident result remain shared operational resources
  for authenticated users. The incident result is currently global and in memory;
  this milestone does not introduce per-user ownership or durable result storage.
- This remains a local/demo service. TinyDB concurrency/transaction limitations
  must be documented; multi-worker production deployment is outside this scope.

### Planned environment configuration

These names are reserved for stages 2 and 3; **stage 1 does not read them**.

| Variable | Planned purpose |
| --- | --- |
| `NEXOVA_AUTH_DB_PATH` | Optional separate TinyDB path; default `services/api/data/auth.json`. Tests use temporary databases. |
| `JWT_SECRET_KEY` | Required signing key from the runtime environment; no hardcoded or repository-stored default. |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | Required positive finite access-token lifetime from the runtime environment. |

The existing `.gitignore` excludes `/services/api/data/`, including the planned
authentication database. Any custom path must remain outside tracked source files.
Do not commit secrets, tokens, credential databases or real personal data. No
existing `.env` file was read or modified for this stage; file-based secret setup
requires explicit approval under the repository rules.

### Planned endpoint access matrix

The first nine operations below are new and will be implemented in stages 3 and 4.
The following eight already exist and remain unauthenticated until stage 5.

| Method | Route | Target access |
| --- | --- | --- |
| POST | `/users` | Public registration; role `user` only. |
| GET | `/users` | Admin only; never return hashes. |
| GET | `/users/{id}` | Owner or admin. |
| PUT | `/users/{id}` | Owner or admin; role/activation changes admin only. |
| DELETE | `/users/{id}` | Owner or admin; delete the linked profile. |
| POST | `/auth/login` | Public credential verification. |
| GET | `/auth/me` | Current authenticated user's email, role and profile. |
| GET | `/profiles/me` | Current authenticated user's profile. |
| PUT | `/profiles/me` | Current authenticated user's profile only. |
| POST | `/api/suppliers` | Authenticated user. |
| GET | `/api/suppliers` | Authenticated user. |
| GET | `/api/suppliers/{id}` | Authenticated user. |
| PATCH | `/api/suppliers/{id}/rate` | Authenticated user. |
| PATCH | `/api/suppliers/{id}/status` | Authenticated user. |
| DELETE | `/api/suppliers/{id}` | Authenticated user. |
| POST | `/api/incidents/analyze` | Authenticated user. |
| GET | `/api/incidents/results/export` | Authenticated user. |

`/health`, `/docs` and `/openapi.json` stay public for local verification. The
`manager` role does not inherit admin permissions. No additional operational
role matrix or private-resource model is introduced.

### Staged implementation and acceptance

| Stage | Deliverable | Acceptance before commit/push |
| --- | --- | --- |
| 1 | Audit, dependencies, access matrix and persistent plan. | Official requirements checked; package smoke check and existing backend suite pass. |
| 2 | TinyDB user/profile models and services, bcrypt, uniqueness and coordinated lifecycle. No new HTTP endpoints yet. | Isolated service/model tests: allowed/default roles, hashes, profile relation, duplicates, update/delete and failure compensation. |
| 3 | Environment configuration, JWT, `get_current_user`, `/auth/login`, `/auth/me` and local admin provisioning. | JSON/form login, valid/invalid/expired tokens, missing/invalid configuration, inactive/deleted users and safe admin provisioning tests. |
| 4 | `/users` CRUD and `/profiles/me`, protected as soon as registered. | Real-token HTTP tests for owner/admin/manager, `401` vs `403`, privilege escalation rejection, credential updates and profile cascade. |
| 5 | Protect the eight existing operational endpoints; adapt regression fixtures to real login/Bearer tokens. | Each operation rejects missing/invalid tokens and retains its original functional behavior with a valid token. |
| 6 | Full acceptance, manual Swagger flow, redacted evidence and PR to `main`. | Complete suite and requirement-to-test matrix; manual registration/login/Authorize/protected-route flow; secret/data review. |

Before every commit, run focused checks for the touched behavior and the complete
backend suite. Update this README and `memory-bank/progress.md`; update
`memory-bank/techContext.md` when configuration or architecture changes. Record
actual commands/results, limitations and the next stage, not presumed successes.
Review the diff and stage only authorized files/hunks; never include unrelated
work. Publish one descriptive commit per stage without force-pushing and report
its hash and validation results. Do not advance after a failed check or push.

Stage 5 will intentionally make current backoffice requests without a Bearer token
fail. Frontend authentication integration is a separate follow-up, as allowed by
the assignment. This milestone does not change the tracker, add Supabase, deploy
the service, use real candidate data or introduce MFA/password recovery.

## AUTH-01 stage 2: internal users and profiles

Stage 2 implements the internal TinyDB service only. Login, JWT, HTTP user/profile
routes, admin provisioning and authorization are still pending. Nothing in
`main.py` or the existing routers changed; the backoffice is unaffected so far.

### Modules and internal operations

- `auth_models.py`: `UserRole`, `UserCreate`, `UserUpdate`, `UserResponse`,
  `UserRecord`, `ProfileUpdate` and `ProfileResponse`. Server-managed fields are
  forbidden on input; credential updates reject explicit nulls. Contact fields
  belong only to the profile, and contact updates can clear fields with null.
- `passwords.py`: `hash_password` and `verify_password`, using libpass bcrypt.
  New passwords require at least 8 characters and at most 72 UTF-8 bytes, without
  null bytes. Overlong inputs are rejected, never silently truncated.
- `auth_storage.py`: `get_auth_database_path` and `open_auth_database`, using
  `NEXOVA_AUTH_DB_PATH` or the ignored local `services/api/data/auth.json`.
- `user_service.py`: `create_user`, `get_user_by_id`, `get_user_by_email`,
  `list_users`, `update_user`, `delete_user`, `get_profile_by_user_id` and
  `update_profile`. Registration creates a `user` account and exactly one profile,
  including when contact fields are absent. Deletion removes both together.

Emails are validated, trimmed and lowercased consistently before registration,
lookup and update. Role validation accepts only `admin`, `manager` and `user`;
the registration service separately rejects the two privileged roles. UTC
timestamps and the active state are generated by the service, not registration.

Password inputs and stored hashes use `SecretStr`, are hidden from representations
and excluded from model serialization. A `UserRecord` exposes its hash only through
the internal attribute needed for password verification; response data and the
serialization schema omit it. The persisted users table contains only email,
hash, active state, role and timestamp; TinyDB's document key is the user ID.

Domain exceptions are `DuplicateEmailError`, `UserNotFoundError`,
`ProfileNotFoundError` and `RegistrationRoleError`. Missing email lookup returns
`None`. They do not contain passwords/hashes or implement HTTP responses yet.
HTTP mapping and owner/admin checks will be added in later stages. In particular,
`update_user` is an internal privileged operation: callers must enforce permission
checks before exposing role or active-state changes over HTTP.

### Coordinated storage and limitations

Every operation loads the TinyDB snapshot into `MemoryStorage` under a shared
in-process lock. Changes are committed only after the whole operation succeeds,
through a flushed temporary file and `os.replace` in the same directory. Exceptions
before replacement leave the persisted snapshot unchanged; temporary files are
removed on ordinary failure. Reads and empty updates do not rewrite existing data.
Successful commits use a temporary file with owner-only permissions.

This coordinates user/profile creation, deletion, duplicate checks and IDs within
one process. `auth_metadata` is a third TinyDB table containing only persistent ID
high-water counters; it prevents ID reuse after deletion and reopening the database.
It contains no extra user/contact data and does not move identity to another store.

This is not a multi-process transaction system: use one API worker, and do not
mutate the same database concurrently through an external admin/seed process.
File replacement does not guarantee recovery from all operating-system failures
or power loss; a killed process may leave an unused temporary file. Restoring or
resetting the database can invalidate the ID history and must be accompanied by
invalidating old signing keys/tokens once JWT is introduced. Production deployment
and cross-process locking remain outside this local/demo milestone.

### Stage 2 verification

Run from the monorepo root:

```bash
uv run --locked --project services/api python -m unittest discover -s services/api/tests -p test_auth_models.py -v
uv run --locked --project services/api python -m unittest discover -s services/api/tests -p test_user_service.py -v
uv run --locked --project services/api python -m unittest discover -s services/api/tests -v
```

On 2026-10-13, all 10 model/password tests, 17 service/storage tests and 51 total
backend tests passed. Coverage includes role/default validation, forbidden fields,
UTF-8 password limits, hidden hashes, profile linkage, normalized duplicate emails,
credential updates, cascade deletion, non-reused IDs, concurrent duplicate creation,
missing records and injected profile/file-commit failures. All credential data is
synthetic and databases are temporary; no real auth database or `.env` was used.

Next: stage 3 introduces environment-based JWT configuration, login in both formats,
`get_current_user`, `/auth/me` and the safe local admin command.

## AUTH-01 stage 3: JWT, login and offline admin provisioning

### Current behavior

- `POST /auth/login` verifies credentials and returns `access_token` and
  `token_type=bearer`. It accepts JSON `email`/`password` or
  `application/x-www-form-urlencoded` with `username=email` and `password`.
  The optional OAuth2 `grant_type`, if supplied, must be `password`.
- `GET /auth/me` requires a valid Bearer token and returns the current user's
  email, role and linked profile. It never returns a password or hash.
- `get_current_user` is reusable by the next stages. It validates HS256 signature,
  required expiration and a positive integer TinyDB `id`; an optional `sub` must
  match that ID. It then reads the existing active user and current role from
  TinyDB. Roles/passwords/contact data are not copied into issued tokens.
- Invalid/missing credentials, token failures and deleted/inactive accounts return
  generic `401` errors with `WWW-Authenticate: Bearer`. Invalid login payloads
  return a generic `422` without echoing input; unsupported content types return
  `415`. Unknown-user login still performs a dummy bcrypt verification.
- OAuth2 password flow and both request formats are documented in OpenAPI;
  Swagger `Authorize` uses the same `/auth/login` endpoint, with email as username.

The routes for registration, user CRUD and `/profiles/me` are **not implemented
yet**. Stage 3 tests create synthetic accounts through the internal service.
Do not mistake login alone for complete API protection: suppliers and incidents
remain public until stage 5. Their existing behavior and the frontend are unchanged,
provided the backend is started with its new required configuration.

### Required runtime configuration

The FastAPI lifespan validates configuration before startup succeeds:

| Variable | Stage 3 validation |
| --- | --- |
| `JWT_SECRET_KEY` | Required, nonblank, at least 32 UTF-8 bytes. Supply a high-entropy signing key, not a memorable password. No secret default. |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | Required positive integer; must yield a representable finite expiration. |
| `NEXOVA_AUTH_DB_PATH` | Optional; same separate TinyDB path introduced in stage 2. |

HS256 is fixed in code; a token header cannot choose the verification algorithm.
Settings are loaded once at startup and changes require restarting the API. Startup
errors name the invalid variable without printing its value. Tests calling auth
must run `TestClient` as a context manager so the lifespan initializes settings.

For a disposable local/demo session, from the repository root and with shell
tracing disabled, generate the key into the environment without displaying it:

```bash
export JWT_SECRET_KEY="$(uv run --locked --project services/api python -c 'import secrets; print(secrets.token_urlsafe(48))')"
export ACCESS_TOKEN_EXPIRE_MINUTES=15
uv run --locked --project services/api uvicorn services.api.main:app --reload --port 8000
```

These commands do not write a `.env` file or version a secret. Regenerating the key
invalidates previously signed tokens. Keep the same environment when restarting if
tokens must remain valid until expiration. No real secret/configuration file was
read, created or modified during this stage; all verification used temporary values.

This is JWT stateless authentication, without cookies, sessions or refresh tokens.
Password changes alone do not revoke previously issued tokens immediately; account
deactivation/deletion is checked on each request and expiration remains mandatory.

### First admin: explicit offline promotion

The installed `promote-admin` command promotes an **existing active user** to
admin. It never registers a user, accepts a password, seeds privileged credentials
or exposes an HTTP bootstrap endpoint. Stop the API before running it: TinyDB's
in-process lock cannot coordinate simultaneous writes by this separate process.

From the repository root, use an existing authorized database and replace the
example ID with the actual TinyDB ID of the intended user:

```bash
uv run --locked --project services/api promote-admin --database services/api/data/auth.json --user-id 1 --confirm
```

Both database path and positive user ID are mandatory; `--confirm` is required.
The explicit path overrides `NEXOVA_AUTH_DB_PATH` only for the command and then
restores it. Missing databases/users, inactive users and I/O failures exit nonzero;
missing arguments exit with usage code 2. Promotion is idempotent and preserves
the password hash and linked profile. Output contains no email, password or hash.
Permission to execute this command comes from authorized local filesystem access,
not from an unauthenticated API request. Real-data mutations require separate
authorization under the repository rules; stage 3 ran it only against test data.

`pyproject.toml` registers `promote-admin = "bootstrap_admin:main"` and packages
the local command module alongside `seed`. Tests verify that the installed command
also runs outside the repository working directory in this editable monorepo setup.
This does not package the entire monorepo as a standalone production distribution.

### Stage 3 verification and next step

Run from the repository root:

```bash
uv run --locked --project services/api python -m unittest discover -s services/api/tests -p test_security.py
uv run --locked --project services/api python -m unittest discover -s services/api/tests -p test_auth_api.py
uv run --locked --project services/api python -m unittest discover -s services/api/tests -p test_bootstrap_admin.py
uv run --locked --project services/api python -m unittest discover -s services/api/tests
uv lock --check --project services/api
```

On 2026-10-13: 9 security tests, 13 HTTP/startup tests, 7 admin-command tests and
all 80 backend tests passed. The 51 previous tests remain green. Checks cover
missing/invalid configuration, expiration, wrong signature/algorithm, malformed
claims, active/deleted users, current role changes, both login formats, generic
errors, safe response/OpenAPI schemas, installed CLI and idempotent promotion.
Password verification also safely rejects unencodable Unicode input.

One HTTP test starts a real Uvicorn subprocess on an ephemeral local port, checks
`/health`, `/docs`, unauthenticated `/auth/me`, JSON login and authenticated
`/auth/me`, then stops the process. All databases/keys/accounts are temporary and
synthetic; neither credentials nor tokens are printed. Manual browser verification
of the complete registration/Swagger flow was scheduled for stage 6 after the
registration endpoints existed; that acceptance is recorded below. No persistent
development server was left running.

Lockfile verification and diagnostics passed; there are no new dependencies or
changes to `uv.lock`. The existing Starlette/httpx warning and uv hardlink fallback
remain nonblocking. Pre-existing README formatting edits stay outside this commit.

Stage 4 subsequently published `/users` and `/profiles/me` with owner/admin
authorization and privilege checks before invoking the internal services.

## AUTH-01 stage 4: protected user and profile endpoints

### Endpoint behavior

- `POST /users` is public and creates a default `user` plus its linked profile.
  Optional `name`, `phone` and `address` initialize `Profile`. The public
  registration schema does not accept `role`, `id`, `is_active`,
  `hashed_password`, `created_at` or `user_id`; invalid/extra fields return a
  generic `422` without echoing credentials. Duplicate normalized emails return
  `409`.
- `GET /users` requires an active admin. It returns credential-safe user
  responses and never includes hashes.
- `GET /users/{user_id}`, `PUT /users/{user_id}` and
  `DELETE /users/{user_id}` require an active owner or admin. A non-admin
  accessing another ID gets `403` before existence is checked, preventing ID
  enumeration; an authorized missing target gets `404`.
- Owners can update their own email/password. Only admins can include `role` or
  `is_active` in `PUT`, including setting the same value. The `manager` role
  receives no admin privileges. Duplicate email updates return `409`; missing
  authorized users return `404`. Passwords are re-hashed by the internal service.
- `GET /profiles/me` and `PUT /profiles/me` require authentication and always use
  the current token's user ID. There is no profile-by-ID route, even for admins.
  The request accepts only `name`, `phone` and `address`; explicit null clears a
  field, omitted fields remain unchanged, and contact details never enter `User`.
- User deletion removes the linked profile. `/auth/me` continues to include that
  user's linked profile. All user/profile routes return `401` with a Bearer
  challenge for absent or invalid tokens; valid authentication without permission
  returns `403`.

All reads of users/profiles use `UserResponse`/`ProfileResponse`; the internal
`UserRecord` hash is excluded by the response schemas. The app sanitizes request
validation responses on `/users` so Pydantic errors cannot echo submitted
passwords. Other existing API validation behavior is unchanged.

### OpenAPI and local verification

`/docs` exposes public registration and login separately from Bearer-protected
user/profile operations. A disposable local API requires the stage 3 environment
variables and can be run from the repository root as follows:

```bash
uv run --locked --project services/api python -m unittest discover -s services/api/tests -p test_users_api.py -v
uv run --locked --project services/api python -m unittest discover -s services/api/tests
```

The test fixture registers synthetic accounts through the real HTTP endpoint,
obtains tokens through the real JSON login, and promotes synthetic manager/admin
accounts only through the internal service. It covers missing-token `401`, owner
and manager `403`, authorized admin behavior, `404`/`409`/sanitized `422`, public
role-escalation rejection, owner email/password changes, admin-only activation and
role changes, self-profile isolation, cascade deletion, OpenAPI and absence of
hashes/passwords in responses. No real credentials, personal data or auth database
were used.

On 2026-10-14, all 16 focused user/profile HTTP tests and all 96 backend tests
passed, including the 80 tests from stages 1–3 and the unchanged incident/supplier
regression tests. The existing Starlette `httpx` deprecation warning remains
non-blocking. Changes to README formatting that predated this stage were preserved
outside the commit.

### Current boundary and next stage

Stages 1–5 implement authentication for `/users`, `/auth`, `/profiles` and the
eight pre-existing operational routes. Frontend token integration and the manual
end-to-end Swagger acceptance flow remain for stage 6.

## AUTH-01 stage 5: protect operational endpoints

All six supplier operations and both incident operations require a valid Bearer
token through router-level `get_current_user` dependencies:

| Method | Route | Access |
| --- | --- | --- |
| POST | `/api/suppliers` | Active authenticated user. |
| GET | `/api/suppliers` | Active authenticated user. |
| GET | `/api/suppliers/{supplier_id}` | Active authenticated user. |
| PATCH | `/api/suppliers/{supplier_id}/rate` | Active authenticated user. |
| PATCH | `/api/suppliers/{supplier_id}/status` | Active authenticated user. |
| DELETE | `/api/suppliers/{supplier_id}` | Active authenticated user. |
| POST | `/api/incidents/analyze` | Active authenticated user. |
| GET | `/api/incidents/results/export` | Active authenticated user. |

The dependency runs before the existing operation. Missing, malformed, expired,
invalidly signed, deleted-user or inactive-user credentials return `401` with a
`WWW-Authenticate: Bearer` challenge. No new owner or role matrix is applied:
the supplier directory and the latest incident analysis remain shared among
authenticated users. The analysis result is still global and in memory. `/health`,
`/docs` and `/openapi.json` remain public.

Valid-token requests retain the existing contracts: supplier create remains `201`,
filters still combine with AND, missing suppliers still return `404`, updates retain
their timestamp behavior, and incident CSV validation, aggregation and export are
unchanged. No response, storage schema, or frontend behavior changed beyond the
required authentication header.

### Stage 5 regression checks

Run from the repository root:

```bash
uv run --locked --project services/api python -m unittest discover -s services/api/tests -p test_suppliers_api.py
uv run --locked --project services/api python -m unittest discover -s services/api/tests -p test_api.py
uv run --locked --project services/api python -m unittest discover -s services/api/tests
```

The existing supplier and incident HTTP tests now register synthetic users and
obtain tokens through `/auth/login` before exercising each original behavior. Added
route matrices check that all six supplier operations and both incident operations
reject absent and malformed tokens with `401`; OpenAPI also marks each operation as
Bearer-protected. Public health behavior is asserted unchanged. Tests use temporary
TinyDB files and disposable environment keys; no real credentials or candidate data
were introduced.

On 2026-10-14, the supplier slice passed 11 tests, the incident slice passed 8
tests, and the full backend suite passed 100 tests. A nested `TestClient` test setup
initially exposed that the app lifespan deleted shared `jwt_settings` twice; the
lifespan now restores the prior app state on exit. The focused suites pass after
that correction. Existing supplier response/filter/timestamp behavior and incident
CSV behavior remain covered by valid-token requests.

The test editor may report unresolved FastAPI imports if it selects the global
Python interpreter. The service dependencies are installed in `services/api/.venv`;
run the documented `uv` commands or select that interpreter for editor diagnostics.

Stage 6 completed the final `/docs` acceptance flow, requirement matrix and PR
description. Frontend token integration remains a separate follow-up.

## AUTH-01 stage 6: acceptance and delivery

### Final acceptance

The final live HTTP flow was exercised against a real Uvicorn subprocess on an
ephemeral local port. The signing key, access-token lifetime, auth/supplier TinyDB
paths, account and request data were generated for this run only and removed when
the process exited. No `.env` file, production service or real candidate data was
used.

The flow verified:

- `/docs`, `/openapi.json` and `/health` respond; OpenAPI marks all six supplier
  and both incident operations as Bearer-protected.
- Public `POST /users` creates the default `user` and linked profile without
  returning a hash/password; attempting public `role=admin` returns sanitized
  `422`.
- JSON login and OAuth2 form login work. `/auth/me` and `/profiles/me` return the
  authenticated user's account/profile; invalid or expired token returns `401`,
  and a non-admin cannot list users (`403`).
- Missing-token calls to protected supplier create/list and incident analysis/export
  return `401`. With a valid Bearer token, supplier create/list/read/rate/status/
  delete preserve their existing HTTP contracts and incident analysis/export
  succeed on one fully synthetic CSV row.
- The exported analysis contains no synthetic email. The auth database contains a
  bcrypt hash and not the submitted password; API responses contain neither hash
  nor password.

The complete automated acceptance/regression suite remains:

```bash
uv run --locked --project services/api python -m unittest discover -s services/api/tests
uv lock --check --project services/api
git diff --check
```

On 2026-10-14, all 100 backend tests passed, including the six supplier operations,
two incident operations, ownership/role checks, JWT failure cases, and existing
functional regressions. The live Uvicorn flow above also passed. `uv lock --check`
and `git diff --check` passed. Pylance diagnostics may still show unresolved FastAPI
imports because the editor's selected global interpreter is `/usr/local/python/3.12.1`;
the service `.venv` has FastAPI/Uvicorn and all `uv run` checks pass. No global editor
setting was changed. The existing Starlette/httpx deprecation warning is non-blocking.

### Protected-route matrix

| Area           | Public                               | Protected                                                                                          |
| -------------- | ------------------------------------ | -------------------------------------------------------------------------------------------------- |
| Users          | `POST /users` registration only.     | `GET /users` admin; `GET/PUT/DELETE /users/{user_id}` owner/admin; role/status changes admin only. |
| Authentication | `POST /auth/login`.                  | `GET /auth/me`.                                                                                    |
| Profiles       | None.                                | `GET/PUT /profiles/me`, current owner only.                                                        |
| Suppliers      | None.                                | All six operations under `/api/suppliers`.                                                         |
| Incidents      | None.                                | `POST /api/incidents/analyze` and `GET /api/incidents/results/export`.                             |
| Health/docs    | `/health`, `/docs`, `/openapi.json`. | None.                                                                                              |

### Pull request

The feature is delivered from `feature/auth-api` to `main`. The PR description
summarizes the protected routes, user/profile ownership rules, TinyDB-only identity
storage, environment-based JWT configuration, and the automated/live verification
above. The backoffice has not been updated to send Bearer tokens; that frontend
integration remains a separate follow-up. Its requests to the now-protected
operational routes will receive `401` until integrated.

## AUTH-03: password recovery plan

Stage 1 documented the contract, stage 2 added the internal token/password domain,
and stage 3 now exposes the three AUTH-03 endpoints and a configurable Resend
client. **Frontend recovery pages and real email receipt are not verified yet**;
stage 3 tests use synthetic configuration and injected transports only.
The [requirements and seven-stage board](../../restablecimiento-contrasena.md#plan-de-trabajo-por-etapas)
track evidence, review, commit and push separately. Work continues on the existing
`feature/password-reset`; every commit and push requires the user's approval.

### Integration and endpoints

AUTH-02 already integrates Nexova login, registration and profiles in
`uis/talent-pipeline-tracker`. Extend its `lib/nexova-api.ts` client and
`NEXT_PUBLIC_NEXOVA_API_URL`; do not send authentication requests to the external
candidate API configured by `NEXT_PUBLIC_API_URL`. The public website and the
static backoffice are outside this milestone.

| Method | Route | Access and behavior |
| --- | --- | --- |
| POST | `/auth/forgot-password` | Public; `{ email }`; identical `200` body for valid existing/unknown emails when accepted. No account-existence disclosure. |
| POST | `/auth/reset-password` | Public; `{ token, new_password }`; invalid, missing, expired or consumed token returns generic `400`. |
| POST | `/auth/change-password` | Bearer required; `{ current_password, new_password }`; wrong current password returns `400`, missing/invalid session `401`. No caller-supplied user ID. |

Malformed email or password-policy failures use sanitized validation errors,
without echoing input. Preserve bcrypt's minimum 8 characters, maximum 72 UTF-8
bytes, and rejection of null bytes. New auth payloads must not leak credentials
through FastAPI/Pydantic validation responses, logs or exception details.

### Reset-token storage

Use an opaque token generated with `secrets.token_urlsafe(32)` and persist only
its SHA-256 digest, user association and minimal expiration/consumption state.
Use secure comparison and a 30-minute default lifetime, bounded to 15-60 minutes.
Reset tokens cannot authorize protected routes; access JWTs cannot reset passwords.

Issuing another token invalidates previous links for that user. Validate and
consume the token, update the password hash and invalidate pending resets within
one `open_auth_database` snapshot, not separate service commits. Concurrent use
must yield exactly one success; persistence failure must leave the password and
token unchanged. Invalidate outstanding resets on existing password/email changes,
deactivation and deletion too. Clean up expired records without unbounded growth.
Reuse the existing single-process lock; multi-worker guarantees remain out of scope.
Previously issued access JWTs retain their existing expiration behavior: this work
does not introduce server-side session revocation or refresh tokens.

### Resend configuration

Stage 3 reads these settings for each forgot-password request, before accepting
background work. No automatic `.env` loader is introduced. Missing or invalid
configuration returns the same generic `503` for every account; it does not prevent
JWT startup or affect login/reset/change. Existing required `JWT_SECRET_KEY` and
`ACCESS_TOKEN_EXPIRE_MINUTES` remain unchanged. Production credentials have not been
configured or tested during this implementation.

| Variable | Purpose and validation |
| --- | --- |
| `RESEND_API_KEY` | Required backend-only secret, nonblank printable ASCII without spaces. Never expose through `NEXT_PUBLIC_*`, responses, logs or committed files. |
| `RESEND_FROM_EMAIL` | Required plain email address (no display name), authorized by Resend. Verify current onboarding/domain and recipient restrictions before a real test. |
| `NEXOVA_FRONTEND_URL` | Required trusted origin used to construct `/reset-password?token=...`, never a caller-controlled Host. HTTPS required except HTTP localhost/127.0.0.1/[::1]; reject credentials, paths, query strings, fragments and port zero. |
| `PASSWORD_RESET_EXPIRE_MINUTES` | Optional integer, default `30`, constrained to `15` through `60`. |

Use runtime environment variables. Reading or modifying `.env*`, configuring real
credentials and connecting Resend require separate authorization. Check Git ignore
coverage before any approved file-based setup. Stage 1 neither creates nor reads an
environment file. Real email acceptance requires an authorized sender and test
inbox; no real candidate data may be used.

Stage 1 added root Git ignore rules for `.env` and `.env.*`, allowing
`.env.example` templates. `git check-ignore --no-index --verbose` verified the
API environment paths and its template exception without opening or creating them.
Nested application rules can be stricter; verify the exact path before any approved
template or credential setup.

### Accepted local/demo delivery policy

Perform account lookup, token issuance and Resend delivery in a background task,
outside the public response path. An identical `200` means the request was accepted,
not that email delivery succeeded. Do not hold the TinyDB lock across a network call.
Use bounded provider timeouts and sanitized operational failures; never log a reset
URL, token, API key, password, provider payload or recipient address.

Check local configuration and task acceptance consistently regardless of the email.
A failure before acceptance is a generic operational error, not a false success;
malformed email remains a generic validation error. A later provider failure must
not become an account-existence signal. The UI must distinguish a network or
acceptance error from a successfully accepted request without claiming delivery.
This agreed scope has no durable queue or guaranteed retries: a restart can lose
pending work and require another request. Real email receipt remains mandatory for
final acceptance; mocked delivery cannot satisfy it.

### Stage checks

From the monorepo root, establish the backend baseline:

```bash
uv run --locked --project services/api python -m unittest discover -s services/api/tests
git diff --check
```

From `uis/talent-pipeline-tracker`, establish the frontend baseline:

```bash
npm run lint
npm run build
```

Future backend tests use temporary databases, synthetic users, controlled clocks
and injected email transports. Cover expiration, one-time/concurrent consumption,
persistence failures, indistinguishable public responses, provider failures,
cross-use of JWT/reset tokens, validation secrecy and existing endpoint regressions.
Run focused tests before the full suite; check the uv lockfile if dependencies change.
No Python lint/typecheck/build or frontend test script is currently declared.
Final acceptance additionally requires a browser flow and real Resend receipt,
with sanitized evidence and no tokens in URLs captured by logs, screenshots or traces.

Stage 1 baseline on 2026-10-18: all **100 backend tests**, tracker lint and
production build passed. The existing Starlette/httpx deprecation and Next.js
multiple-lockfile/root-inference warnings remain nonblocking. The build loaded its
existing local environment automatically; no environment file content was inspected,
changed or printed. Document diff formatting passed; new local link destinations
exist. An older AUTH-01 link to the deleted `autenticacion.md` remains historical
and outside this change. These checks establish the starting point, not AUTH-03
acceptance. Stage 1 was approved and published as `0ac5d4f`; its push and clean,
synchronized branch were verified before starting stage 2.

## AUTH-03 stage 2: internal password lifecycle

### Internal functions, not HTTP endpoints

`password_reset_service.py` adds:

- `issue_password_reset_token(email, lifetime_minutes=30)`: normalizes the email,
  returns `None` for an unknown/inactive account, otherwise returns a `SecretStr`
  holding a fresh opaque token. Lifetime must be an actual integer from 15 to 60.
  Environment parsing and provider settings remain for stage 3.
- `reset_password(token, new_password)`: validates the token format, compares its
  SHA-256 digest with `hmac.compare_digest`, and checks expiration and the live
  active account before hashing the new password. Invalid/expired/consumed tokens
  or missing/inactive users raise the same `InvalidPasswordResetTokenError`.
- `change_password(user_id, current_password, new_password)`: verifies the current
  password under the storage lock before hashing/updating. A mismatch raises
  `CurrentPasswordMismatchError`; missing/inactive users raise `UserNotFoundError`.
  The future router must derive the ID from `get_current_user`, not request input.

The two mutators return no credential data. Invalid new passwords reuse the
existing policy and leave both the previous password and reset token unchanged.
At the stage 2 checkpoint no router imported these functions. Stage 3 now wires
them as described below; access JWT revocation remains outside this milestone.

### Persistence and coordinated invalidation

`PasswordResetRecord` requires a positive integer user ID and timezone-aware
expiration normalized to UTC. Its digest is `SecretStr`, excluded from repr and
normal serialization; only the storage path explicitly persists it.
The optional `password_reset_tokens` table in the existing auth TinyDB contains
`user_id`, `token_digest` and `expires_at`. It stores neither raw tokens nor email
messages/passwords. The user ID is also its document key, limiting pending records
to one per user. New issuance replaces the old link and removes expired records.

Validation, bcrypt hashing, password update and token removal share a single
`open_auth_database` context. A consumed token is removed, so repeat or concurrent
consumption cannot succeed. Disk failure leaves the previous snapshot unchanged,
including its unused token. The existing `update_user` invalidates pending resets
on password/email submissions or deactivation; `delete_user` removes them alongside
the user/profile. Profile-only and role-only updates preserve them, and other users
are unaffected. This remains single-process/single-worker coordination, not a
multi-process database transaction or a durable delivery queue.

### Stage 2 checks

From the monorepo root:

```bash
uv run --locked --project services/api python -m unittest discover -s services/api/tests -p test_password_reset_service.py
uv run --locked --project services/api python -m unittest discover -s services/api/tests -p test_user_service.py
uv run --locked --project services/api python -m unittest discover -s services/api/tests
uv lock --check --project services/api
git diff --check
```

On 2026-10-18: **23 reset-domain tests**, **21 user-service tests** and **127 total
backend tests** passed. The focused suites were repeated after the final test-only
adjustment. Coverage includes exact expiry with a controlled clock (no sleeps),
15/60-minute boundaries, tampering/reuse, persisted hash-only records, reopening,
replacement/cleanup, missing/inactive users, two simultaneous resets and two
simultaneous current-password changes, scoped invalidation, invalid password limits,
and injected commit failures during issuance/reset/change/user update/deletion.
All accounts/databases are synthetic and temporary. Diagnostics for the six touched
Python files, lockfile and diff checks passed; dependencies did not change.
The known Starlette/httpx warning remains. Frontend checks and real email testing
did not apply to that internal-only stage. Stage 2 was approved and published as
`1997bce`, with its push and clean branch verified before starting stage 3.

## AUTH-03 stage 3: HTTP and Resend integration

### HTTP contract

- `POST /auth/forgot-password` accepts JSON `{ email }`. A valid accepted request
  returns `200` with only a generic `message`; unknown/inactive accounts receive the
  same response. Syntax failures return sanitized `422`. Missing/invalid settings
  or task-acceptance failure return generic `503` regardless of account existence.
- `POST /auth/reset-password` accepts `{ token, new_password }`. Invalid, absent,
  null, expired or consumed tokens return generic `400`; other invalid payloads or
  passwords return sanitized `422`. Success returns `200` with only a confirmation
  message. Password persistence failure returns generic `503`, without consuming
  the token or partially changing credentials.
- `POST /auth/change-password` accepts `{ current_password, new_password }`, requires
  Bearer and derives its user ID from `get_current_user`. Wrong current password
  returns `400`; missing/invalid/expired credentials or a no-longer-active account
  return `401` with the Bearer challenge. Extra fields (including user ID) and
  password-policy failures return sanitized `422`; persistence failure returns
  generic `503`. Success returns only a confirmation message.

The new schemas use `SecretStr` and exclude sensitive inputs from repr/dumps.
`main.py` sanitizes validation errors for these three routes, including malformed
JSON, without changing prior routes' validation contracts. Login behavior and
JWT/session policy remain unchanged. OpenAPI distinguishes public recovery from
the Bearer-protected change operation.

### Background delivery and transport

`get_password_reset_settings` validates a configuration snapshot per request;
`get_password_reset_sender` supplies the replaceable sender. `BackgroundTasks`
performs lookup, issuance and sending after the public response body. This ordering
is tested with ASGI response events, not inferred from TestClient timings.

`email_service.py` posts to `https://api.resend.com/emails` through existing httpx,
with the API key only in the Authorization header, a plain-text Spanish message,
and a trusted-origin reset link. Timeouts are 10 seconds per network phase;
redirects, environment proxy settings and automatic retries are disabled. Non-2xx
responses and network/timeout errors become `EmailDeliveryError` without provider
payload or credential echo. The background handler logs only a fixed operational
failure message, with no traceback, recipient, URL, token or provider body.

An accepted `200` does not certify delivery. Background work is not durable, can be
lost on process restart and has no guaranteed retry. Later failures do not change
the public response or disclose account existence. A real Resend inbox receipt is
still required in the final end-to-end acceptance, after explicit authorization to
configure credentials/sender and connect the provider. No real email was sent in
stage 3; mocks verify integration contracts, not actual deliverability.

### Stage 3 verification

From the monorepo root:

```bash
uv run --locked --project services/api python -m unittest discover -s services/api/tests -p test_email_service.py
uv run --locked --project services/api python -m unittest discover -s services/api/tests -p test_password_reset_api.py
uv run --locked --project services/api python -m unittest discover -s services/api/tests
uv lock --check --project services/api
git diff --check
```

On 2026-10-18: **5 email tests**, **23 AUTH-03 HTTP tests** and **155 total backend
tests** passed. Test fixtures use temporary TinyDB and synthetic keys/users; sender
injection and `httpx.MockTransport` prevent external delivery. Coverage includes
configuration validation, message/link construction, sanitized provider/timeout
failures, common acceptance errors, response-before-lookup ordering, equal public
responses, expiry/reuse, concurrent HTTP consumption, password policy, authorization,
cross-use rejection of JWT/reset tokens, persistence rollback and existing login.
Diagnostics for six touched Python files, lockfile and diff checks passed, with no
new dependencies. The known Starlette/httpx warning remains. Frontend was unchanged;
no frontend lint/build/browser or real-email acceptance is claimed. Stage 3 is ready
for review; commit and push await the user's approval.
