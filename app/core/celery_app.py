"""Celery configuration; FastAPI does not start workers or a scheduler."""

import ssl

from celery import Celery
from celery.signals import worker_process_init, worker_process_shutdown

from app.core.config import Settings, get_settings

CLEANUP_TASK = "projectflow.cleanup_refresh_tokens"
ASSIGNMENT_EMAIL_TASK = "projectflow.send_task_assignment_email"


def create_celery_app(settings: Settings) -> Celery:
    application = Celery(
        "projectflow", include=["app.tasks.refresh_tokens", "app.tasks.notifications"]
    )
    application.conf.update(
        broker_url=settings.celery_broker_url,
        broker_connection_timeout=1,
        broker_connection_retry_on_startup=True,
        broker_connection_retry=True,
        broker_connection_max_retries=3,
        broker_use_ssl={"ssl_cert_reqs": ssl.CERT_REQUIRED}
        if settings.celery_broker_url.startswith("rediss://")
        else False,
        broker_transport_options={
            "socket_connect_timeout": 1,
            "socket_timeout": 1,
            "retry_on_timeout": False,
            "max_connections": 20,
            "max_retries": 3,
            "visibility_timeout": 300,
            "global_keyprefix": "projectflow:celery:",
        },
        task_publish_retry_policy={
            "max_retries": 3,
            "interval_start": 0,
            "interval_step": 1,
            "interval_max": 2,
        },
        task_serializer="json",
        accept_content=["json"],
        result_serializer="json",
        result_accept_content=["json"],
        result_backend=None,
        task_ignore_result=True,
        task_store_errors_even_if_ignored=False,
        task_default_queue="projectflow.maintenance",
        task_acks_late=True,
        task_reject_on_worker_lost=True,
        task_soft_time_limit=30,
        task_time_limit=40,
        worker_prefetch_multiplier=1,
        timezone="UTC",
        enable_utc=True,
        beat_schedule={
            "refresh-token-cleanup": {
                "task": CLEANUP_TASK,
                "schedule": settings.refresh_token_cleanup_interval_seconds,
                "options": {"expires": settings.refresh_token_cleanup_interval_seconds},
            }
        }
        if settings.refresh_token_cleanup_enabled
        else {},
    )
    return application


celery_app = create_celery_app(get_settings())


@worker_process_init.connect
def reset_inherited_database_pool(**_kwargs: object) -> None:
    """Never share SQLAlchemy pooled connections across prefork children."""
    from app.core.database import engine

    engine.dispose(close=False)


@worker_process_shutdown.connect
def close_worker_database_pool(**_kwargs: object) -> None:
    from app.core.database import engine

    engine.dispose()
