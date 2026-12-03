# Architecture Notes

These notes describe the current implementation, not a future design. The
application is a modular monolith with modules grouped by responsibility.
FastAPI handles HTTP; separate Celery Worker and Beat processes handle scheduled
maintenance. PostgreSQL owns persistent data; Redis provides caching, counters,
the task broker, and ephemeral project Pub/Sub notifications.

## HTTP request flow

1. [`create_app()`](../app/main.py#L27) configures the application lifespan,
   versioned router, and centralized exception handlers.
2. [`api_router`](../app/api/v1/router.py) registers the version 1 routers under
   `/api/v1`.
3. A route validates path, query, and JSON input with FastAPI and Pydantic.
   For example, [`list_projects()`](../app/api/v1/projects.py#L69) parses
   filters and calls `ProjectService.list_for_user()`.
   Login, registration, and refresh run an IP rate-limit dependency before
   calling their authentication service; rejected attempts never reach it.
4. Protected routes use
   [`get_current_active_user()`](../app/dependencies/auth.py#L18) to validate a
   bearer token and load the current active account.
5. Services enforce business rules and transaction boundaries. Repositories
   issue SQLAlchemy queries and return ORM records. Project/task list services
   check current access before reading Redis, validate cached pages, and query
   the repository only on a miss. These services return explicit page schemas.
6. Routes shape explicit response schemas rather than returning ORM objects
   directly. Password hashes and token-version fields are not public fields.

The database engine and session factory live in
[`app/core/database.py`](../app/core/database.py). The
[`get_db()` dependency](../app/dependencies/database.py#L10) yields one
synchronous session per request and always closes it. It does not commit
implicitly.

## Main layers

| Layer | Responsibility | Example |
| --- | --- | --- |
| API routes | HTTP paths, status codes, dependencies, and response schemas | [`projects.py`](../app/api/v1/projects.py), `list_projects()` |
| Schemas | Validate request data and define safe response shapes | [`project.py`](../app/schemas/project.py), `ProjectCreate` |
| Services | Business rules, authorization rechecks, and transactions | [`project.py`](../app/services/project.py), `ProjectService` |
| Repositories | Parameterized SQLAlchemy statements and persistence operations | [`project.py`](../app/repositories/project.py), `ProjectRepository.list_accessible()` |
| Models | Tables, foreign keys, checks, indexes, and ORM relationships | [`project.py`](../app/models/project.py), `Project` |
| Core/dependencies | Settings, database lifecycle, errors, authentication, and reusable access checks | [`security.py`](../app/core/security.py), [`permissions.py`](../app/dependencies/permissions.py) |

This separation keeps routes small: an API handler translates HTTP input into a
service call, while the repository does not decide whether a user is allowed to
perform a business operation.

## Database relationships

The Alembic migrations are the schema source of truth. The SQLAlchemy models
describe these relationships:

```text
User 1--* WorkspaceMember *--1 Workspace 1--* Project
Project 1--* ProjectMember *--1 WorkspaceMember
Project 1--* Task 1--* Comment
User 1--* Task (assignee and creator)
User 1--* Comment (author)
```

- `WorkspaceMember` joins users and workspaces and stores the workspace role.
  Its primary key prevents duplicate memberships; a partial unique index allows
  at most one owner per workspace.
- `ProjectMember` grants project access without introducing project-level
  roles. Composite foreign keys tie its project and workspace membership to the
  same workspace.
- `Task` stores both `workspace_id` and `project_id`. A composite foreign key
  ensures the project belongs to that workspace. `assigned_to` is nullable.
- `Comment` belongs to a task and records its author. Deleting a task cascades
  to its comments; deleting a user who is a historical author is restricted.
- Workspace deletion cascades through workspace-owned projects, tasks, and
  comments, but does not delete user accounts. Removing a membership also
  removes that user's project assignments in that workspace and clears task
  assignments that are no longer valid.

Database constraints protect invariants even if writes race or bypass request
validation. Services handle rules that depend on current roles or multiple
records, such as whether a user is eligible for a task assignment.

## Authentication and authorization

Passwords are hashed with pwdlib's recommended Argon2id hasher in
[`app/core/security.py`](../app/core/security.py). The unknown-user login path
performs a dummy verification so the response does not disclose whether an
email exists.

The API issues short-lived HS256 access tokens with subject, issued-at,
expiration, issuer, audience, and token-version claims. The
[`decode_access_token()`](../app/core/security.py#L56) helper validates the
signature and required claims. `get_current_active_user()` then checks that the
account is active and that the token version still matches the database. A
password change increments that version, invalidating earlier access tokens.
Workspace roles are deliberately not stored in tokens.

Authorization is checked against current database records:

- `workspace_role_required()` in
  [`app/dependencies/permissions.py`](../app/dependencies/permissions.py)
  checks current workspace membership and role.
- [`lock_workspace_and_actor()`](../app/services/workspace_access.py#L41)
  reloads and locks the workspace and actor membership inside write
  transactions.
- [`require_project_access()`](../app/services/project_access.py#L21) grants
  owners/admins access to all projects in their workspace and members access
  only to assigned projects.
- [`require_task_access()`](../app/services/task_access.py#L26) verifies the
  complete workspace/project/task path before loading a task.
- Members can change status only on tasks assigned to themselves. Owners and
  admins can manage tasks within their workspace.
- A user may create a comment on an accessible task, but only its author may
  edit or delete it. Current access to the parent task is still required.

Inaccessible workspace, project, and task identifiers are hidden with 404
responses where appropriate. Filtering and pagination remain inside the
authorized workspace/project query, so counts do not include out-of-scope
records.

## Transaction management

Write services use explicit `with session.begin():` blocks. The session
dependency only manages session creation and cleanup; it does not decide when
to commit. This makes the unit of work visible at the service method that owns
the business operation.

For workspace mutations, services lock the workspace before locking the actor's
membership and dependent rows. Project, task, and comment writes follow the
same parent-before-child pattern. Rechecking authorization while holding these
locks prevents a concurrent role change or membership removal from authorizing
a stale write. Database unique constraints remain the final protection against
duplicate membership and assignment races.

Integration tests use a separate PostgreSQL database. Each request in a test is
bound to a rollback-only outer transaction, with savepoints allowing application
services to use their normal transaction blocks without persisting test data.
SQLite is not used as a substitute.

## Optional Redis cache

[`ResponseCache`](../app/core/cache.py) owns one synchronous redis-py pool per
application, with bounded connect/socket timeouts, no retries, and lifespan
cleanup. Request sessions carry that component in `session.info`; standalone
service calls without it bypass caching, including invalidation. Standalone
writes should supply the component to invalidate HTTP list pages immediately;
otherwise they rely on TTL, like direct SQL. Redis does not determine readiness.

Only serialized project/task pages are cached. Keys contain workspace/project,
user identity, and a digest of every filter, search, ordering, and pagination
parameter. Project lists also fingerprint the current database role and member
project assignments. Task lists always recheck project access. Authorization
and authentication decisions remain in PostgreSQL, including for cache hits.

Business services replace a workspace's random generation after their existing
write transaction commits. Membership operations cover visibility and automatic
task unassignments. Unrelated workspaces are unaffected. A reader captures the
generation before loading list data and writes only that generation, so a racing
invalidation makes its old fill unreachable. Page TTL defaults to 60 seconds;
generation markers live twice as long and are recreated randomly after expiry.

Redis exceptions and corrupt entries fall back to PostgreSQL; logs omit URLs,
keys, credentials, and payloads. Successful commits remain successful when
invalidation fails. The PostgreSQL-commit/Redis-invalidation gap and missed
invalidations during an outage can temporarily serve stale pages until TTL
expiry. Direct SQL changes bypass invalidation. This is an optional optimization,
without a distributed transaction or durable retry mechanism. Redis tests use
real Redis with unique namespaces and remove only their own keys.

## Redis authentication rate limits

[`RateLimiter`](../app/core/rate_limit.py) is a synchronous application-scoped
component, used by the [auth dependency](../app/dependencies/rate_limit.py).
Login, registration, and refresh have independent per-IP limits of 10, 5, and
30 requests per 60 seconds. `RATE_LIMIT_ENABLED`, `RATE_LIMIT_WINDOW_SECONDS`,
`RATE_LIMIT_LOGIN_REQUESTS`, `RATE_LIMIT_REGISTER_REQUESTS`, and
`RATE_LIMIT_REFRESH_REQUESTS` configure them; window and limits must be positive.
`CACHE_ENABLED` does not affect limiting.

One Lua call atomically increments a counter, sets its fixed-window expiration,
and reads remaining milliseconds. The first request starts the window; later
attempts do not extend it. Exceeding the limit raises the centralized application
error with HTTP 429, `RATE_LIMIT_EXCEEDED`, and `Retry-After` seconds rounded up
from TTL. Successful/failed attempts reaching the dependency count, including
field validation errors; malformed JSON rejected beforehand does not. Logout,
health/readiness, docs, and business routes do not use this dependency.

Keys use the separate `projectflow:rate-limit:v1` namespace, endpoint name, and
client IP digest. No request bodies, email addresses, passwords, or tokens enter
keys or logs. ASGI supplies the client address; raw forwarding headers are
ignored. Default Docker/local commands disable proxy headers. A reverse-proxy
deployment must explicitly configure Uvicorn proxy headers and a trusted IP
list, restrict direct backend access, and avoid wildcard trust. Otherwise users
behind a proxy share its IP counter.

Cache and limiter each own a pool built by the same
[Redis connection helper](../app/core/redis.py): 20 connections, 0.2-second
connect/socket timeouts, no retries, and lifespan cleanup. Failures log a generic
warning and fail open without changing PostgreSQL auth. Recovery resumes
counters; attempts during outages are uncounted. Redis is not a readiness
dependency, and local Redis restarts reset these ephemeral counters. Production
may require a stricter failure policy.

Fixed windows permit boundary bursts approaching twice the limit. Shared NATs
may affect legitimate users; IP rotation and distributed brute force need
additional defenses. Real Redis tests use unique namespaces and cover concurrent
requests and recovery. Unrelated tests disable the limiter.

## Background processing

[`celery_app`](../app/core/celery_app.py) configures standalone Worker and Beat
services using the backend image. They wait for backend health, which follows
successful migrations. FastAPI does not start Celery and worker availability does
not determine API readiness. Broker messages use Redis database 1 and the
`projectflow:celery:` prefix; cache/rate-limit keys default to database 0. Only
JSON is accepted and no result backend is enabled. Logical databases separate
keys, not permissions; broker access is trusted.

Beat publishes [`cleanup_refresh_tokens`](../app/tasks/refresh_tokens.py) every
3600 seconds. `CELERY_BROKER_URL`, `REFRESH_TOKEN_CLEANUP_ENABLED`,
`REFRESH_TOKEN_CLEANUP_INTERVAL_SECONDS`, and `REFRESH_TOKEN_RETENTION_DAYS`
configure it. Disabling cleanup removes its schedule and makes deliveries no-ops.
Only one Beat instance should own a schedule. Its local schedule file is ephemeral
across container recreation. The README includes the manual enqueue command.

Each task opens/closes its own `SessionLocal`. The
[`cleanup service`](../app/services/refresh_token_cleanup.py) owns a transaction:
select at most 100 candidate families, lock parent users in ID order with
`FOR UPDATE SKIP LOCKED`, recheck expiry, and delete complete chains. The
[repository](../app/repositories/refresh_token.py) groups by `(user_id, family_id)`
and requires `max(expires_at) < now_utc - retention` (7 days by default). Locks
follow authentication's user-before-token order. Busy users are deferred;
duplicate/concurrent jobs cannot split active chains. Active/recent families
retain all reuse-detection records; users/business data are unaffected.

The batch commits atomically or rolls back. Statement/lock timeouts are 10/1
seconds. Transient PostgreSQL failures retry at most three times with 5/10/20
second backoff. Other failures stop. Logs report counts and generic errors without
sensitive exception details. Prefork children reset inherited database pools and
dispose them at shutdown. Large backlogs need multiple batches, and one very
large family may still require tuning.

Late acknowledgement and worker-loss redelivery permit duplicates; execution is
not exactly once. JSON jobs carry no credentials or personal/token data. Linux
prefork execution has 30/40-second soft/hard limits and a 300-second Redis visibility
timeout. Broker connect/socket timeouts are 1 second; connection/publish retries
are bounded to three. Outages can prevent delivery or stop workers after retry
exhaustion; operators restart stopped processes after recovery. PostgreSQL keeps
eligible rows for subsequent runs. Development Redis can lose messages on restart;
there is no durable missed-run replay or result history. Production needs durable
broker storage and monitoring.

Tests use PostgreSQL for retention/rollback/concurrency and a real separate Celery
process with a random queue and fresh test database for delivery/idempotence.
They never enqueue cleanup against development data.

## Assignment email notifications

[`TaskService`](../app/services/task.py) enqueues notifications after a successful
create-with-assignee or changed assignment transaction. Unassignment, unchanged
assignments, other updates, failed authorization/validation, and rollback do not
enqueue. The [publisher](../app/core/notifications.py) sends only task/recipient
UUIDs, disables publish retries on the request path, and catches broker failures
with a generic warning so committed business operations remain successful.

The [Celery task](../app/tasks/notifications.py) opens/closes an independent
`SessionLocal`. The [notification service](../app/services/notifications.py) loads
current data inside a read transaction and requires an active recipient, matching
assignee, workspace membership, and the existing project visibility rules.
Obsolete jobs are skipped. SMTP runs after that transaction and outside HTTP.

The reusable [SMTP service](../app/core/email.py) uses stdlib `smtplib` and
`EmailMessage`, validated addresses, injection-safe headers, plain text, verified
SSL/STARTTLS, and bounded socket timeouts. Only task title/project name enter the
body. Descriptions, comments, passwords, and tokens are excluded. SMTP credentials
are secret settings; logs omit recipients, content, and exception details.

`EMAIL_NOTIFICATIONS_ENABLED` defaults off standalone and on in Compose. The
`SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `SMTP_FROM_EMAIL`,
`SMTP_STARTTLS`, `SMTP_SSL`, and `SMTP_TIMEOUT_SECONDS` settings configure delivery.
Credentials must be paired and use TLS; SSL and STARTTLS are mutually exclusive.
Compose uses internal Mailpit SMTP port 1025 with no forwarding and publishes
only its UI at `127.0.0.1:8025`. Mailpit does not affect API readiness.

Transient network/SMTP 4xx failures retry up to three times with 5/10/20-second
backoff and fresh authorization checks. Authentication, configuration, permanent
recipient, and SMTP 5xx failures stop. Database/other unexpected errors stop with
a generic failure. Existing Celery execution limits and late acknowledgements
apply. Retries/redelivery or ambiguous SMTP acceptance can duplicate messages.

There is no outbox: commit-to-publish crashes and broker outages can lose jobs,
while an ambiguous publish failure may already have queued one. The database
check cannot be atomic with SMTP; access may change immediately afterwards.
Reassignment back to a previous recipient can make an old job appear current.
There is no exactly-once guarantee or durable notification ledger. Tests cover
transactions, current visibility, payload/log secrecy, SMTP validation and retries;
delivery verification uses isolated PostgreSQL, Redis, Celery, and Mailpit resources.

## Project WebSocket notifications

The [WebSocket router](../app/api/v1/realtime.py) exposes a receive-only project
subscription alongside REST. [RealtimeConnections](../app/core/realtime.py)
accepts an access JWT in the initial `auth` message (bounded timeout), or a
Bearer handshake header. URL query parameters are rejected. After authorization
and the Redis subscription acknowledgement, `ready` confirms the connection.
No resource data or business commands travel from clients through this channel.

[Subscription authorization](../app/services/realtime.py) reuses JWT validation
and repositories for active accounts, token versions, workspace membership and
project visibility. Each check uses a fresh short transaction in a thread pool,
before every event and periodically during idle time. Owners/admins retain
workspace-wide project visibility; members require project assignments. Expired
credentials, password changes and current access revocation close the socket.
The check-to-network-send race cannot be eliminated without holding database
locks across network operations. No session is retained by a connection.

Task/comment services call the [publisher](../app/core/events.py) after their
explicit commit, alongside existing activity logging, history, cache invalidation
and assignment emails. A shared synchronous Redis pool publishes only validated
[identifier envelopes](../app/schemas/realtime.py). Automatic membership-related
unassignments and cascades do not emit individual socket events. Direct service
callers must attach the optional publisher to `session.info`, as the request
database dependency does; direct SQL does not emit events.

Each connection uses a project/workspace channel, an asynchronous redis-py
subscription, a receiver that rejects client application messages, and an idle
authorization/Redis health watcher. These coroutines are supervised and cancelled
together. There are no application event queues; sends have a two-second timeout.
Redis pools, subscriptions and coroutines are released on disconnect/shutdown,
including ASGI cancellation. Pool capacity bounds subscriptions; the Docker
WebSocket transport also bounds frames/queues. Invalid or wrong-scope Redis
events are ignored with generic warnings. Publishing and subscriptions are
independent of response caching and authentication rate limiting.

Redis connection failures close sockets with `1013`; clients reconnect with
backoff/jitter, authenticate again and reload REST state after `ready`. REST
availability/readiness is independent. Pub/Sub has no durable storage or replay,
and logical Redis databases do not isolate its channels. Channels contain
workspace/project UUIDs and use a separate namespace; deployments must isolate
environments and protect Redis access. Separate API instances need shared JWT
configuration. There is no ordering guarantee across concurrent publishers,
outbox, or exactly-once delivery. The commit-to-publish gap, outages and crashes
can lose events; clients must tolerate duplicates and reload current data.
Configuration, close codes, supported types and an executable client example are
documented in the [README](../README.md#project-websocket-updates).

## Engineering trade-offs

- Synchronous SQLAlchemy sessions and synchronous database handlers match the
  assessment requirements and avoid async database complexity.
- PostgreSQL constraints enforce structural rules; services enforce
  context-dependent business rules. This duplicates some validation
  intentionally so invalid data is rejected at both boundaries.
- Project and task searches use literal, case-insensitive substring matching
  with allowlisted sort columns. No trigram extension/index is installed;
  ordinary B-tree indexes do not speed up arbitrary substring searches.
- Access tokens use token-version checks against the database. Refresh tokens
  are stored as hashes and rotate within independent login families. Logout
  revokes a refresh family; existing access JWTs remain valid until expiry.
  Password changes invalidate access JWTs and revoke all refresh sessions under
  the same user row lock used for token issuance. Email verification, password
  recovery and MFA are outside the current scope.
- Project and task statuses permit any valid transition. A workflow state
  machine is not part of this implementation.
