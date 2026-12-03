# ProjectFlow API

ProjectFlow is a REST API for team and project management, built as a backend technical assessment. It supports workspaces, projects, tasks, comments, and role-based access control.

## Features

- User registration, login, profile updates, password changes, rotating refresh tokens, and logout.
- Workspace CRUD and membership management for registered users.
- Role-based access control (Owner, Admin, Member).
- Project CRUD, statuses, dates, and project member assignments.
- Task CRUD, assignees, priorities, statuses, and due dates.
- Task comments with author-only editing and deletion.
- Database-backed workspace activity logs for owners and admins.
- PostgreSQL-backed filtering, search, sorting, and pagination.
- Optional Redis caching for project and task lists, with current authorization checks.
- Redis-backed IP rate limits for login, registration, and refresh.
- Celery Worker/Beat processing for refresh-token retention cleanup.
- Background plain-text task assignment emails, with local Mailpit delivery.
- Project-scoped WebSocket notifications for committed task and comment changes.

## Tech stack

Python 3.11+, FastAPI, Pydantic v2, SQLAlchemy 2.0, PostgreSQL (psycopg 3), Alembic, PyJWT, Argon2id (pwdlib), Redis Pub/Sub, WebSockets (Uvicorn standard), Celery, SMTP/Mailpit, Docker Compose, Pytest, Ruff, and GitHub Actions.

## Quick start with Docker

From the repository root, with Docker and Docker Compose installed:

```bash
docker compose up --build -d
```

Compose starts PostgreSQL, Redis, Mailpit, and the API after migrations. Separate Celery Worker and Beat services start after backend readiness confirms migrations completed. API readiness does not depend on Redis, workers, or Mailpit. Assignment emails are enabled through internal Mailpit for this local demonstration; no forwarding is configured. No `.env` file is required.

| Resource | URL |
| --- | --- |
| Swagger UI | http://localhost:8000/docs |
| ReDoc | http://localhost:8000/redoc |
| Health | http://localhost:8000/api/v1/health |
| Database readiness | http://localhost:8000/api/v1/ready |
| Mailpit inbox | http://localhost:8025 |

```bash
docker compose ps
docker compose logs backend
docker compose down
```

`docker compose down` stops the services without deleting the database volume.

## Try the API

1. Open Swagger UI at `/docs`.
2. Register using `POST /api/v1/auth/register`:

   ```json
   {
     "email": "alice@example.com",
     "full_name": "Alice Example",
     "password": "a-long-unique-password"
   }
   ```

3. Log in using `POST /api/v1/auth/login` with the same email and password.
4. Copy the returned `access_token`, click **Authorize**, and enter the token without the `Bearer ` prefix.
5. Check your profile using `GET /api/v1/users/me`.
6. Create a workspace using `POST /api/v1/workspaces`:

   ```json
   {
     "name": "Engineering",
     "description": "Product engineering team"
   }
   ```

7. Use the returned workspace ID to create a project, then use the project ID to create tasks and comments. Register a second user before adding them to the workspace by email.

### Refresh tokens and logout

`POST /api/v1/auth/login` keeps the existing access token fields and also returns
an opaque refresh token. Login and refresh responses have the same shape:

```json
{
  "access_token": "<JWT access token>",
  "refresh_token": "<opaque refresh token>",
  "token_type": "bearer"
}
```

Send the current refresh token to `POST /api/v1/auth/refresh`:

```json
{"refresh_token": "<current refresh token>"}
```

A successful refresh returns HTTP 200 with a replacement token pair. Replace the
stored refresh token immediately. Invalid, expired, revoked, or reused tokens
return HTTP 401 using the standard error envelope. These endpoints do not
require a valid access JWT; the refresh secret authenticates its session.

Each login creates an independent token family. Rotation atomically revokes the
old token and links its replacement. Reusing a rotated token revokes its entire
family, and that revocation is committed before returning 401. Other login
sessions and users are unaffected. Clients must serialize refresh requests:
concurrent use of one token yields one success and one reuse rejection, which
also revokes the winning replacement. There is no retry grace period.

`POST /api/v1/auth/logout` accepts the same request body and returns
`{"status": "ok"}` with HTTP 200, including repeated or unknown-token requests.
It revokes the supplied token's family, including descendants if an older
token is supplied. Already-issued access JWTs remain valid until expiration;
logout and reuse detection do not invalidate them. A successful password change
revokes all of the user's refresh sessions and invalidates existing access JWTs.

Refresh families expire seven days after login by default; rotation preserves
that absolute deadline. `REFRESH_TOKEN_LIFETIME_DAYS` must be positive. The
existing access token lifetime remains 30 minutes by default. Session operations
lock the user before token rows to serialize rotation and password changes.

Refresh secrets use `secrets.token_urlsafe(32)` (256 bits of entropy). PostgreSQL
stores only indexed SHA-256 hashes, family IDs, replacement links, and UTC
timestamps. Fast hashing is appropriate for these random secrets; passwords
continue to use Argon2id. Token responses disable caching. Keep both tokens
private, send them only over HTTPS outside local development, and avoid URLs,
logs, or insecure client storage. Celery removes fully expired families after
retention; active and recently expired rotation records remain available for
reuse detection. Individual access JWT revocation is not implemented.
Migration `0009_create_refresh_tokens` follows 0008;
downgrading it removes refresh sessions without deleting users or business data.

## Local development (Windows PowerShell)

Requires Python 3.11+ and a running PostgreSQL instance.

```powershell
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -e ".[dev]"
Copy-Item .env.example .env
```

If `.env` already exists, keep your existing configuration instead of copying the template over it. Set `DATABASE_URL` to your local PostgreSQL connection string, then run:

```powershell
alembic upgrade head
uvicorn app.main:app --host 127.0.0.1 --port 8000 --no-access-log --no-proxy-headers
```

If PowerShell blocks activation, use executables directly from `.venv\Scripts\`.

### Configuration

See [`.env.example`](.env.example) for the full list of local settings.

| Variable | Purpose |
| --- | --- |
| `ENVIRONMENT` | Environment label; defaults to `development`. |
| `DEBUG` | Debug mode; must be disabled outside development. |
| `DATABASE_URL` | PostgreSQL connection URL for the API and Alembic. |
| `JWT_SECRET` | Signing secret; at least 32 UTF-8 bytes outside development. |
| `JWT_ISSUER`, `JWT_AUDIENCE` | Expected JWT issuer and audience. |
| `ACCESS_TOKEN_LIFETIME_MINUTES` | Access token lifetime; defaults to 30. |
| `REFRESH_TOKEN_LIFETIME_DAYS` | Absolute refresh family lifetime; defaults to 7 days. |
| `REDIS_URL` | Redis connection URL; local Python defaults to `redis://127.0.0.1:6379/0`, Compose to `redis://redis:6379/0`. |
| `CACHE_ENABLED` | Enable project/task list caching; defaults to `true`. |
| `CACHE_TTL_SECONDS` | Cached page lifetime; positive integer, defaults to 60 seconds. |
| `RATE_LIMIT_ENABLED` | Auth rate limits; defaults to `true`, independent of caching. |
| `RATE_LIMIT_WINDOW_SECONDS` | Fixed-window duration; positive integer, defaults to 60 seconds. |
| `RATE_LIMIT_LOGIN_REQUESTS` | Login requests per IP/window; positive integer, defaults to 10. |
| `RATE_LIMIT_REGISTER_REQUESTS` | Registration requests per IP/window; positive integer, defaults to 5. |
| `RATE_LIMIT_REFRESH_REQUESTS` | Refresh requests per IP/window; positive integer, defaults to 30. |
| `CELERY_BROKER_URL` | Redis broker URL with an explicit nonzero database and no query/fragment; defaults to `redis://127.0.0.1:6379/1` locally, `redis://redis:6379/1` in Compose. |
| `REFRESH_TOKEN_CLEANUP_ENABLED` | Schedule/execute cleanup; defaults to `true`; disabling also makes manual deliveries no-ops. |
| `REFRESH_TOKEN_CLEANUP_INTERVAL_SECONDS` | Positive schedule interval; defaults to 3600 seconds. |
| `REFRESH_TOKEN_RETENTION_DAYS` | Positive retention after the whole family expires; defaults to 7 days. |
| `EMAIL_NOTIFICATIONS_ENABLED` | Defaults to `false` standalone, `true` in Compose with Mailpit. |
| `SMTP_HOST`, `SMTP_PORT` | Defaults to `127.0.0.1:1025` standalone, `mailpit:1025` in Compose. |
| `SMTP_USERNAME`, `SMTP_PASSWORD` | Optional credentials, supplied together; authentication requires SSL or STARTTLS. |
| `SMTP_FROM_EMAIL` | Valid sender address; defaults to `projectflow@example.com`. |
| `SMTP_STARTTLS`, `SMTP_SSL` | Default `false`; mutually exclusive. TLS verifies server certificates. |
| `SMTP_TIMEOUT_SECONDS` | Per-socket timeout, greater than 0 and at most 10 seconds; defaults to 5. |
| `POSTGRES_*`, `BACKEND_PORT` | Local Docker Compose database settings and exposed ports. |
| `TEST_DATABASE_URL` | Separate PostgreSQL database ending in `_test`. |

Generate a random JWT secret if stable tokens across restarts are needed:

```bash
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

Without an explicit secret, development uses a temporary process-local key and existing tokens become invalid after restart. Keep `.env` private. Sample database credentials are for local development only.

## Architecture

The application is a modular monolith with synchronous SQLAlchemy sessions.

```text
app/
  api/v1/          HTTP endpoints
  core/            Configuration, database, errors, logging, security
  dependencies/    Sessions, authentication and permissions
  models/          SQLAlchemy models
  repositories/    Database queries
  schemas/         Pydantic request and response schemas
  services/        Business logic and transactions
alembic/           Database migrations
tests/             Automated tests
docs/              Architecture notes
```

Request flow: API route -> service -> repository -> PostgreSQL. Authorized project/task lists may return a serialized Redis page. Each request has a database session; services manage write transactions explicitly. Alembic manages all schema changes.

Users belong to workspaces through workspace memberships. Workspaces own projects, projects contain tasks, and tasks contain comments. Project memberships grant project access to regular members. Foreign keys and unique constraints enforce data integrity and prevent cross-workspace project assignments. Parent deletion cascades to dependent records, not user accounts.

See [Architecture notes](docs/architecture.md) for more information about design decisions, relationships, and transaction boundaries.

## API overview

All endpoints use the `/api/v1` prefix. The complete API reference, request schemas, and response schemas are available in Swagger.

| Resource | Base path |
| --- | --- |
| Authentication | `/auth` |
| User profile and password | `/users/me` |
| Workspaces | `/workspaces` |
| Workspace members | `/workspaces/{workspace_id}/members` |
| Activity logs | `/workspaces/{workspace_id}/activity-logs` |
| Projects | `/workspaces/{workspace_id}/projects` |
| Project members | `/workspaces/{workspace_id}/projects/{project_id}/members` |
| Tasks | `/workspaces/{workspace_id}/projects/{project_id}/tasks` |
| Comments | `/workspaces/{workspace_id}/projects/{project_id}/tasks/{task_id}/comments` |

### Permissions

| Action | Owner | Admin | Member |
| --- | --- | --- | --- |
| View workspace and members | Yes | Yes | Yes |
| View workspace activity logs | Yes | Yes | No |
| Update/delete workspace | Yes | No | No |
| Add/remove regular members | Yes | Yes | No |
| Add/remove admins or change non-owner roles | Yes | No | No |
| Read projects and tasks | All | All | Assigned projects only |
| Manage projects, project assignments and tasks | Yes | Yes | No |
| Change task status | Yes | Yes | Own assigned tasks |
| Read/create comments on accessible tasks | Yes | Yes | Yes |
| Edit/delete comments | Own only | Own only | Own only |

Any authenticated user can create a workspace and becomes its owner. Ownership cannot be transferred or removed. Membership additions require an existing active account; they do not send invitation emails.

### Filtering and pagination

| Resource | Filters | Sorting |
| --- | --- | --- |
| Projects | `status`, `search`, `member_id` | `created_at`, `deadline` |
| Tasks | `status`, `priority`, `search`, `assigned_to` | `created_at`, `due_date` |

Project statuses: `planning`, `active`, `completed`, `archived`.

Task statuses: `todo`, `in_progress`, `review`, `done`. Priorities: `low`, `medium`, `high`, `urgent`.

Project and task lists support `sort_order=asc` or `desc`, `limit` (default 20, maximum 100), and `offset` (default 0). Comments also support limit/offset pagination and are ordered chronologically. Search matches literal, case-insensitive substrings. All filters and pagination are applied in PostgreSQL within the caller's authorized scope.

```text
GET /api/v1/workspaces/{workspace_id}/projects?status=active&search=mobile&limit=10
GET /api/v1/workspaces/{workspace_id}/projects/{project_id}/tasks?priority=high&sort_by=due_date&sort_order=asc
```

## System Architecture

ProjectFlow follows a layered modular monolith architecture with
separate API, business logic, and data access layers.

The diagram illustrates REST request processing, authentication,
database interactions, Redis caching and Pub/Sub, Celery background
processing, and email notifications.

![ProjectFlow System Architecture](docs/diagrams/system-architecture.svg)

[View full-size diagram](docs/diagrams/system-architecture.svg) |
[Editable Draw.io source](docs/diagrams/system-architecture.drawio) |
[Architecture documentation](docs/architecture.md)

## Docker Infrastructure

ProjectFlow uses Docker Compose to orchestrate the API, PostgreSQL,
Redis, Celery Worker, Celery Beat, and Mailpit.

The diagram illustrates container networking, published ports,
persistent storage, startup dependencies, and dedicated integration
test services.

![ProjectFlow Docker Infrastructure](docs/diagrams/docker-infrastructure.svg)

[View full-size diagram](docs/diagrams/docker-infrastructure.svg) |
[Editable Draw.io source](docs/diagrams/docker-infrastructure.drawio)

## Authentication Flow

ProjectFlow implements secure authentication using Argon2id password
hashing, JWT access tokens, and rotating refresh tokens.

The diagram illustrates user registration, login, protected requests,
role-based authorization, refresh token rotation, and session revocation.

![ProjectFlow Authentication Flow](docs/diagrams/authentication-flow.svg)

[View full-size diagram](docs/diagrams/authentication-flow.svg) |
[Editable Draw.io source](docs/diagrams/authentication-flow.drawio)

## Database Schema

The Entity Relationship Diagram (ERD) illustrates the PostgreSQL database schema,
including tables, primary keys, foreign keys, and relationships between application entities.

![ProjectFlow Database ERD](docs/diagrams/database-erd.svg)

[View full-size diagram](docs/diagrams/database-erd.svg) |
[DBML source](docs/diagrams/database-erd.dbml)

## Testing and code quality

Install the development dependencies using the local setup instructions above. Start the isolated PostgreSQL and Redis test services and run tests from PowerShell:

```powershell
docker compose --profile integration-test up -d --wait test-db test-redis
$env:TEST_DATABASE_URL = "postgresql+psycopg://projectflow_test:projectflow_test_only@127.0.0.1:5433/projectflow_test"
$env:TEST_REDIS_URL = "redis://127.0.0.1:6380/0"
$env:EMAIL_NOTIFICATIONS_ENABLED = "false"
.\.venv\Scripts\python.exe -m pytest --cov=app --cov-report=term-missing
.\.venv\Scripts\ruff.exe check .
.\.venv\Scripts\ruff.exe format --check .
```

The suite covers authentication, refresh rotation/reuse, logout, password-change races, authorization, CRUD, filtering, caching, rate limits, validation, database integrity, and concurrent operations. Integration tests use PostgreSQL and Alembic migrations rather than SQLite. Cache and rate-limit tests require real Redis and use a unique namespace per test; cleanup scans and unlinks only that namespace. Unrelated tests disable caching and rate limiting. Never point the PostgreSQL test URL at a development or production database.

Re-run the commands above to measure current test results and coverage.

Clean up only the test service after testing:

```powershell
Remove-Item Env:TEST_DATABASE_URL
Remove-Item Env:TEST_REDIS_URL
docker compose --profile integration-test rm -sf test-db test-redis
```

[GitHub Actions](.github/workflows/ci.yml) runs linting, formatting checks, PostgreSQL and Redis integration tests with coverage, and an Alembic metadata check.

### Database migrations

```bash
alembic upgrade head
alembic current
alembic check
```

For schema changes, generate and review a new Alembic revision before applying it. Docker startup applies migrations automatically.

## Redis list caching

Only these GET endpoints cache successful serialized pages, including `items`,
`total`, `limit`, and `offset`:

- `/api/v1/workspaces/{workspace_id}/projects`
- `/api/v1/workspaces/{workspace_id}/projects/{project_id}/tasks`

Services use cache aside: authenticate and authorize in PostgreSQL, look up Redis,
and query/cache the list on a miss. A hit skips the list count and data queries;
authentication and access queries still run. Passwords, JWTs, refresh tokens,
authentication responses, authorization decisions, and comments are never cached.

Keys use the `projectflow:cache:v1` namespace, workspace generation, resource,
project ID where applicable, user ID, and a deterministic SHA-256 digest of all
filters, search, sorting, pagination, and project visibility scope. A member's
current project assignments and role are read on every project-list request;
task lists recheck current project access. Cache keys therefore cannot restore
removed membership or elevated roles, even when an invalidation is missed.
Cached pages are validated against their schema, workspace/project, and scope.

After successful commits, project/task writes, workspace/project membership
changes, and workspace deletion replace only that workspace's random generation.
All filter/page variants become unreachable; old pages expire after 60 seconds
by default. Generation markers expire after twice the page TTL and are recreated
with a fresh random value. A fill captures its generation before the database
query, so a late fill cannot populate the new generation.
There are no global flushes or blocking key enumeration in application code.

The synchronous redis-py pool starts/closes with the application, limits itself
to 20 connections, and uses 0.2-second connect/socket timeouts without retries.
Redis failures produce safe warnings and PostgreSQL fallback, including on writes;
corrupt entries are ignored and replaced. Redis ports bind only to loopback for
local development. Keep `REDIS_URL` unset for default Compose networking; an
explicit Compose URL must use a hostname reachable from the backend container.
`CACHE_ENABLED=false` bypasses response caching; rate limiting remains independent.
Debug logs report list cache HIT/MISS.

This is bounded-staleness caching, not a distributed transaction: there is a gap
between PostgreSQL commit and Redis invalidation. During temporary Redis outages,
invalidation may be missed and an existing or late-filled page can remain stale
until its TTL expires. Direct SQL and standalone service writes without the
application cache component also rely on TTL. Current authorization
checks still apply; requests already in flight follow their database access
snapshot. There is no migration, durable invalidation queue, or cache stampede lock.

## Authentication rate limiting

| POST endpoint | Default requests per client IP per 60 seconds |
| --- | --- |
| `/api/v1/auth/login` | 10 |
| `/api/v1/auth/register` | 5 |
| `/api/v1/auth/refresh` | 30 |

`RATE_LIMIT_ENABLED` controls these limits independently of `CACHE_ENABLED`.
The positive window and endpoint limits are configurable as listed above.
Successful and unsuccessful attempts reaching the dependency count, including
JSON field-validation failures. Malformed JSON rejected before dependency
execution does not count. Checks run before hashing, credential verification,
token rotation, or registration writes. Logout, health/readiness, Swagger, and
business endpoints are unaffected.

A Redis Lua script atomically increments a fixed-window counter, sets expiration
on the first request, and returns its remaining TTL. The first request starts
the window; subsequent requests, including blocked ones, do not extend it.
`projectflow:rate-limit:v1` keys contain only an endpoint and a SHA-256 digest of
the ASGI client address, without credentials, email addresses, or request bodies.
Workers sharing Redis share the limits. HTTP 429 uses the standard envelope:

```json
{
  "error": {
    "code": "RATE_LIMIT_EXCEEDED",
    "message": "Too many requests; try again later",
    "details": []
  }
}
```

`Retry-After` gives the remaining window rounded up to whole seconds (at least
1); wait that long before retrying. These responses use `Cache-Control: no-store`
and are documented in OpenAPI.

The dependency reads `request.client.host`, ignoring raw `X-Forwarded-For`,
`X-Real-IP`, and `Forwarded` headers. Docker and the local startup example disable
Uvicorn proxy headers. Behind a trusted reverse proxy, explicitly replace
`--no-proxy-headers` with `--proxy-headers --forwarded-allow-ips <trusted-IP-list>`
and restrict direct backend access to those proxies. Do not use wildcard trust
for a publicly reachable backend. Without this setup, users share the proxy IP.

The limiter owns a separate synchronous pool using the shared 0.2-second
connect/socket timeouts, 20-connection bound, zero retries, and lifespan cleanup.
Redis failures log a generic warning and **fail open**: PostgreSQL authentication
and authorization continue, but limiting is temporarily unavailable. Recovery
resumes counters; outage attempts cannot be counted retroactively. Local Redis
restarts reset counters because persistence is disabled. Production deployments
may require a stricter failure policy.

IP limits provide basic abuse protection, not a complete defense against
distributed brute force. NATs can group legitimate users; changing IPs can bypass
counters. Fixed windows allow bursts approaching twice the limit around a window
boundary; this is not a sliding-window algorithm.

## Background refresh-token cleanup

Celery Beat publishes `projectflow.cleanup_refresh_tokens` to Redis database 1;
a separate Celery Worker executes it against PostgreSQL. Cache/rate-limit keys
remain in database 0. Both services reuse the backend image and environment,
wait for migrations via backend health, and expose no additional ports. Run only
one Beat instance per schedule. On Windows, use Docker for Worker/Beat;
[native Windows is not officially supported by Celery](https://docs.celeryq.dev/en/stable/getting-started/introduction.html#what-do-i-need).

Every hour by default, the worker opens its own SQLAlchemy session and explicit
transaction. A family is eligible only when **every** record's `expires_at` is
strictly earlier than UTC now minus 7 retention days. Revocation alone is not
enough. Active/recently expired families retain their entire reuse-detection
history. Users and business data are never deleted.

Each run selects at most 100 families, scoped by both user and family ID, locks
parent users in order with `SKIP LOCKED`, rechecks eligibility, and deletes whole
chains. Busy users wait for a later run. Duplicate/concurrent deliveries are safe;
failures roll back the batch. Large backlogs need multiple runs; an individual
large chain can still be expensive. SQL statement/lock timeouts are 10/1 seconds.

Start, inspect, and enqueue manually (the enqueue command performs real cleanup):

```bash
docker compose up --build -d
docker compose exec -T worker celery -A app.core.celery_app:celery_app inspect ping
docker compose exec -T worker celery -A app.core.celery_app:celery_app call projectflow.cleanup_refresh_tokens
docker compose logs worker beat
```

The command returns a task ID; logs report removed-record counts. No public
maintenance endpoint or result backend is provided. The settings above control
retention/scheduling. JSON is the only accepted serializer. `rediss://` requires
certificate verification. Logical databases separate keys rather than access
permissions; trusted producers with broker access can enqueue maintenance jobs.

Scheduling uses UTC. Linux prefork workers enforce 30/40-second soft/hard task
limits. Transient PostgreSQL connection, serialization, deadlock, resource, and
timeout errors retry at most three times with 5/10/20-second backoff; other errors
stop with generic messages. Task logs omit tokens, hashes, credentials, SQL
parameters, and personal data. Late acknowledgement and worker-loss redelivery
allow duplicate delivery; this is not exactly-once execution. Redis visibility
timeout is 300 seconds, with one prefetched job per worker process.

Broker connect/socket timeouts are 1 second; connection/publish retries are
bounded to three. Outages delay/prevent enqueueing and may stop workers after
retry exhaustion; restart stopped processes after Redis recovers. Eligible rows
remain in PostgreSQL for later runs. Development Redis persistence is disabled,
so restarts can lose queued jobs. Beat's container-local schedule file resets
timing on recreation; missed runs are not durably replayed. Production needs
durable broker storage, monitoring, and an appropriate restart policy.

The full suite includes retention, rollback, retry, and concurrency coverage plus
a separate-process Celery integration test using real Redis, a random queue in
test Redis database 1, and a newly created PostgreSQL test database. The test role
needs `CREATEDB`; the fixture drops only its own database and queue keys. Eager
mode is not used for delivery verification. GitHub Actions runs this test too.

## Assignment email notifications

Creating an assigned task, assigning an unassigned task, or changing its assignee
enqueues an email after the service transaction commits. Unchanged assignments,
unassignment, unrelated updates, validation/authorization failures, and rolled-back
operations do not enqueue messages. SMTP never runs in the HTTP request process.

Redis carries only task and recipient UUIDs. The Celery worker opens its own
database session and checks the current task, assignee, active account, workspace
membership, and project access on every attempt. Deleted, obsolete, or unauthorized
notifications are skipped. Emails contain only a short assignment notice, task
title, and project name; task descriptions, comments, tokens, and credentials are
excluded. Addresses are validated, header injection is rejected, and bodies are
plain text. Logs contain generic status messages rather than recipients or content.

Open [Mailpit](http://localhost:8025) to inspect Compose emails. SMTP port 1025 is
internal to Docker; only the web interface is published on `127.0.0.1:8025`.
Mailpit captures messages without forwarding them to real recipients. Standalone
email is disabled by default; explicitly enable it and configure SMTP to use a
real server. Keep credentials outside version control and enable SSL or STARTTLS
for production SMTP. Mailpit availability does not determine API readiness.

The stdlib SMTP client uses bounded socket timeouts. Transient network failures
and SMTP 4xx responses retry at most three times with 5/10/20-second backoff,
reloading assignment/access each time. Authentication, TLS/configuration, permanent
recipient, and other SMTP 5xx errors stop without unnecessary retries. Delivery
failure never rolls back a successful task operation.

Enqueueing is best effort after commit, without a transactional outbox. A crash
between commit and publish or a broker outage can lose a notification; an ambiguous
publish failure may also have queued it. SMTP acceptance followed by connection
loss, retries, or worker redelivery can produce duplicates. Exactly-once delivery
and a durable delivery history are not provided. The database check and SMTP send
are separate steps, so assignment/access can change immediately after that check.
Reassignment back to the same user can also make an older queued job appear current.
Mailpit storage is ephemeral in this development setup.

## Project WebSocket updates

Connect to `/api/v1/workspaces/{workspace_id}/projects/{project_id}/ws` using
`ws://localhost:8000` locally and `wss://` with TLS in deployments. Swagger UI
does not provide an interactive WebSocket client. REST remains authoritative
for reads and writes; the socket accepts no business commands.

Send this initial message within 5 seconds (use an access JWT, never a refresh
token). Non-browser clients may instead send `Authorization: Bearer <access JWT>`
during the handshake. Tokens and other query parameters are rejected in URLs.

```json
{"type": "auth", "access_token": "<access JWT>"}
```

Wait for `{"type":"ready"}` before performing REST operations. No business
events are sent before authentication and Redis subscription confirmation.
Owners/admins can subscribe to workspace projects; members need current project
membership. JWT signature, issuer, audience, expiry, token version, active user,
and PostgreSQL access are checked before subscribing, before each event, and
every 15 seconds while idle. No database session lives with the connection;
synchronous database checks run in worker threads. Password changes, expiry,
deactivation, access removal/demotion, or project deletion disconnect clients.
Logout retains the existing access-JWT lifetime behavior.

Supported types: `task.created`, `task.updated`, `task.status_changed`,
`task.priority_changed`, `task.assignment_changed`, `task.deleted`,
`comment.created`, `comment.updated`, and `comment.deleted`.

```json
{
  "id": "00000000-0000-4000-8000-000000000001",
  "type": "comment.created",
  "workspace_id": "00000000-0000-4000-8000-000000000002",
  "project_id": "00000000-0000-4000-8000-000000000003",
  "resource_type": "comment",
  "resource_id": "00000000-0000-4000-8000-000000000004",
  "task_id": "00000000-0000-4000-8000-000000000005",
  "timestamp": "2026-12-02T12:00:00Z"
}
```

Only identifiers and event metadata are included. Fetch current contents through
authorized REST endpoints. Unchanged values, failed/rolled-back operations,
automatic membership-related unassignments, and cascaded deletions produce no
individual socket events; REST state must also be refreshed after access changes.

| Variable | Default |
| --- | --- |
| `WEBSOCKET_ENABLED` | `true` |
| `WEBSOCKET_AUTH_TIMEOUT_SECONDS` | `5`, positive, at most 30 |
| `WEBSOCKET_ACCESS_CHECK_INTERVAL_SECONDS` | `15`, positive, at most 60 |

Pub/Sub uses `REDIS_URL`, independently of cache/rate-limit switches. Channels
are `projectflow:events:v1:workspace:<id>:project:<id>` and work across API
processes sharing PostgreSQL, Redis, and JWT settings. Redis Pub/Sub channels
span logical databases: use separate Redis servers for environment isolation.
Messages are validated and checked against the connection scope. No token,
email, description, or comment contents are published or logged.
Uvicorn handshake URL logging and transport frame debugging are filtered to
avoid leaking incorrectly supplied query tokens or initial authentication frames.

| Close code | Client action |
| --- | --- |
| `4401` | Authentication missing/timed out, invalid, expired, or revoked; obtain a fresh access JWT through REST. |
| `4403` | Workspace/project unavailable or access lost; stop subscribing until access is restored. |
| `1008` / `1009` | Disabled endpoint, query parameters, invalid/unsupported messages / oversized text; correct the client. |
| `1013` | Redis/database unavailable or send timeout; reconnect with bounded exponential backoff and jitter. |
| `1001` | Server shutdown; reconnect after service recovery. |

There is no replay or automatic server resubscription after a Redis failure.
After reconnecting and receiving `ready`, reload REST state and reconcile
notifications arriving during that reload. The Docker server bounds incoming
messages to 8 KiB and four queued frames, disables compression, and uses protocol
pings; outbound sends time out after two seconds. Subscriptions are closed on
disconnect/shutdown; the async Redis pool is capped at 100 connections per API
process (including health commands). Standalone Uvicorn should use the same
WebSocket flags as the [Dockerfile](Dockerfile).

These are ephemeral best-effort notifications: post-commit publish failures,
crashes, disconnects, and Redis outages can lose events. REST writes still
succeed; readiness does not depend on Pub/Sub. There is no outbox, persistence,
exactly-once delivery, or guaranteed ordering across concurrent publishers.
Authorization can change in the unavoidable gap between the database check and
network delivery. Direct database writes do not publish events.

Executable PowerShell-compatible demo (project dependencies already installed):

```powershell
$workspaceId = Read-Host "Workspace UUID"
$projectId = Read-Host "Project UUID"

.\.venv\Scripts\python.exe scripts\watch_project.py $workspaceId $projectId
```

The [demo](scripts/watch_project.py) prompts for an access token without echoing
it. In another terminal, change a task through REST and observe its event.

## Security and limitations

- Passwords are hashed with Argon2id; plaintext passwords are not stored.
- JWT access tokens use HS256 with expiration, issuer, audience and token-version validation. Password changes revoke previously issued tokens.
- Roles and membership are read from PostgreSQL rather than stored in JWTs. Write transactions use row locks and recheck permissions for sensitive operations.
- Database constraints prevent duplicate records and invalid relationships. Validation errors omit submitted input; unexpected errors use a generic response.
- Non-development environments require an explicit JWT secret and disabled debug mode. Local database ports bind to loopback.

This is a technical assessment, not a production-ready hosted service. Email verification, invitation delivery, account recovery, MFA, and individual access JWT revocation are not implemented. Statuses accept any supported value without a transition state machine. Substring search does not use a trigram index.

## Task Status History

Task status changes are automatically recorded in PostgreSQL.

Each history entry includes:
- Previous status
- New status
- User who changed the status
- Timestamp

History is available through:

GET /api/v1/workspaces/{workspace_id}/projects/{project_id}/tasks/{task_id}/status-history

The endpoint supports limit/offset pagination and enforces
workspace and project access permissions.

Status changes and history records are saved in the same
database transaction. Repeated updates to the same status
do not create duplicate history entries.

History is deleted when its parent task is deleted.

## Activity Logs

Important business changes are recorded in the PostgreSQL `activity_logs` table.
Each entry contains only `id`, `workspace_id`, `actor_id`, `action`,
`resource_type`, `resource_id`, and a timezone-aware `created_at` timestamp.
No passwords, JWT tokens, comment content, request bodies, or resource snapshots
are copied into activities.

```text
GET /api/v1/workspaces/{workspace_id}/activity-logs?limit=20&offset=0
```

Only current workspace owners and admins may read this endpoint. Authentication
is required (401); regular members receive 403, and missing workspaces or
workspaces the caller does not belong to return 404. Membership and role are
checked again in the service. Both the records and the total count are scoped
to the requested workspace.

The response follows the existing pagination envelope:

```json
{
  "items": [
    {
      "id": "f0acfa35-b9b8-45ac-8dbb-f37c006c626b",
      "workspace_id": "389669eb-9e69-4c65-a392-0217b1281779",
      "actor_id": "f06f18c2-d5ed-44a6-b335-a078ac6102b9",
      "action": "task.status_changed",
      "resource_type": "task",
      "resource_id": "ca4582a8-fab2-4bc8-8c7d-945f2ec7c3bf",
      "created_at": "2026-12-02T12:00:00Z"
    }
  ],
  "total": 1,
  "limit": 20,
  "offset": 0
}
```

`limit` defaults to 20 and accepts 1-100; `offset` defaults to 0 and must be
non-negative. Activities are ordered by `created_at DESC, id DESC`; the UUID
tie breaker gives deterministic ordering for equal timestamps. A composite
index on `(workspace_id, created_at, id)` supports scoped pagination.

| Resource type | Actions |
| --- | --- |
| `workspace` | `workspace.updated` |
| `workspace_member` | `workspace_member.added`, `workspace_member.removed`, `workspace_member.role_changed` |
| `project` | `project.created`, `project.updated`, `project.deleted` |
| `task` | `task.created`, `task.updated`, `task.assignment_changed`, `task.status_changed`, `task.deleted` |
| `comment` | `comment.created`, `comment.updated`, `comment.deleted` |

Project status changes use `project.updated`; task priority changes use
`task.updated`. Assigning and unassigning a task use `task.assignment_changed`.
Automatic unassignments caused by workspace removal, role demotion, or project
access removal also record each affected task and the user who initiated the
access change. For workspace memberships, `resource_id` identifies the target
user; together with `workspace_id`, it identifies the membership.

### Transaction and retention decisions

- Existing business services append activities through the repository inside
  their existing write transaction. Repositories flush but never commit.
  A failure rolls back the business changes and activities together; a failed
  activity insert also prevents the business operation from committing.
- Updates that leave persisted values unchanged do not add activities.
  Task status history continues to be recorded separately in the same
  transaction when the status changes.
- `resource_id` deliberately has no resource foreign key, so activities remain
  readable after a project, task, comment, or membership is deleted.
  `actor_id` references the user account, preserving attribution after workspace
  membership removal; deleting a referenced user account is restricted.
- `workspace_id` uses `ON DELETE CASCADE`: deleting a workspace removes its
  activities. Creation and deletion of workspaces are outside this activity
  catalog. Cascaded child deletions do not generate individual activities;
  the explicitly deleted project or task has its own deletion activity.
- Migration `0008_create_activity_logs` follows
  `0007_create_task_status_history`. Apply it with `alembic upgrade head`;
  Docker startup applies it automatically. Existing operations are not
  backfilled. Downgrading to 0007 removes the activity table and its data.

Activity Logs are a simple application-level history, not a tamper-proof audit
archive. Direct SQL writes bypass recording. There is no automatic retention
cleanup or activity filtering beyond workspace and limit/offset. Offset pages
can shift when new activities arrive between requests.

Tests cover the recorded operations, actor attribution, deletion retention,
automatic unassignments, unchanged updates, pagination and timestamp ties,
authentication, current roles, workspace isolation, safe response fields,
and transaction rollback, including a rejected activity insert.

Activity logs are covered by 22 integration tests.
Database migrations, Docker startup, and API access
have been verified.
