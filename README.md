# ProjectFlow API

ProjectFlow is a team and project management platform being built in incremental
stages. This repository contains **Stage 1 (Project Foundation), Stage 2 (User
Management and JWT Authentication), and Stage 3 (Workspaces and Membership
Authorization)**. It provides registration/login, authenticated profiles,
workspace CRUD, membership management, and database-backed workspace roles.
Projects, tasks, and comments are not implemented yet.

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
services, and repositories encapsulate SQLAlchemy queries. Workspace membership
is represented by an association model so roles and their constraints belong
to the database rather than the JWT.

The database dependency creates one synchronous SQLAlchemy session per request
and always closes it. Route/service code owns transactions: write operations
should use an explicit `with session.begin():` boundary; read-only operations
do not commit. The dependency does not commit implicitly. Alembic is the sole
schema management mechanism. Migration `0002_create_users` adds only the user
table.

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
  api/v1/          Versioned health, auth, user, workspace, and member routes
  core/            Settings, database, errors, logging, password/JWT helpers
  dependencies/    Database session, bearer auth, and workspace permissions
  models/          SQLAlchemy base, User, Workspace, and WorkspaceMember
  repositories/    User, workspace, and membership database queries
  schemas/         Authentication, user, workspace, and member contracts
  services/        Auth, user, workspace, and membership business rules
tests/             Foundation and PostgreSQL integration tests
alembic/            Migration environment and versioned schema history
```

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

`DATABASE_URL` is used by the application and Alembic. In Docker Compose it is
constructed using the database service name `db`.

## Alembic migrations

The initial `0001_initial` revision is empty. `0002_create_users` creates the
user table and constraints; `0003_create_workspaces` creates workspaces and
membership tables with a constrained role, composite membership key, a
single-owner partial unique index, and foreign-key delete behavior. Run all
migrations with:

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
through Alembic revisions. Revision `0003_create_workspaces` creates workspaces
and their workspace-member association.

## Tests and linting

The health checks use controlled session stand-ins. Authentication tests use
PostgreSQL and apply Alembic migrations to a separate database whose name must
end in `_test`. They never use SQLite and the test fixture rolls back each
request's database transaction; the concurrent-registration case removes its
unique temporary record after verification. Do not point `TEST_DATABASE_URL`
at a development or production database. Start the isolated Compose test database:

```powershell
docker compose --profile integration-test up -d test-db
$env:TEST_DATABASE_URL = "postgresql+psycopg://projectflow_test:projectflow_test_only@127.0.0.1:5433/projectflow_test"
.\.venv\Scripts\python.exe -m pytest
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

The test database service has no persistent volume and is isolated from the
normal application database service.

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

### Workspace authorization model

Roles are read from `workspace_members` on every protected request. Tokens do
not carry workspace roles. This means role changes and membership removals take
effect immediately without waiting for token expiry.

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

Adding a member requires an existing active ProjectFlow account. Email
verification and invitation delivery are not part of this stage. Users who are
not members receive the same 404 response for a workspace that is absent or
inaccessible; authenticated members with insufficient privileges receive 403.
Workspace mutation services lock the workspace and re-check the actor's current
membership within the write transaction, so route-level checks are not the sole
authorization boundary. Workspace deletion cascades only workspace membership
records; user accounts remain intact.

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
- This stage does not include email verification, account recovery, refresh
  tokens, rate limiting, MFA, workspace authorization, or role claims. Those
  require separate design and later stages.

## Current implementation status

**Stage 1, Stage 2, and Stage 3 implemented:** application factory and lifespan,
versioned health/readiness routes, PostgreSQL infrastructure, Alembic user and
workspace migrations, centralized errors, safe logging, Docker configuration,
registration/login, bearer authentication, safe user profiles and password
changes, workspace CRUD, membership management, database-backed owner/admin/
member authorization, and PostgreSQL-backed integration tests.

**Not implemented:** workspaces, projects, tasks, comments, workspace
authorization, refresh tokens, and other later-stage functionality.

## Architectural decisions and trade-offs

- Synchronous SQLAlchemy sessions and synchronous DB routes keep the first
  iteration simple and match the requested transaction model.
- The database dependency owns session lifecycle, not transaction commits, so
  transaction boundaries remain explicit in future services.
- The no-op first migration preserves the original history; later revisions
  add users and workspaces without rewriting prior migration history.
- Authentication integration tests use a separate PostgreSQL database rather
  than SQLite so UUIDs, constraints, transactions, and concurrency behavior
  match production.
- Workspace roles are authoritative in PostgreSQL. A partial unique index
  prevents multiple owners, while application services prevent normal role
  changes from removing or replacing the owner. Membership operations serialize
  writes by locking the workspace row before membership rows.
- The Compose credentials are deliberately convenient local defaults, not
  production secrets. Production deployments must inject their own values.
