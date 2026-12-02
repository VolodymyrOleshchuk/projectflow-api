"""PostgreSQL retention tests and a separate-process Redis/Celery integration test."""

import logging
import os
import subprocess
import sys
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Barrier
from time import monotonic, sleep
from unittest.mock import Mock
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import pytest
from alembic.config import Config
from celery.beat import Scheduler
from celery.exceptions import Retry
from pydantic import ValidationError
from redis import Redis
from sqlalchemy import create_engine, delete, select, text
from sqlalchemy.engine import URL, Engine
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session, sessionmaker

from alembic import command
from app.core.celery_app import CLEANUP_TASK, create_celery_app
from app.core.config import Settings, get_settings
from app.models.refresh_token import RefreshToken
from app.models.user import User
from app.models.workspace import Workspace
from app.repositories.refresh_token import RefreshTokenRepository
from app.services.refresh_token_cleanup import RefreshTokenCleanupService
from app.tasks.refresh_tokens import cleanup_refresh_tokens

NOW = datetime.now(UTC)
CUTOFF = NOW - timedelta(days=7)


def add_user(session: Session) -> UUID:
    user = User(
        email=f"cleanup-{uuid4().hex}@example.com",
        full_name="Cleanup integration test",
        hashed_password="private-password-hash",
    )
    session.add(user)
    session.flush()
    return user.id


def add_family(
    session: Session,
    user_id: UUID,
    expirations: list[datetime],
    *,
    family_id: UUID | None = None,
) -> list[UUID]:
    family = family_id or uuid4()
    rows = [
        RefreshToken(
            id=uuid4(),
            user_id=user_id,
            family_id=family,
            token_hash=uuid4().hex + uuid4().hex,
            created_at=expiry - timedelta(days=7),
            expires_at=expiry,
        )
        for expiry in expirations
    ]
    session.add_all(rows)
    session.flush()
    for old, replacement in zip(rows, rows[1:], strict=False):
        old.revoked_at = old.created_at + timedelta(hours=1)
        old.replaced_by_id = replacement.id
    session.flush()
    return [row.id for row in rows]


def token_snapshot(session: Session) -> dict[UUID, tuple[object, ...]]:
    return {
        row.id: (
            row.user_id,
            row.family_id,
            row.token_hash,
            row.created_at,
            row.expires_at,
            row.revoked_at,
            row.replaced_by_id,
        )
        for row in session.scalars(select(RefreshToken))
    }


def test_celery_configuration_and_periodic_registration() -> None:
    app = create_celery_app(Settings(_env_file=None))
    app.loader.import_default_modules()
    assert CLEANUP_TASK in app.tasks
    assert app.conf.task_serializer == "json"
    assert app.conf.accept_content == ["json"]
    assert app.conf.result_backend is None and app.conf.task_ignore_result
    assert not app.conf.task_always_eager
    assert app.conf.enable_utc and app.conf.timezone == "UTC"
    assert app.conf.broker_connection_max_retries == 3
    assert app.conf.task_soft_time_limit == 30 < app.conf.task_time_limit == 40
    assert app.conf.task_acks_late and app.conf.task_reject_on_worker_lost
    schedule = Scheduler(app=app).schedule["refresh-token-cleanup"]
    assert schedule.task == CLEANUP_TASK
    assert schedule.schedule.run_every == timedelta(hours=1)
    assert not schedule.is_due().is_due
    schedule.last_run_at -= timedelta(hours=1, seconds=1)
    assert schedule.is_due().is_due
    disabled = create_celery_app(
        get_settings().model_copy(update={"refresh_token_cleanup_enabled": False})
    )
    assert disabled.conf.beat_schedule == {}
    app.close()
    disabled.close()


@pytest.mark.parametrize(
    "field",
    [
        "refresh_token_cleanup_interval_seconds",
        "refresh_token_retention_days",
    ],
)
@pytest.mark.parametrize("value", [0, -1])
def test_positive_cleanup_configuration(field: str, value: int) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **{field: value})


@pytest.mark.parametrize(
    "url",
    [
        "amqp://localhost/1",
        "redis://localhost/0",
        "redis://localhost",
        "redis://localhost/-1",
        "redis://localhost/one",
        "redis:///1",
        "redis://localhost:99999/1",
        "redis://localhost/1?db=0",
    ],
)
def test_invalid_broker_configuration(url: str) -> None:
    with pytest.raises(ValidationError, match="CELERY_BROKER_URL"):
        Settings(_env_file=None, celery_broker_url=url)


def test_broker_validation_hides_credentials_and_tls_requires_verification() -> None:
    with pytest.raises(ValidationError) as error:
        Settings(celery_broker_url="redis://private-user:private-password@localhost/0")
    assert "private-password" not in str(error.value)
    settings = Settings(celery_broker_url="rediss://localhost/1")
    assert "celery_broker_url" not in repr(settings)
    app = create_celery_app(settings)
    assert app.conf.broker_use_ssl["ssl_cert_reqs"] == 2
    app.close()


def test_cleanup_preserves_active_retained_and_other_user_families(
    db_session: Session,
    caplog: pytest.LogCaptureFixture,
) -> None:
    with db_session.begin():
        alice, bob = add_user(db_session), add_user(db_session)
        expired = add_family(db_session, alice, [CUTOFF - timedelta(days=1)] * 3)
        retained = add_family(db_session, alice, [NOW - timedelta(days=1)] * 2)
        active = add_family(db_session, alice, [NOW + timedelta(days=1)] * 3)
        # A chain with an old ancestor and a live child must remain whole.
        mixed = add_family(
            db_session, alice, [CUTOFF - timedelta(days=1), NOW + timedelta(days=1)]
        )
        boundary = add_family(db_session, alice, [CUTOFF])
        other = add_family(db_session, bob, [NOW + timedelta(days=2)])
        before = token_snapshot(db_session)
    with caplog.at_level(logging.INFO):
        assert RefreshTokenCleanupService(db_session).cleanup(CUTOFF) == 3
        assert RefreshTokenCleanupService(db_session).cleanup(CUTOFF) == 0
    with db_session.begin():
        db_session.expire_all()
        after = token_snapshot(db_session)
        assert set(after) == set(retained + active + mixed + boundary + other)
        assert all(after[key] == before[key] for key in after)
        assert not set(expired) & set(after)
        assert db_session.get(User, alice) is not None
        assert db_session.get(User, bob) is not None
    assert "private-password-hash" not in caplog.text
    for row in before.values():
        assert row[2] not in caplog.text


def test_family_id_is_always_scoped_to_its_user(db_session: Session) -> None:
    with db_session.begin():
        alice, bob = add_user(db_session), add_user(db_session)
        family = uuid4()
        old = add_family(
            db_session, alice, [CUTOFF - timedelta(days=1)], family_id=family
        )
        live = add_family(db_session, bob, [NOW + timedelta(days=1)], family_id=family)
    assert RefreshTokenCleanupService(db_session).cleanup(CUTOFF) == 1
    with db_session.begin():
        assert set(token_snapshot(db_session)) == set(live)
        assert db_session.get(RefreshToken, old[0]) is None


def test_cleanup_batch_never_splits_a_rotation_chain(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with db_session.begin():
        user = add_user(db_session)
        add_family(db_session, user, [CUTOFF - timedelta(days=2)] * 4)
        add_family(db_session, user, [CUTOFF - timedelta(days=1)] * 2)
    monkeypatch.setattr(RefreshTokenCleanupService, "BATCH_SIZE", 1)
    assert RefreshTokenCleanupService(db_session).cleanup(CUTOFF) == 4
    assert RefreshTokenCleanupService(db_session).cleanup(CUTOFF) == 2
    assert RefreshTokenCleanupService(db_session).cleanup(CUTOFF) == 0


def test_cleanup_rolls_back_deletions_on_failure(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with db_session.begin():
        user = add_user(db_session)
        add_family(db_session, user, [CUTOFF - timedelta(days=1)] * 2)
        before = token_snapshot(db_session)
    original = RefreshTokenRepository.delete_expired_families

    def fail_after_delete(repository: RefreshTokenRepository, *args: object) -> int:
        assert original(repository, *args) == 2
        raise RuntimeError("simulated commit failure")

    monkeypatch.setattr(
        RefreshTokenRepository, "delete_expired_families", fail_after_delete
    )
    with pytest.raises(RuntimeError, match="simulated commit failure"):
        RefreshTokenCleanupService(db_session).cleanup(CUTOFF)
    with db_session.begin():
        db_session.expire_all()
        assert token_snapshot(db_session) == before


@pytest.fixture
def committed_cleanup_rows(
    test_engine: Engine,
) -> Iterator[tuple[sessionmaker[Session], UUID]]:
    factory = sessionmaker(test_engine, expire_on_commit=False)
    with factory.begin() as session:
        user_id = add_user(session)
        add_family(session, user_id, [CUTOFF - timedelta(days=1)] * 3)
    try:
        yield factory, user_id
    finally:
        with factory.begin() as session:
            session.execute(delete(User).where(User.id == user_id))


def test_concurrent_cleanups_are_safe(
    committed_cleanup_rows: tuple[sessionmaker[Session], UUID],
) -> None:
    factory, user_id = committed_cleanup_rows
    barrier = Barrier(2)

    def cleanup() -> int:
        with factory() as session:
            barrier.wait(timeout=10)
            return RefreshTokenCleanupService(session).cleanup(CUTOFF)

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: cleanup(), range(2)))
    assert sum(results) == 3
    with factory() as session:
        assert session.get(User, user_id) is not None
        assert not session.scalars(
            select(RefreshToken).where(RefreshToken.user_id == user_id)
        ).all()


def test_cleanup_skips_user_locked_by_authentication(
    committed_cleanup_rows: tuple[sessionmaker[Session], UUID],
) -> None:
    factory, user_id = committed_cleanup_rows
    with factory.begin() as auth_session:
        auth_session.scalar(select(User).where(User.id == user_id).with_for_update())
        with factory() as session:
            assert RefreshTokenCleanupService(session).cleanup(CUTOFF) == 0
    with factory() as session:
        assert RefreshTokenCleanupService(session).cleanup(CUTOFF) == 3


def test_expiry_is_rechecked_after_acquiring_user_lock(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with db_session.begin():
        user = add_user(db_session)
        rows = add_family(db_session, user, [CUTOFF - timedelta(days=1)])
    original = RefreshTokenRepository.expired_families

    def change_expiry(
        repository: RefreshTokenRepository, *args: object, **kwargs: object
    ):
        candidates = original(repository, *args, **kwargs)
        token = repository.session.get(RefreshToken, rows[0])
        token.expires_at = NOW + timedelta(days=1)
        repository.session.flush()
        return candidates

    monkeypatch.setattr(RefreshTokenRepository, "expired_families", change_expiry)
    assert RefreshTokenCleanupService(db_session).cleanup(CUTOFF) == 0


def test_task_uses_own_session_and_logs_only_committed_count(
    test_connection,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    factory = sessionmaker(test_connection, join_transaction_mode="create_savepoint")
    with factory.begin() as session:
        user = add_user(session)
        add_family(session, user, [CUTOFF - timedelta(days=1)] * 2)
    sessions = []

    def make_session():
        session = factory()
        sessions.append(session)
        return session

    monkeypatch.setattr("app.tasks.refresh_tokens.SessionLocal", make_session)
    with caplog.at_level(logging.INFO):
        assert cleanup_refresh_tokens.run() == 2
        assert cleanup_refresh_tokens.run() == 0
    assert sessions[0] is not sessions[1]
    assert "Refresh token cleanup removed 2 records" in caplog.text
    assert "private-password-hash" not in caplog.text


@pytest.mark.parametrize(
    "sqlstate,expected_retry",
    [
        (None, True),
        ("08006", True),
        ("40001", True),
        ("40P01", True),
        ("55P03", True),
        ("57014", True),
        ("23505", False),
    ],
)
def test_transient_failures_retry_with_safe_error_and_backoff(
    sqlstate: str | None,
    expected_retry: bool,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    error = Exception("private-database-password token-hash secret@example.com")
    error.sqlstate = sqlstate
    failure = OperationalError("sensitive SQL", {"hash": "private-token-hash"}, error)
    monkeypatch.setattr(
        "app.tasks.refresh_tokens.SessionLocal", Mock(side_effect=failure)
    )
    retry = Mock(return_value=Retry("safe retry"))
    monkeypatch.setattr(cleanup_refresh_tokens, "retry", retry)
    cleanup_refresh_tokens.push_request(retries=1)
    try:
        with pytest.raises(Retry if expected_retry else RuntimeError):
            cleanup_refresh_tokens.run()
    finally:
        cleanup_refresh_tokens.pop_request()
    if expected_retry:
        assert retry.call_args.kwargs["countdown"] == 10
        assert (
            str(retry.call_args.kwargs["exc"]) == "Transient cleanup database failure"
        )
    else:
        retry.assert_not_called()
    assert "private" not in caplog.text and "secret@example.com" not in caplog.text


def test_retry_exhaustion_and_unexpected_errors_are_safe(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    retry = Mock()
    monkeypatch.setattr(cleanup_refresh_tokens, "retry", retry)
    for failure in (
        OperationalError("secret", {}, Exception("private")),
        IntegrityError("secret", {}, Exception("private")),
        RuntimeError("private-password"),
    ):
        monkeypatch.setattr(
            "app.tasks.refresh_tokens.SessionLocal", Mock(side_effect=failure)
        )
        cleanup_refresh_tokens.push_request(retries=3)
        try:
            with pytest.raises(RuntimeError, match="^Refresh token cleanup failed$"):
                cleanup_refresh_tokens.run()
        finally:
            cleanup_refresh_tokens.pop_request()
    retry.assert_not_called()
    assert "secret" not in caplog.text and "private" not in caplog.text


def test_disabled_task_does_not_open_database(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = get_settings().model_copy(
        update={"refresh_token_cleanup_enabled": False}
    )
    monkeypatch.setattr("app.tasks.refresh_tokens.get_settings", lambda: settings)
    factory = Mock(side_effect=AssertionError("Must not access database"))
    monkeypatch.setattr("app.tasks.refresh_tokens.SessionLocal", factory)
    assert cleanup_refresh_tokens.run() == 0
    factory.assert_not_called()


@pytest.fixture
def isolated_worker_database(test_database_url: URL) -> Iterator[Engine]:
    """Create/drop only a freshly named database on the dedicated test server."""
    name = f"projectflow_worker_{uuid4().hex}_test"
    admin = create_engine(
        test_database_url.set(database="postgres"), isolation_level="AUTOCOMMIT"
    )
    engine = create_engine(test_database_url.set(database=name))
    with admin.connect() as connection:
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    try:
        config = Config("alembic.ini")
        config.attributes["database_url"] = engine.url.render_as_string(
            hide_password=False
        )
        command.upgrade(config, "head")
        yield engine
    finally:
        engine.dispose()
        with admin.connect() as connection:
            connection.execute(text(f'DROP DATABASE "{name}" WITH (FORCE)'))
        admin.dispose()


def test_real_worker_receives_cleanup_from_redis(
    isolated_worker_database: Engine,
    redis_client: Redis,
    tmp_path: Path,
) -> None:
    engine = isolated_worker_database
    broker = (
        urlsplit(os.environ["TEST_REDIS_URL"])
        ._replace(path="/1", query="", fragment="")
        .geturl()
    )
    settings = get_settings().model_copy(update={"celery_broker_url": broker})
    queue = f"projectflow.test-cleanup.{uuid4().hex}"
    worker_env = os.environ.copy()
    worker_env.update(
        DATABASE_URL=engine.url.render_as_string(hide_password=False),
        CELERY_BROKER_URL=broker,
        REFRESH_TOKEN_CLEANUP_ENABLED="true",
        REFRESH_TOKEN_RETENTION_DAYS="7",
    )
    with Session(engine) as session, session.begin():
        alice, bob = add_user(session), add_user(session)
        workspace = Workspace(name="Preserved business data", created_by=alice)
        session.add(workspace)
        session.flush()
        workspace_id = workspace.id
        old = add_family(session, alice, [CUTOFF - timedelta(days=1)] * 3)
        live = add_family(session, alice, [NOW + timedelta(days=1)] * 2)
        recent = add_family(session, bob, [NOW - timedelta(days=1)])
        before = token_snapshot(session)
    producer = create_celery_app(settings)
    log_path = tmp_path / "worker.log"
    with log_path.open("w", encoding="utf-8") as output:
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "celery",
                "-A",
                "app.core.celery_app:celery_app",
                "worker",
                "--pool=solo",
                "--concurrency=1",
                "--loglevel=INFO",
                "--without-gossip",
                "--without-mingle",
                "--without-heartbeat",
                "--hostname=cleanup-test@localhost",
                f"--queues={queue}",
            ],
            env=worker_env,
            stdout=output,
            stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        try:
            deadline = monotonic() + 25
            while "ready." not in log_path.read_text(encoding="utf-8"):
                assert process.poll() is None, log_path.read_text(encoding="utf-8")
                assert monotonic() < deadline, "Worker startup timed out"
                sleep(0.1)
            for expected in (3, 0):
                result = producer.send_task(CLEANUP_TASK, queue=queue)
                deadline = monotonic() + 20
                marker = f"{CLEANUP_TASK}[{result.id}] succeeded"
                while marker not in log_path.read_text(encoding="utf-8"):
                    assert process.poll() is None
                    assert monotonic() < deadline, "Broker task did not complete"
                    sleep(0.1)
                assert (
                    f"Refresh token cleanup removed {expected} records"
                    in log_path.read_text(encoding="utf-8")
                )
                with Session(engine) as session:
                    after = token_snapshot(session)
                    assert set(after) == set(live + recent)
                    assert not set(old) & set(after)
                    assert all(after[key] == before[key] for key in after)
                    assert session.get(User, alice) and session.get(User, bob)
                    assert (
                        session.get(Workspace, workspace_id).name
                        == "Preserved business data"
                    )
            logs = log_path.read_text(encoding="utf-8")
            assert "private-password-hash" not in logs
            assert all(row[2] not in logs for row in before.values())
        finally:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
            producer.close()
            with Redis.from_url(broker) as broker_client:
                # Only this test's random queue and its exchange binding.
                broker_client.unlink(
                    f"projectflow:celery:{queue}",
                    f"projectflow:celery:_kombu.binding.{queue}",
                )
