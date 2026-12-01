# ProjectFlow API

ProjectFlow API is a team and project management platform. The current feature
set includes account registration and login, workspaces and role-based access,
projects, tasks, comments, and PostgreSQL-backed filtering and pagination.
The application is a modular monolith intended as a practical backend
assessment, not a production-ready hosted service.

The interactive API reference is available at
[http://localhost:8000/docs](http://localhost:8000/docs) after startup.

## Technology stack

- Python 3.11+
- FastAPI and Pydantic v2 / Pydantic Settings
- SQLAlchemy 2.0 synchronous sessions
- PostgreSQL with psycopg 3
- PyJWT access tokens and Argon2id password hashing with pwdlib
- Alembic
- Docker and Docker Compose
- Pytest and Ruff

## Architecture

The application is a modular monolith. `app/api` owns versioned HTTP routes;
`app/core` contains configuration, database infrastructure, errors, logging,
and security primitives. Pydantic request/response schemas define public
contracts, API routes delegate business rules and transaction boundaries to
services, and repositories encapsulate SQLAlchemy queries. Workspace and
project membership are association models; workspace roles, project access,
task assignees, and comment authorship are checked against PostgreSQL rather
than JWT claims. See the [architecture notes](docs/architecture.md) for the
request flow, database relationships, and transaction boundaries.

The database dependency creates one synchronous SQLAlchemy session per request
and always closes it. Route/service code owns transactions: write operations
should use an explicit `with session.begin():` boundary; read-only operations
do not commit. The dependency does not commit implicitly. Alembic is the sole
schema management mechanism. Revisions `0004_create_projects`,
`0005_create_tasks`, and `0006_create_comments` add project assignments, scoped
tasks, and task comments without rewriting prior migration history.

Passwords are hashed using pwdlib's recommended Argon2id configuration.
Unknown login emails perform a dummy hash verification and all invalid or
inactive credentials return the same response. Email addresses are stripped
and case-folded before persistence; a PostgreSQL unique constraint resolves
concurrent duplicate registrations safely.

Access tokens use HS256 with `sub`, `iat`, `exp`, `iss`, `aud`, and `tv`
(token-version) claims. The API validates the signature, claims, issuer,
audience, expiration, active state, and current token version for each
authenticated request. Password changes update the hash and increment
`token_version` in one transaction, revoking all previously issued access
tokens. Tokens contain no workspace roles or permissions.

`GET /api/v1/health` reports process health. `GET /api/v1/ready` runs `SELECT 1`
and returns 503 if PostgreSQL is unavailable. Errors use one JSON envelope.
Validation responses omit submitted input and validator context, and unexpected
errors are logged with a generic message so exception text is not logged.
Uvicorn access logging is disabled to avoid logging sensitive query strings.

## Project structure

```text
app/
  api/v1/          Versioned health, auth, user, workspace, project, member, task, and comment routes
  core/            Settings, database, errors, logging, password/JWT helpers
  dependencies/    Database session, bearer auth, and workspace permissions
  models/          User, Workspace, WorkspaceMember, Project, ProjectMember, Task, Comment
  repositories/    User, workspace, project, membership, task, and comment queries
  schemas/         Authentication, user, workspace, project, member, task, and comment contracts
  services/        Auth, user, workspace, project, membership, task, and comment rules
tests/             Foundation and PostgreSQL integration tests
alembic/            Migration environment and versioned schema history
docs/               Architecture and design notes
```

## Database relationships

| Record | Relationship and integrity rule |
| --- | --- |
| User | Can belong to many workspaces through `workspace_members`; creator and comment-author references are retained for audit/history. Task assignments are nullable and are cleared when access is revoked. |
| Workspace | Has one or more memberships and owns its projects. A partial unique index allows at most one owner. |
| Workspace member | Joins one user to one workspace with `owner`, `admin`, or `member` role. |
| Project | Belongs to one workspace and has project assignments, tasks, and a creator. |
| Project member | Joins a project to a workspace member. Composite foreign keys prevent cross-workspace assignments. |
| Task | Belongs to a project in the same workspace; an optional assignee must be a user. |
| Comment | Belongs to a task and has a user author. Deleting a task deletes its comments; deleting an author is restricted. |

Foreign-key behavior is intentional: deleting a workspace cascades its projects
and memberships, project deletion cascades tasks and assignments, and task
deletion cascades comments. These cascades do not delete user accounts.

## Windows PowerShell: local setup

Run these commands from the repository root. Python 3.11 or newer and
PostgreSQL must be installed locally.

```powershell
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -e ".[dev]"
Copy-Item .env.example .env
```

If PowerShell blocks activation, use the venv interpreter directly:

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

Set `DATABASE_URL` in `.env` to the local PostgreSQL connection string. In
development, an unset `JWT_SECRET` is generated temporarily for the process;
all tokens signed with it become invalid after restart. Set a long random secret
if you want stable local tokens. Apply migrations and launch the API:

```powershell
.\.venv\Scripts\alembic.exe upgrade head
.\.venv\Scripts\uvicorn.exe app.main:app --host 127.0.0.1 --port 8000 --no-access-log
```

Open [http://localhost:8000/docs](http://localhost:8000/docs),
[http://localhost:8000/redoc](http://localhost:8000/redoc), or
[http://localhost:8000/api/v1/health](http://localhost:8000/api/v1/health).

## Docker startup

Docker Compose has safe local-only defaults for the database and starts the
backend only after PostgreSQL passes its health check. The backend runs
`alembic upgrade head` before Uvicorn and has its own readiness health check.
The database port is bound to the host loopback interface; the default
credentials are for local development only. Do not expose this port to a
network without configuring a unique password and restricting network access.
No `.env` file is required for the default local startup:

```powershell
docker compose up --build
```

Set `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_PORT`,
`BACKEND_PORT`, `JWT_SECRET`, and application settings in `.env` to override
the Compose defaults. In development, Compose can start without `JWT_SECRET`;
the API generates a temporary one, so tokens become invalid after a restart.
Non-development environments require an explicitly configured secret. Generate
one locally with:

```powershell
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

`.env.example` contains local development examples only. Never use sample
database credentials or an ephemeral JWT secret in production.

Stop the containers with `Ctrl+C`; run `docker compose down` to stop and remove
the containers while preserving the PostgreSQL volume.

## Environment variables

| Variable | Default | Description |
| --- | --- | --- |
| `APP_NAME` | `ProjectFlow API` | OpenAPI application title |
| `APP_VERSION` | `0.1.0` | Application/OpenAPI version |
| `ENVIRONMENT` | `development` | Deployment environment label |
| `DATABASE_URL` | local PostgreSQL URL | SQLAlchemy PostgreSQL URL using psycopg 3 |
| `DEBUG` | `false` | FastAPI debug mode |
| `LOG_LEVEL` | `INFO` | Standard logging level |
| `JWT_SECRET` | ephemeral in development | Secret of at least 32 UTF-8 bytes for HS256 |
| `JWT_ISSUER` | `projectflow-api` | Required access-token issuer |
| `JWT_AUDIENCE` | `projectflow-client` | Required access-token audience |
| `ACCESS_TOKEN_LIFETIME_MINUTES` | `30` | Positive access token lifetime |
| `POSTGRES_DB` | `projectflow` | Compose PostgreSQL database |
| `POSTGRES_USER` | `projectflow` | Compose local database user |
| `POSTGRES_PASSWORD` | `projectflow` | Compose local-only password |
| `POSTGRES_PORT` | `5432` | Host port for PostgreSQL, bound to `127.0.0.1` |
| `BACKEND_PORT` | `8000` | Host port mapped to the backend container |
| `TEST_DATABASE_URL` | unset | PostgreSQL integration-test URL; must target a separate database ending in `_test` |

`DATABASE_URL` is used by the application and Alembic. In Docker Compose it is
constructed using the database service name `db`.

## Alembic migrations

The initial `0001_initial` revision is empty. `0002_create_users` creates the
user table; `0003_create_workspaces` adds workspaces and constrained workspace
memberships; `0004_create_projects` adds projects and project assignments;
`0005_create_tasks` adds scoped tasks and their indexes; `0006_create_comments`
adds task comments. Tasks reference a project using the composite
`(workspace_id, project_id)` foreign key and are
deleted when that project is deleted. Downgrade revision 0005 removes only the
task table and its indexes. Revision 0006 stores comments with a cascading task
foreign key and a restrictive author foreign key so historical authorship is
preserved. Revision 0004 includes status/date/length checks, workspace-scoped
listing indexes, and composite foreign keys that make cross-workspace
assignments impossible. Run all migrations with:

```powershell
.\.venv\Scripts\alembic.exe upgrade head
```

For later model changes, create and review an Alembic revision before applying
it:

```powershell
.\.venv\Scripts\alembic.exe revision --autogenerate -m "describe schema change"
.\.venv\Scripts\alembic.exe upgrade head
```

`Base.metadata.create_all()` is not used. All schema changes must be managed
through Alembic revisions.

## Tests and linting

The health checks use controlled session stand-ins. Authentication, workspace,
project, task, and comment tests use PostgreSQL and apply Alembic migrations to
a separate database whose name must end in `_test`. They never use SQLite.
Request tests roll back their database transaction; concurrency tests use
uniquely named records and explicitly remove them afterward. Coverage includes
project/task filtering, literal search, sorting, pagination, authorization and
workspace/project isolation; database constraints; duplicate assignment races;
workspace-membership cascade; workspace-removal/project-write locking; task
authorization and assignment cleanup; comment validation, pagination, and
author permissions; cascade behavior; and concurrent access revocation. Do not point
`TEST_DATABASE_URL` at a development or production database. Start the
isolated Compose test database:

```powershell
docker compose --profile integration-test up -d test-db
$env:TEST_DATABASE_URL = "postgresql+psycopg://projectflow_test:projectflow_test_only@127.0.0.1:5433/projectflow_test"
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\python.exe -m pytest --cov=app --cov-report=term-missing
.\.venv\Scripts\ruff.exe check .
.\.venv\Scripts\ruff.exe format --check .
```

Pytest validates that this URL targets PostgreSQL, uses a distinct database,
and ends in `_test`; it applies all Alembic migrations before integration
tests run. When finished, clear the variable and remove only the test service:

```powershell
Remove-Item Env:TEST_DATABASE_URL
docker compose --profile integration-test rm -sf test-db
```

The coverage command reports measured application coverage and missing lines;
it does not impose a percentage threshold.
[GitHub Actions](.github/workflows/ci.yml) runs lint, formatting, the
PostgreSQL-backed test suite with coverage, and an Alembic metadata check.

The test database service has no persistent volume and is isolated from the
normal application database service.

To check schema drift and exercise the new migration's downgrade/upgrade cycle,
temporarily point Alembic at this disposable test database (restore any prior
`DATABASE_URL` before running Pytest, whose safety check requires a distinct URL):

```powershell
$previousDatabaseUrl = $env:DATABASE_URL
$env:DATABASE_URL = "postgresql+psycopg://projectflow_test:projectflow_test_only@127.0.0.1:5433/projectflow_test"
try {
    .\.venv\Scripts\alembic.exe check
    if ($LASTEXITCODE -ne 0) { throw "Alembic metadata check failed" }
    .\.venv\Scripts\alembic.exe downgrade 0005_create_tasks
    if ($LASTEXITCODE -ne 0) { throw "Migration downgrade failed" }
    .\.venv\Scripts\alembic.exe upgrade head
    if ($LASTEXITCODE -ne 0) { throw "Migration upgrade failed" }
} finally {
    if ($null -eq $previousDatabaseUrl) {
        Remove-Item Env:DATABASE_URL -ErrorAction SilentlyContinue
    } else {
        $env:DATABASE_URL = $previousDatabaseUrl
    }
}
```

## Authentication API

| Method | Path | Purpose |
| --- | --- | --- |
| `POST` | `/api/v1/auth/register` | Register with `email`, `full_name`, and a 12–128 character password. Returns 201 and a safe user profile; duplicate emails return 409. |
| `POST` | `/api/v1/auth/login` | Verify email/password and return an access token. Invalid credentials and inactive accounts return the same 401 response. |
| `GET` | `/api/v1/users/me` | Return the authenticated user's profile. |
| `PATCH` | `/api/v1/users/me` | Update `email` and/or `full_name`; protected/unknown fields are rejected. |
| `POST` | `/api/v1/users/me/change-password` | Verify `current_password`, set `new_password`, and revoke existing access tokens. |
| `POST` | `/api/v1/workspaces` | Create a workspace; creator is assigned the owner role atomically. |
| `GET` | `/api/v1/workspaces` | List only the caller's workspaces and current role. |
| `GET` | `/api/v1/workspaces/{workspace_id}` | Get workspace details as a current member. |
| `PATCH` | `/api/v1/workspaces/{workspace_id}` | Update name/description; owner only. |
| `DELETE` | `/api/v1/workspaces/{workspace_id}` | Delete workspace and its memberships; owner only. |
| `GET` | `/api/v1/workspaces/{workspace_id}/members` | List safe member profiles; members only. |
| `POST` | `/api/v1/workspaces/{workspace_id}/members` | Add an existing active user by email; owner/admin rules apply. |
| `PATCH` | `/api/v1/workspaces/{workspace_id}/members/{user_id}` | Change a non-owner's role; owner only. |
| `DELETE` | `/api/v1/workspaces/{workspace_id}/members/{user_id}` | Remove a member according to role; owner/admin rules apply. |
| `POST` | `/api/v1/workspaces/{workspace_id}/projects` | Create a project; owner/admin only. |
| `GET` | `/api/v1/workspaces/{workspace_id}/projects` | Paginated list; members see assigned projects only. |
| `GET` | `/api/v1/workspaces/{workspace_id}/projects/{project_id}` | Read a project in its workspace; members must be assigned. |
| `PATCH` | `/api/v1/workspaces/{workspace_id}/projects/{project_id}` | Partially update name, description, or dates; owner/admin only. |
| `PATCH` | `/api/v1/workspaces/{workspace_id}/projects/{project_id}/status` | Change to any supported status; owner/admin only. |
| `DELETE` | `/api/v1/workspaces/{workspace_id}/projects/{project_id}` | Delete project and its project assignments; owner/admin only. |
| `GET` | `/api/v1/workspaces/{workspace_id}/projects/{project_id}/members` | List safe assigned-user profiles if the project is readable. |
| `POST` | `/api/v1/workspaces/{workspace_id}/projects/{project_id}/members` | Assign an active workspace member; owner/admin only. |
| `DELETE` | `/api/v1/workspaces/{workspace_id}/projects/{project_id}/members/{user_id}` | Remove project assignment only; owner/admin only. |
| `POST` | `/api/v1/workspaces/{workspace_id}/projects/{project_id}/tasks` | Create a task; owner/admin only. |
| `GET` | `/api/v1/workspaces/{workspace_id}/projects/{project_id}/tasks` | List tasks in a readable project; paginated. |
| `GET` | `/api/v1/workspaces/{workspace_id}/projects/{project_id}/tasks/{task_id}` | Read a task only through its workspace and project. |
| `PATCH` | `/api/v1/workspaces/{workspace_id}/projects/{project_id}/tasks/{task_id}` | Update title, description, or due date; owner/admin only. |
| `DELETE` | `/api/v1/workspaces/{workspace_id}/projects/{project_id}/tasks/{task_id}` | Delete one task; owner/admin only. |
| `PATCH` | `/api/v1/workspaces/{workspace_id}/projects/{project_id}/tasks/{task_id}/assignment` | Assign or unassign; owner/admin only. |
| `PATCH` | `/api/v1/workspaces/{workspace_id}/projects/{project_id}/tasks/{task_id}/status` | Change status; owner/admin or the assigned member. |
| `PATCH` | `/api/v1/workspaces/{workspace_id}/projects/{project_id}/tasks/{task_id}/priority` | Change priority; owner/admin only. |
| `POST` | `/api/v1/workspaces/{workspace_id}/projects/{project_id}/tasks/{task_id}/comments` | Create a comment as the authenticated author. |
| `GET` | `/api/v1/workspaces/{workspace_id}/projects/{project_id}/tasks/{task_id}/comments` | List safe, task-scoped comments with pagination. |
| `PATCH` | `/api/v1/workspaces/{workspace_id}/projects/{project_id}/tasks/{task_id}/comments/{comment_id}` | Edit only the original author's comment. |
| `DELETE` | `/api/v1/workspaces/{workspace_id}/projects/{project_id}/tasks/{task_id}/comments/{comment_id}` | Delete only the original author's comment. |

Workspace creation example:

```json
{
  "name": "Engineering",
  "description": "Product engineering team"
}
```

Add an already registered user:

```json
{
  "email": "bob@example.com",
  "role": "member"
}
```

Workspace responses include `current_user_role`; member responses include the
member's safe profile and role. Password fields, token versions, and membership
secrets are not returned.

### RBAC permission matrix

Roles are read from `workspace_members` on every protected request. Tokens do
not carry workspace roles. This means role changes and membership removals take
effect immediately without waiting for token expiry.

Any authenticated user may create a workspace and becomes its initial owner.
The matrix describes permissions after a user is a workspace member.

| Action | Owner | Admin | Member |
| --- | --- | --- | --- |
| View workspace and list members | Yes | Yes | Yes |
| Add a regular member | Yes | Yes | No |
| Add an administrator | Yes | No | No |
| Change a non-owner member role | Yes | No | No |
| Remove a regular member | Yes | Yes | No |
| Remove/change another admin | Yes | No | No |
| Update or delete workspace | Yes | No | No |
| Transfer or remove owner | No | No | No |
| Read projects and tasks | All workspace projects | All workspace projects | Assigned projects only |
| Create, update, or delete projects; manage project assignments | Yes | Yes | No |
| Create, update, or delete tasks; change priority or assignee | Yes | Yes | No |
| Change task status | Any accessible task | Any accessible task | Own assigned tasks in an assigned project |
| Read or create comments on accessible tasks | Yes | Yes | Yes |
| Edit or delete comments | Own comments only | Own comments only | Own comments only |

Adding a member requires an existing active ProjectFlow account. Email
verification and invitation delivery are not part of this stage. Users who are
not members receive the same 404 response for a workspace that is absent or
inaccessible; authenticated members with insufficient privileges receive 403.
Workspace mutation services lock the workspace and re-check the actor's current
membership within the write transaction, so route-level checks are not the sole
authorization boundary. Workspace deletion cascades only workspace membership
records; user accounts remain intact.

### Projects and project memberships

Projects belong to exactly one workspace and preserve their `created_by`
account for audit purposes. Project names are 1–200 characters; descriptions
are optional and limited to 5,000 characters. Start dates and deadlines are
optional, but a deadline cannot precede a start date. Supported statuses are:

| Status | Meaning |
| --- | --- |
| `planning` | Default status before work begins |
| `active` | Work is in progress |
| `completed` | Work is complete |
| `archived` | Project is retained but no longer active |

Any valid status can transition to any other valid status. No additional state
machine is imposed.

`project_members` assigns a user to a project without adding project-level
roles. Composite foreign keys require both the project and the workspace
membership to match the row's `workspace_id`; the database therefore rejects
cross-workspace assignments even if application validation is bypassed. The
assignment primary key prevents duplicates. Removing a workspace membership
cascades that user's assignments only in that workspace. Deleting a project
cascades its assignments; deleting a workspace cascades its projects and
assignments. These deletes never cascade to users or other workspaces.

Project listing filters execute in PostgreSQL and combine with AND semantics.
`total` counts only matching projects the caller may access, before limit and
offset are applied. Owners and admins can list all projects in their workspace;
members see only projects assigned to them, even when they request a different
`member_id`.

| Query parameter | Values / behavior |
| --- | --- |
| `status` | Optional: `planning`, `active`, `completed`, or `archived`. |
| `search` | Optional, 1–100 characters; case-insensitive literal substring of project name. `%`, `_`, and `!` are treated literally. |
| `member_id` | Optional UUID; include projects assigned to this project member. |
| `sort_by` | `created_at` (default) or `deadline`. |
| `sort_order` | `asc` or `desc` (default `desc`). |
| `limit` | Default `20`, maximum `100`. |
| `offset` | Default `0`, must be non-negative. |

Default ordering remains `created_at DESC, id DESC`. The UUID tie-breaker uses
the requested direction for all sort options. Null deadlines sort last for
both ascending and descending order. Invalid enum values, UUIDs, search lengths,
or pagination bounds return HTTP 422.

Examples:

```text
GET /api/v1/workspaces/{workspace_id}/projects?status=active&search=mobile
GET /api/v1/workspaces/{workspace_id}/projects?member_id={user_uuid}&sort_by=deadline&sort_order=asc
GET /api/v1/workspaces/{workspace_id}/projects?status=active&search=mobile&member_id={user_uuid}&limit=10&offset=10
```

Existing indexes cover workspace/status, workspace/creation-time, and
workspace/deadline access, while project-member indexes support workspace/user
assignment lookups. No migration was needed. B-tree indexes do not accelerate
arbitrary `%substring%` search; a trigram extension/index is deferred until
query volume justifies that operational cost.

Example project creation:

```json
{
  "name": "Mobile release",
  "description": "Prepare the next mobile release",
  "status": "planning",
  "start_date": "2026-12-10",
  "deadline": "2027-01-20"
}
```

Example paginated response:

```json
{
  "items": [
    {
      "id": "00000000-0000-0000-0000-000000000001",
      "workspace_id": "00000000-0000-0000-0000-000000000002",
      "created_by": "00000000-0000-0000-0000-000000000003",
      "name": "Mobile release",
      "description": "Prepare the next mobile release",
      "status": "planning",
      "start_date": "2026-12-10",
      "deadline": "2027-01-20",
      "created_at": "2026-12-01T14:00:00Z",
      "updated_at": "2026-12-01T14:00:00Z"
    }
  ],
  "total": 1,
  "limit": 20,
  "offset": 0
}
```

Project membership accepts a registered workspace-member UUID:

```json
{
  "user_id": "00000000-0000-0000-0000-000000000004"
}
```

Owners and admins can read all projects in their workspace without being
separately assigned. Members can list/read only assigned projects; inaccessible
or cross-workspace project IDs return 404. Project mutations and assignment
management are limited to owners/admins. Workspace roles are re-read from the
database for every request, so role changes and removals take effect for
existing JWTs.

Project writes use a consistent lock order: workspace row, actor workspace
membership, project row, then dependent membership rows. Rechecking the actor
inside the transaction serializes project writes with workspace role changes
and member removals. Read queries do not take these write locks and enforce
project assignment access directly in SQL. Project creation and membership
changes are atomic; the database uniqueness constraint is the final defense
against concurrent duplicate assignments.

### Tasks and task assignments

Tasks belong to exactly one project and workspace. Titles are required,
trimmed, limited to 200 characters, and cannot be blank; descriptions are
optional and limited to 5,000 characters. Due dates are optional. New tasks
default to `todo` status and `medium` priority.

Supported statuses: `todo`, `in_progress`, `review`, `done`. Supported
priorities: `low`, `medium`, `high`, `urgent`. Any valid status may transition
to any other valid status; no additional workflow state machine is imposed.

Example task creation:

```json
{
  "title": "Review release notes",
  "description": "Check the final wording",
  "status": "todo",
  "priority": "high",
  "due_date": "2027-01-15",
  "assigned_to": "00000000-0000-0000-0000-000000000004"
}
```

Send `{"assigned_to": null}` to the assignment endpoint to explicitly unassign
a task. The general update endpoint accepts only `title`, `description`, and
`due_date`; status, priority, assignment, project, workspace, and creator fields
cannot be changed there. Task responses include the creator UUID for audit,
but never accept it from the caller.

Task listing filters execute in PostgreSQL and combine with AND semantics.
The list remains scoped to the authorized workspace and project; filters never
grant access to another project or affect the caller's project permissions.
`total` counts only matching tasks in that scoped project before pagination.

| Query parameter | Values / behavior |
| --- | --- |
| `status` | Optional: `todo`, `in_progress`, `review`, or `done`. |
| `priority` | Optional: `low`, `medium`, `high`, or `urgent`. |
| `search` | Optional, 1–100 characters; case-insensitive literal substring of task title. `%`, `_`, and `!` are treated literally. |
| `assigned_to` | Optional UUID; exact assignee match. Omit it to include assigned and unassigned tasks. |
| `sort_by` | `created_at` (default) or `due_date`. |
| `sort_order` | `asc` or `desc` (default `desc`). |
| `limit` | Default `20`, maximum `100`. |
| `offset` | Default `0`, must be non-negative. |

Default ordering remains `created_at DESC, id DESC`. The UUID tie-breaker uses
the requested direction for all sort options. Null due dates sort last for both
ascending and descending order. Invalid enum values, UUIDs, search lengths, or
pagination bounds return HTTP 422. No explicit unassigned-only filter is
provided.

Examples:

```text
GET /api/v1/workspaces/{workspace_id}/projects/{project_id}/tasks?status=in_progress&priority=high
GET /api/v1/workspaces/{workspace_id}/projects/{project_id}/tasks?search=release&assigned_to={user_uuid}&sort_by=due_date&sort_order=asc
GET /api/v1/workspaces/{workspace_id}/projects/{project_id}/tasks?status=review&priority=urgent&search=API&limit=10&offset=10
```

Project `search` filters project names and `member_id` filters project
assignments; task `search` filters task titles and `assigned_to` filters task
assignments. These are independent resource-scoped filters.

Assignees must be active workspace members. A regular member must also have an
explicit project assignment; a workspace owner or admin already has project
access and does not need a separate project assignment. The service validates
these changing authorization facts inside the transaction. PostgreSQL enforces
that each task's `(workspace_id, project_id)` references a project in that
workspace, validates task status and priority values, rejects blank titles,
and cascades project/workspace deletion to tasks. PostgreSQL does not encode the
conditional active-member/project-access assignee rule; task services enforce
it while holding the workspace write lock.

Removing a workspace membership clears that user's assignments only in that
workspace, in the same transaction. Removing an explicit project assignment
clears tasks for that user and project. Demoting an owner/admin to a regular
member clears assignments only in projects where the user lacks explicit
project access. In all cases tasks and their creator audit fields are preserved;
unrelated workspaces are unaffected. Task writes lock the workspace, then the
project, then the task and assignment-dependent rows, and recheck current
database roles before mutating. Membership revocation uses the same workspace
lock, preventing concurrent writes from leaving stale assignments.

Task indexes are scoped to actual access patterns: workspace/project plus
creation time and task ID support default list pagination and project cascades;
workspace/assignee supports scoped reassignment cleanup; and workspace/project
composite indexes cover status, priority, and due-date filters/sorts. A creator
index supports the restrictive user foreign key. Existing project/assignee
indexes support these scoped queries, so no additional migration was warranted.
As with project search, B-tree indexes do not accelerate arbitrary substring
matches; no database extension was added for this stage.

### Task comments

Comments are plain text stored verbatim, including internal whitespace and
line breaks. Content must contain a non-whitespace character and is limited to
5,000 characters. Requests accept `content` only; the server sets `task_id` and
`author_id`. Responses include IDs, content, timestamps, and a minimal author
summary containing only the author's UUID and full name.
The API stores and returns plain text without HTML rendering or sanitization;
clients must escape content when displaying it in an HTML context.

Comment lists are scoped to one task and use database limit/offset pagination
(default limit 20, maximum 100). Results are chronological, with comment UUID
as a stable tie-breaker. The repository joins the author in the listing query
to avoid N+1 reads.

| Comment action | Owner | Admin | Member |
| --- | --- | --- | --- |
| Read/create on an accessible task | Yes | Yes | Yes |
| Edit/delete own comments on an accessible task | Yes | Yes | Yes |
| Edit/delete another user's comment | No | No | No |

Comment access is checked against the current workspace, project, and task on
every request. Being the historical author does not preserve access after a
workspace or project membership is removed; the comment remains stored, but is
unavailable until access is restored. Parent deletion cascades regardless of
author: deleting a task deletes its comments, and deleting a project/workspace
cascades through tasks to comments. Removing membership preserves comments.
Comment author foreign keys use `RESTRICT`, preventing user deletion from
erasing historical authorship; deleting a comment never deletes its author or
parent task.

Comment writes lock the workspace, project, task, then comment, using the
existing workspace transaction boundary. Membership changes use the same
workspace lock, and task deletion is serialized with comment creation, so a
successful write cannot leave an orphaned comment. Read-only listing verifies
the current parent-task access without write locks.

Example request:

```json
{
  "content": "Please review the API contract.\nThe internal line break is kept."
}
```

The same content-only request is used to edit a comment with `PATCH`. A
successful `DELETE` returns `{"status": "deleted"}`.

Example response:

```json
{
  "id": "00000000-0000-0000-0000-000000000010",
  "task_id": "00000000-0000-0000-0000-000000000011",
  "author_id": "00000000-0000-0000-0000-000000000012",
  "content": "Please review the API contract.\nThe internal line break is kept.",
  "created_at": "2026-12-01T14:00:00Z",
  "updated_at": "2026-12-01T14:00:00Z",
  "author": {
    "id": "00000000-0000-0000-0000-000000000012",
    "full_name": "Alex Example"
  }
}
```

Example registration:

```json
{
  "email": "alice@example.com",
  "full_name": "Alice Example",
  "password": "a-long-unique-password"
}
```

Example login response:

```json
{
  "access_token": "<signed JWT>",
  "token_type": "bearer"
}
```

Use the returned token to call a protected endpoint from PowerShell:

```powershell
$login = Invoke-RestMethod -Method Post `
    -Uri "http://localhost:8000/api/v1/auth/login" `
    -ContentType "application/json" `
    -Body (@{
        email = "alice@example.com"
        password = "a-long-unique-password"
    } | ConvertTo-Json)
$headers = @{ Authorization = "Bearer $($login.access_token)" }
Invoke-RestMethod -Uri "http://localhost:8000/api/v1/users/me" -Headers $headers
```

Example profile update:

```json
{
  "full_name": "Alice Updated",
  "email": "alice.new@example.com"
}
```

Example password change:

```json
{
  "current_password": "a-long-unique-password",
  "new_password": "another-long-unique-password"
}
```

Swagger at `/docs` advertises the HTTP Bearer security scheme. Use **Authorize**
and enter the access token (without a `Bearer ` prefix) to call `/api/v1/users/me`.
The token is a short-lived access token only; refresh tokens are not implemented.

## Security assumptions and limitations

- Production and other non-development environments must provide a
  cryptographically secure `JWT_SECRET` of at least 256 bits (32 UTF-8 bytes).
  There is no committed or predictable production key.
- Development's automatic secret is ephemeral and invalidates tokens on process
  restart. Use a generated, private environment variable when stable local
  tokens are needed.
- Passwords are never stored or included in validation errors. Validation
  error output does not echo request input. Login errors do not reveal whether
  an email exists.
- Email uniqueness is enforced in PostgreSQL, including concurrent inserts.
- Email verification, account recovery, refresh tokens, rate limiting, and MFA
  are not implemented.
- Refresh tokens and other features are reserved for later stages.

## Current implementation status and limitations

The implemented scope includes registration/login, profile management,
workspaces and memberships, project/task/comment operations, and scoped
filtering and pagination. The API has 37 operations and six Alembic revisions;
the current PostgreSQL-backed suite contains 86 tests. Re-run the commands in
the testing section for current results rather than relying on these counts.

There are no refresh tokens, email verification, invitation delivery, password
recovery, rate limiting, or multi-factor authentication. Project and task
statuses accept any valid value; there is no workflow transition engine.
Substring search is literal and case-insensitive but is not accelerated by a
trigram index, which may matter for large datasets.
There is no single-token logout endpoint; changing a password invalidates all
previous access tokens.

## Architectural decisions and trade-offs

- Synchronous SQLAlchemy sessions and request-scoped transactions keep the
  transaction model explicit and approachable.
- PostgreSQL constraints enforce invariants that must hold even under
  concurrent requests; services add the contextual authorization checks that
  cannot be represented as simple constraints.
- Workspace roles remain in PostgreSQL, not JWTs, so membership changes apply
  to existing tokens immediately.
- Project and task search use ordinary PostgreSQL `ILIKE` substring queries.
  A trigram index is deferred until measured query volume justifies its extra
  migration and database-extension requirements.
- Docker's sample credentials are for local development only. Production
  deployments must inject secrets and configure network access deliberately.

For a step-by-step explanation of these choices, see
[docs/architecture.md](docs/architecture.md).
