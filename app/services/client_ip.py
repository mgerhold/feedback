"""The address of the client behind a configured number of reverse proxies."""

from typing import Final

from starlette.requests import HTTPConnection

UNKNOWN_CLIENT = "unknown"


def client_address(connection: HTTPConnection, trusted_proxy_count: int) -> str:
    """Return the address of the client, as far as the trusted proxies tell it.

    Each trusted proxy appends the address of its peer to `X-Forwarded-For`,
    so the client is the entry `trusted_proxy_count` places from the right.
    Entries further left were sent by the client itself and are never used.
    Without trusted proxies, or with fewer entries than proxies, the address
    of the peer is used, and `UNKNOWN_CLIENT` if there is none. The address is
    meant for in-memory rate limiting only; never log or store it.
    """
    peer: Final = connection.client.host if connection.client is not None else UNKNOWN_CLIENT
    if trusted_proxy_count <= 0:
        return peer
    entries: Final = [
        entry.strip()
        for header in connection.headers.getlist("x-forwarded-for")
        for entry in header.split(",")
        if entry.strip()
    ]
    if len(entries) < trusted_proxy_count:
        # Fewer proxies than configured: the header cannot be trusted at all.
        return peer
    return entries[-trusted_proxy_count]
