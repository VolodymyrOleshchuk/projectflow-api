"""Standard library logging configuration."""

import logging


class SafeWebSocketLogs(logging.Filter):
    """Uvicorn frame debugging and handshake URLs can contain bearer secrets."""

    def filter(self, record: logging.LogRecord) -> bool:
        return record.levelno >= logging.INFO and not (
            isinstance(record.msg, str) and '"WebSocket %s"' in record.msg
        )


def configure_logging(level: str) -> None:
    """Configure concise process-wide logging without request payloads."""
    numeric_level = getattr(logging, level.upper(), None)
    if not isinstance(numeric_level, int):
        raise ValueError(f"Unsupported logging level: {level}")
    logging.basicConfig(
        level=numeric_level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger().setLevel(numeric_level)
    transport_logger = logging.getLogger("uvicorn.error")
    if not any(
        isinstance(item, SafeWebSocketLogs) for item in transport_logger.filters
    ):
        transport_logger.addFilter(SafeWebSocketLogs())
