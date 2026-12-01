# ProjectFlow API

ProjectFlow is a team and project management platform being built in incremental
stages. This repository contains **Stage 1: Project Foundation** only. It
establishes the API, configuration, PostgreSQL integration, migrations, Docker
workflow, and test setup; it does not yet implement authentication, workspaces,
projects, tasks, or comments.

## Technology stack

- Python 3.11+
- FastAPI and Pydantic v2 / Pydantic Settings
- SQLAlchemy 2.0 synchronous sessions
- PostgreSQL with psycopg 3
- Alembic
- Docker and Docker Compose
- Pytest and Ruff

## Architecture

The application is a modular monolith. `app/api` owns versioned HTTP routes;
`app/core` contains configuration, database infrastructure, errors, and
logging; and `models`, `schemas`, `services`, `repositories`, and `dependencies`
provide clear homes for later domain implementation.

The database dependency creates one synchronous SQLAlchemy session per request
and always closes it. Route/service code owns transactions: write operations
should use an explicit `with session.begin():` boundary; read-only operations
do not commit. The dependency does not commit implicitly. Alembic is the sole
schema management mechanism; the initial migration is intentionally empty and
creates no business tables.

`GET /api/v1/health` reports process health. `GET /api/v1/ready` runs `SELECT 1`
and returns 503 if PostgreSQL is unavailable. Errors use one JSON envelope.
Validation responses omit submitted input and validator context, and unexpected
errors are logged with a generic message so exception text is not logged.
Uvicorn access logging is disabled to avoid logging sensitive query strings.

## Project structure

```text
app/
  api/v1/          Versioned routers and health endpoints
  core/            Settings, database, errors, and logging
  dependencies/    Request-scoped FastAPI dependencies
  models/          SQLAlchemy declarative base
  repositories/    Reserved for data access code in later stages
  schemas/         Shared Pydantic response schemas
  services/        Reserved for domain services in later stages
tests/             Pytest fixtures and foundation behavior tests
alembic/            Migration environment and empty baseline revision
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

Set `DATABASE_URL` in `.env` to the local PostgreSQL connection string, then
apply migrations and launch the API:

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
`BACKEND_PORT`, and application settings in `.env` to override the Compose
defaults. `.env.example` contains local development examples only. Do not use
the sample credentials in production.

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
| `POSTGRES_DB` | `projectflow` | Compose PostgreSQL database |
| `POSTGRES_USER` | `projectflow` | Compose local database user |
| `POSTGRES_PASSWORD` | `projectflow` | Compose local-only password |

`DATABASE_URL` is used by the application and Alembic. In Docker Compose it is
constructed using the database service name `db`.

## Alembic migrations

The initial `0001_initial` revision deliberately establishes an empty migration
head. No models or business tables are present in Stage 1. Create a migration
after adding models in a later stage:

```powershell
.\.venv\Scripts\alembic.exe revision --autogenerate -m "describe schema change"
.\.venv\Scripts\alembic.exe upgrade head
```

`Base.metadata.create_all()` is not used. All schema changes must be managed
through Alembic revisions.

## Tests and linting

The test suite uses FastAPI `TestClient` and replaces the database dependency
with controlled session stand-ins for readiness checks. It does not connect to
or mutate a development database. Run:

```powershell
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\ruff.exe check .
.\.venv\Scripts\ruff.exe format --check .
```

Future PostgreSQL integration tests must use a dedicated database configured
with a separate `TEST_DATABASE_URL`, never `DATABASE_URL`. That database should
be disposable and isolated from development and production data; integration
fixtures should apply migrations to it before the tests run.

## Current implementation status

**Stage 1 complete in scope:** application factory and lifespan, versioned
health/readiness routes, environment configuration, PostgreSQL session
infrastructure, Alembic empty baseline, consistent errors, safe logging,
Docker configuration, and foundation tests.

**Not implemented:** authentication, workspaces, projects, tasks, comments,
business models, or business endpoints. These are reserved for later stages.

## Architectural decisions and trade-offs

- Synchronous SQLAlchemy sessions and synchronous DB routes keep the first
  iteration simple and match the requested transaction model.
- The database dependency owns session lifecycle, not transaction commits, so
  transaction boundaries remain explicit in future services.
- The no-op migration creates a valid Alembic head for container startup while
  leaving the schema free of premature domain assumptions.
- Unit tests mock database sessions; this keeps the default test suite
  deterministic. PostgreSQL-specific behavior belongs in future integration
  tests against a separately provisioned PostgreSQL database, not SQLite.
- The Compose credentials are deliberately convenient local defaults, not
  production secrets. Production deployments must inject their own values.
