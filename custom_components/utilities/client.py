"""Bounded transport to one configured service origin."""

import json
from dataclasses import dataclass

from aiohttp import ClientSession, ClientTimeout

from ._app_kit.origin import InvalidBackendURL as InvalidBackendURL
from ._app_kit.origin import normalize_backend_url as normalize_backend_url
from .const import MAX_MAIL_DOCUMENT_BYTES, MAX_RESPONSE_BYTES, REQUEST_TIMEOUT_SECONDS


class ResponseTooLarge(ValueError):
    """The backend exceeded the response budget."""


@dataclass(frozen=True, slots=True)
class BackendResponse:
    """A bounded upstream response, without credential-bearing headers."""

    status: int
    body: bytes
    headers: dict[str, str]

    def json(self) -> object:
        """Decode only when the caller expects JSON."""
        return json.loads(self.body)


class UtilitiesClient:
    """The shared session belongs to HA, not this integration."""

    def __init__(self, session: ClientSession, backend_url: str, token: str) -> None:
        self._session = session
        self._origin = normalize_backend_url(backend_url)
        if not token or len(token) > 8192 or any(char.isspace() for char in token):
            raise ValueError("Invalid credential")
        self._token = token

    async def request(
        self,
        method: str,
        path: str,
        *,
        body: bytes | None = None,
        content_type: str = "application/json",
    ) -> BackendResponse:
        """Never follow redirects or accept a per-request destination."""
        if not path.startswith("/") or path.startswith("//") or "\\" in path:
            raise ValueError("Invalid backend path")
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/json",
        }
        if body is not None:
            headers["Content-Type"] = content_type
        if method == "POST" and path == "/v1/sync":
            headers["X-Utilities-Request"] = "1"
        async with self._session.request(
            method,
            self._origin + path,
            data=body,
            headers=headers,
            allow_redirects=False,
            timeout=ClientTimeout(total=REQUEST_TIMEOUT_SECONDS),
        ) as response:
            limit = (
                MAX_MAIL_DOCUMENT_BYTES
                if method == "GET"
                and path.startswith("/v1/mail-bills/")
                and path.endswith("/document")
                else MAX_RESPONSE_BYTES
            )
            payload = bytearray()
            async for chunk in response.content.iter_chunked(16 * 1024):
                payload.extend(chunk)
                if len(payload) > limit:
                    raise ResponseTooLarge
            return BackendResponse(
                response.status,
                bytes(payload),
                {
                    header: response.headers[header]
                    for header in (
                        "Content-Type",
                        "Content-Disposition",
                        "X-Content-Type-Options",
                    )
                    if header in response.headers
                },
            )
