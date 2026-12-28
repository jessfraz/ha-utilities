"""Authenticated and allowlisted HA bridge, not a generic HTTP proxy."""

import json
import re
from datetime import date
from urllib.parse import urlencode
from uuid import UUID

from aiohttp import ClientError, web
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers.http import HomeAssistantView

from .authorization import authorized
from .client import ResponseTooLarge
from .const import (
    DOMAIN,
    MAX_DOCUMENT_BYTES,
    MAX_IMPORT_REQUEST_BYTES,
    MAX_REQUEST_BYTES,
)
from .coordinator import UtilitiesCoordinator
from .models import record, text

_ID = r"(?!\.{1,2}$)[A-Za-z0-9_.:-]{1,200}"
_DIGEST = r"[0-9a-f]{64}"
_RECORD_ID = r"(?!\.{1,2}$)[A-Za-z0-9_.:-]{1,500}"
_CONNECTION_ID = (
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)
_ROUTES = (
    (re.compile("system|health|providers|accounts|summary"), {"GET"}, set()),
    (
        re.compile("bills|balances|collections|usage"),
        {"GET"},
        {
            "account",
            "import_provider",
            "service",
            "actual_only",
            "from",
            "to",
            "limit",
            "page",
        },
    ),
    (re.compile(rf"bills/{_RECORD_ID}|sync/{_ID}"), {"GET"}, set()),
    (re.compile(rf"bills/(?!\.{{1,2}}/){_RECORD_ID}/details"), {"GET"}, set()),
    (re.compile("electricity"), {"GET"}, {"account", "service", "from", "to"}),
    (re.compile("sync"), {"GET", "POST"}, set()),
    (re.compile("mail-bills"), {"GET"}, {"page", "status"}),
    (
        re.compile(rf"mail-bills/(?:origins|reviews/{_DIGEST}(?:/document)?)"),
        {"GET"},
        set(),
    ),
    (re.compile(rf"mail-bills/(?:scan|reviews/{_DIGEST}/review)"), {"POST"}, set()),
    (re.compile("imports"), {"POST"}, set()),
    (re.compile("imports/consolidate"), {"POST"}, set()),
    (re.compile(rf"imports/bills/{_RECORD_ID}/purge"), {"POST"}, set()),
    (re.compile(r"documents/[0-9a-f]{64}"), {"PUT"}, set()),
    (re.compile("connections"), {"GET", "POST"}, set()),
    (re.compile("providers/bayou/utilities"), {"GET"}, set()),
    (re.compile(rf"connections/{_CONNECTION_ID}(?:/authorization)?"), {"GET"}, set()),
    (
        re.compile(rf"connections/{_CONNECTION_ID}/(?:refresh|resume|bind)"),
        {"POST"},
        set(),
    ),
)


def connection_input(path: str, value: object) -> None:
    """Allow owned connection commands, never credentials or arbitrary provider JSON."""
    row = record(value)
    if path == "connections":
        required = {
            "provider",
            "request_id",
            "utility_id",
            "currency",
            "accept_provider_settings",
        }
        if set(row) != required:
            raise ValueError("Invalid connection request")
        if row["provider"] != "bayou" or row["accept_provider_settings"] is not True:
            raise ValueError("Provider consent required")
        if UUID(text(row["request_id"])).int == 0:
            raise ValueError("Invalid connection request")
        text(row["utility_id"])
        text(row["currency"], max_length=3)
    elif path.endswith("/bind"):
        values = row.get("accounts")
        if (
            set(row) != {"accounts"}
            or not isinstance(values, list)
            or not 1 <= len(values) <= 100
        ):
            raise ValueError("Invalid account selection")
        for value in values:
            selection = record(value)
            meters = selection.get("meters")
            if (
                set(selection) - {"account", "meters", "replacement_from"}
                or "account" not in selection
                or not isinstance(meters, list)
                or not 1 <= len(meters) <= 64
            ):
                raise ValueError("Invalid meter selection")
            if "replacement_from" in selection:
                start = text(selection["replacement_from"], max_length=10)
                if len(meters) != 2 or date.fromisoformat(start).isoformat() != start:
                    raise ValueError("Invalid replacement date or meter pair")
            text(selection["account"], max_length=300)
            for meter in meters:
                text(meter, max_length=300)
    elif row:
        raise ValueError("This action has no input fields")


def loaded_entry(hass: HomeAssistant) -> ConfigEntry[UtilitiesCoordinator] | None:
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.state is ConfigEntryState.LOADED and entry.runtime_data.active:
            return entry
    return None


class UtilitiesView(HomeAssistantView):
    url = "/api/utilities/v1/{path:.*}"
    name = "api:utilities:v1"
    requires_auth = True

    def __init__(self, hass: HomeAssistant) -> None:
        self._hass = hass

    async def _proxy(self, request: web.Request, path: str) -> web.Response:
        route = next((row for row in _ROUTES if row[0].fullmatch(path)), None)
        if route is None:
            raise web.HTTPNotFound
        if request.method not in route[1]:
            raise web.HTTPMethodNotAllowed(request.method, route[1])
        if (
            len(request.query_string) > 7000
            or request.query.keys() - route[2]
            or len(request.query) != len(set(request.query))
        ):
            raise web.HTTPBadRequest(reason="Unsupported query")
        entry = loaded_entry(self._hass)
        if entry is None:
            raise web.HTTPServiceUnavailable
        coordinator = entry.runtime_data
        user_id = request["hass_user"].id
        admin = (
            request.method != "GET"
            or path.startswith(("connections", "mail-bills"))
            or path.endswith("/details")
            or path == "providers/bayou/utilities"
        )
        if not await authorized(self._hass, entry, coordinator, user_id, admin=admin):
            raise web.HTTPForbidden
        import_request = path in {"imports", "imports/consolidate"}
        bill_purge = path.startswith("imports/bills/")
        document_upload = request.method == "PUT"
        max_bytes = MAX_REQUEST_BYTES
        content_type = "application/json"
        if document_upload:
            max_bytes = MAX_DOCUMENT_BYTES
            content_type = "application/octet-stream"
        elif import_request:
            max_bytes = MAX_IMPORT_REQUEST_BYTES
        elif bill_purge:
            max_bytes = MAX_IMPORT_REQUEST_BYTES
        if (
            import_request or document_upload or bill_purge
        ) and request.content_type != content_type:
            raise web.HTTPUnsupportedMediaType
        payload = bytearray()
        async for chunk in request.content.iter_chunked(1024):
            payload.extend(chunk)
            if len(payload) > max_bytes:
                raise web.HTTPRequestEntityTooLarge(
                    max_size=max_bytes, actual_size=len(payload)
                )
        if path == "mail-bills/scan":
            from .mail_review import async_route_mail_scan, source

            try:
                scope = source(json.loads(payload))
            except ValueError, RecursionError:
                raise web.HTTPBadRequest(reason="Invalid Mail reference") from None
            result = await async_route_mail_scan(
                self._hass, request["hass_user"], *scope
            )
            return web.json_response(
                result,
                headers={"Cache-Control": "no-store"},
            )
        mail_decision = path.startswith("mail-bills/") and path.endswith("/review")
        if request.method == "POST" and not (import_request or mail_decision):
            try:
                values = json.loads(payload)
                if path.startswith("connections"):
                    connection_input(path, values)
                elif bill_purge:
                    purge_values = record(values)
                    required = {"origin_id", "expected_revision"}
                    services = purge_values.get("remove_unused_services", [])
                    if (
                        not required <= set(purge_values)
                        or set(purge_values) - required - {"remove_unused_services"}
                        or re.fullmatch(_ID, text(purge_values["origin_id"])) is None
                        or re.fullmatch(
                            r"[0-9a-f]{64}", text(purge_values["expected_revision"])
                        )
                        is None
                        or not isinstance(services, list)
                        or len(services) > 64
                    ):
                        raise ValueError("Invalid imported bill deletion")
                    for service in services:
                        if re.fullmatch(_ID, text(service)) is None:
                            raise ValueError("Invalid imported service deletion")
                elif (
                    not isinstance(values, dict)
                    or not isinstance(values.get("account"), str)
                    or re.fullmatch(_ID, values["account"]) is None
                ):
                    raise ValueError("Invalid sync request")
                if path == "sync" and set(values) == {"account", "from", "to"}:
                    start, end = (
                        date.fromisoformat(values["from"]),
                        date.fromisoformat(values["to"]),
                    )
                    if start > end or (end - start).days > 366:
                        raise ValueError("Invalid sync window")
                elif path == "sync" and not (
                    set(values) == {"account", "range"} and values["range"] == "all"
                ):
                    raise ValueError("Invalid sync range")
            except ValueError, TypeError, UnicodeDecodeError:
                raise web.HTTPBadRequest(reason="Invalid request") from None
        elif request.method == "GET" and payload:
            raise web.HTTPBadRequest(reason="GET requests have no body")
        target = "/health" if path == "health" else f"/v1/{path}"
        if request.query:
            target += "?" + urlencode(list(request.query.items()))
        # Streaming a request body can outlive the caller or the loaded entry.
        if not await authorized(self._hass, entry, coordinator, user_id, admin=admin):
            raise web.HTTPForbidden
        try:
            response = await coordinator.client.request(
                request.method,
                target,
                body=bytes(payload) if request.method != "GET" else None,
                content_type=content_type,
            )
        except TimeoutError:
            raise web.HTTPGatewayTimeout from None
        except ClientError, ResponseTooLarge:
            raise web.HTTPBadGateway from None
        if not await authorized(self._hass, entry, coordinator, user_id, admin=admin):
            raise web.HTTPForbidden
        if 300 <= response.status < 400:
            raise web.HTTPBadGateway
        return web.Response(
            status=response.status,
            body=response.body,
            headers={**response.headers, "Cache-Control": "no-store"},
        )

    get = _proxy
    post = _proxy
    put = _proxy
