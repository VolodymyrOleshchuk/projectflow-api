"""Authentication rate limits applied before expensive service operations."""

from collections.abc import Callable

from fastapi import Request

from app.core.rate_limit import AuthEndpoint


def rate_limit(endpoint: AuthEndpoint) -> Callable[[Request], None]:
    def check_rate_limit(request: Request) -> None:
        # Proxy trust belongs to the ASGI server, not client-supplied headers.
        address = request.client.host if request.client is not None else "unknown"
        request.app.state.rate_limiter.check(endpoint, address)

    return check_rate_limit
