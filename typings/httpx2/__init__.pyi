# Type stub only. Starlette's test client imports `httpx2` for type checking
# but falls back to `httpx` at runtime when `httpx2` is not installed, as in
# this project. This stub points the type checker at the same `httpx`
# classes, so responses of `TestClient` are typed. Remove it once the project
# depends on `httpx2`.

from httpx import URL as URL
from httpx import USE_CLIENT_DEFAULT as USE_CLIENT_DEFAULT
from httpx import BaseTransport as BaseTransport
from httpx import ByteStream as ByteStream
from httpx import Client as Client
from httpx import Headers as Headers
from httpx import Request as Request
from httpx import Response as Response
from httpx import SyncByteStream as SyncByteStream

from . import _client as _client
from . import _types as _types
