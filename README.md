# ProjectFlow API

ProjectFlow is a REST API for team and project management, built as a backend technical assessment. It supports workspaces, projects, tasks, comments, and role-based access control.

## Features

- User registration, login, profile updates, and password changes.
- Workspace CRUD and membership management for registered users.
- Role-based access control (Owner, Admin, Member).
- Project CRUD, statuses, dates, and project member assignments.
- Task CRUD, assignees, priorities, statuses, and due dates.
- Task comments with author-only editing and deletion.
- PostgreSQL-backed filtering, search, sorting, and pagination.

## Tech stack

Python 3.11+, FastAPI, Pydantic v2, SQLAlchemy 2.0, PostgreSQL (psycopg 3), Alembic, PyJWT, Argon2id (pwdlib), Docker Compose, Pytest, Ruff, and GitHub Actions.

## Quick start with Docker

From the repository root, with Docker and Docker Compose installed:

```bash
docker compose up --build -d
```

Compose starts PostgreSQL, waits for its health check, applies Alembic migrations, and starts the API. No `.env` file is required for the default local setup.

| Resource | URL |
| --- | --- |
| Swagger UI | http://localhost:8000/docs |
| ReDoc | http://localhost:8000/redoc |
| Health | http://localhost:8000/api/v1/health |
| Database readiness | http://localhost:8000/api/v1/ready |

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
uvicorn app.main:app --host 127.0.0.1 --port 8000 --no-access-log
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

Request flow: API route -> service -> repository -> PostgreSQL. Each request has a database session; services manage write transactions explicitly. Alembic manages all schema changes.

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
| Projects | `/workspaces/{workspace_id}/projects` |
| Project members | `/workspaces/{workspace_id}/projects/{project_id}/members` |
| Tasks | `/workspaces/{workspace_id}/projects/{project_id}/tasks` |
| Comments | `/workspaces/{workspace_id}/projects/{project_id}/tasks/{task_id}/comments` |

### Permissions

| Action | Owner | Admin | Member |
| --- | --- | --- | --- |
| View workspace and members | Yes | Yes | Yes |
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

## Testing and code quality

Install the development dependencies using the local setup instructions above. Start the isolated PostgreSQL test service and run tests from PowerShell:

```powershell
docker compose --profile integration-test up -d test-db
$env:TEST_DATABASE_URL = "postgresql+psycopg://projectflow_test:projectflow_test_only@127.0.0.1:5433/projectflow_test"
.\.venv\Scripts\python.exe -m pytest --cov=app --cov-report=term-missing
.\.venv\Scripts\ruff.exe check .
.\.venv\Scripts\ruff.exe format --check .
```

The suite covers authentication, authorization, CRUD, filtering, validation, database integrity, and concurrent operations. Integration tests use PostgreSQL and Alembic migrations rather than SQLite. Never point the test URL at a development or production database.

Latest local test run: **90 passed**. Re-run the commands above to measure current results and coverage.

Clean up only the test service after testing:

```powershell
Remove-Item Env:TEST_DATABASE_URL
docker compose --profile integration-test rm -sf test-db
```

[GitHub Actions](.github/workflows/ci.yml) runs linting, formatting checks, PostgreSQL integration tests with coverage, and an Alembic metadata check.

### Database migrations

```bash
alembic upgrade head
alembic current
alembic check
```

For schema changes, generate and review a new Alembic revision before applying it. Docker startup applies migrations automatically.

## Security and limitations

- Passwords are hashed with Argon2id; plaintext passwords are not stored.
- JWT access tokens use HS256 with expiration, issuer, audience and token-version validation. Password changes revoke previously issued tokens.
- Roles and membership are read from PostgreSQL rather than stored in JWTs. Write transactions use row locks and recheck permissions for sensitive operations.
- Database constraints prevent duplicate records and invalid relationships. Validation errors omit submitted input; unexpected errors use a generic response.
- Non-development environments require an explicit JWT secret and disabled debug mode. Local database ports bind to loopback.

This is a technical assessment, not a production-ready hosted service. Refresh tokens, email verification, invitation delivery, account recovery, rate limiting, MFA, and single-token logout are not implemented. Statuses accept any supported value without a transition state machine. Substring search does not use a trigram index.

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