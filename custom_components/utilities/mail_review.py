"""Scoped handoff of completed Mail scans to the Utilities-owned review queue."""

import base64
import json
import re
from collections.abc import Awaitable, Callable
from importlib import import_module
from typing import Literal, NotRequired, TypedDict

from aiohttp import ClientError, web
from homeassistant.auth.models import User
from homeassistant.core import HomeAssistant

from .authorization import authorized
from .client import ResponseTooLarge
from .const import MAX_MAIL_DOCUMENT_BYTES
from .http import loaded_entry

type Outcome = Literal["not_bill", "pending", "imported", "duplicate", "archived"]


class ScanResult(TypedDict):
    status: Outcome
    review_id: str | None
    problem: NotRequired[dict[str, str]]


type ScanDocument = tuple[tuple[str, ...], bytes]
type DocumentReader = Callable[
    [HomeAssistant, User, str, str, int], Awaitable[ScanDocument]
]
_SOURCE_KEYS = {"instance_id", "item_id", "revision"}
_UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
_ID = r"[a-zA-Z0-9_-]{1,200}"

_ISSUER = re.compile(
    r"\b(?:las virgenes municipal water district|lvmwd|superior(?: plus)? propane|"
    r"starlink|spectrum|charter communications|southern california edison|sce|"
    r"waste management)\b",
    re.IGNORECASE,
)
_UTILITY = re.compile(
    r"\b(?:utility|water|sewer|electric(?:ity)?|propane|internet|waste collection)\b",
    re.IGNORECASE,
)
_BILL = re.compile(
    r"\b(?:bill|billing statement|invoice|amount due|payment due)\b", re.IGNORECASE
)


def is_automatic_mail_candidate(sender: str, summary: str | None) -> bool:
    """Use mailbox metadata only to decide which original scans to inspect."""
    hint = (summary or "")[:4096]
    return bool(
        _ISSUER.search(sender[:300])
        or _BILL.search(hint)
        and (_ISSUER.search(hint) or _UTILITY.search(hint))
    )


def source(value: object) -> tuple[str, str, int]:
    """Accept only the stable scope used by the canonical Mail adapter."""
    if not isinstance(value, dict) or set(value) != _SOURCE_KEYS:
        raise web.HTTPBadRequest(reason="Invalid Mail reference")
    instance, item, revision = (
        value[key] for key in ("instance_id", "item_id", "revision")
    )
    if (
        not isinstance(instance, str)
        or not re.fullmatch(_UUID, instance)
        or not isinstance(item, str)
        or not re.fullmatch(_ID, item)
        or type(revision) is not int
        or not 0 < revision < 2**63
    ):
        raise web.HTTPBadRequest(reason="Invalid Mail reference")
    return instance, item, revision


def _submission(
    instance_id: str,
    item_id: str,
    revision: int,
    pages: tuple[str, ...],
    pdf: bytes,
    manual: bool,
) -> bytes:
    if len(pdf) > MAX_MAIL_DOCUMENT_BYTES or not pdf.startswith(b"%PDF-"):
        raise web.HTTPBadRequest(reason="Invalid Mail PDF")
    if len(pages) > 100 or sum(len(page.encode()) for page in pages) > 128 * 1024:
        # The byte limit bounds classification. Keep the original for a manual review.
        pages = ()
        manual = True
    return json.dumps(
        {
            "source": {
                "instance_id": instance_id,
                "item_id": item_id,
                "revision": revision,
            },
            "pages": pages,
            "pdf": base64.b64encode(pdf).decode("ascii"),
            "manual": manual,
        },
        separators=(",", ":"),
    ).encode()


async def _route(
    hass: HomeAssistant,
    instance_id: str,
    item_id: str,
    revision: int,
    pages: tuple[str, ...],
    pdf: bytes,
    *,
    user: User | None = None,
) -> ScanResult:
    source({"instance_id": instance_id, "item_id": item_id, "revision": revision})
    entry = loaded_entry(hass)
    if entry is None:
        raise web.HTTPServiceUnavailable(reason="Utilities is unavailable")
    coordinator = entry.runtime_data
    payload = await hass.async_add_executor_job(
        _submission, instance_id, item_id, revision, pages, pdf, user is not None
    )
    if loaded_entry(hass) is not entry:
        raise web.HTTPServiceUnavailable(reason="Utilities is unavailable")
    if user is not None and not await authorized(
        hass, entry, coordinator, user.id, admin=True
    ):
        raise web.HTTPForbidden
    try:
        response = await coordinator.client.request(
            "POST", "/v1/mail-bills/intake", body=payload
        )
    except TimeoutError as err:
        raise web.HTTPGatewayTimeout from err
    except (ClientError, ResponseTooLarge) as err:
        raise web.HTTPBadGateway from err
    if loaded_entry(hass) is not entry:
        raise web.HTTPServiceUnavailable(reason="Utilities is unavailable")
    if user is not None and not await authorized(
        hass, entry, coordinator, user.id, admin=True
    ):
        raise web.HTTPForbidden
    if response.status == 409:
        try:
            problem = response.json()
        except ValueError:
            problem = None
        if isinstance(problem, dict) and problem.get("error_code") in (
            "scan_pdf_changed",
            "scan_ocr_changed",
        ):
            raise web.HTTPConflict(
                text=json.dumps(problem),
                content_type="application/json",
                headers={"Cache-Control": "no-store"},
            )
        raise web.HTTPConflict(
            reason="This Mail revision has conflicting source evidence"
        )
    if response.status != 200:
        raise web.HTTPBadGateway(reason="Utilities could not retain the Mail document")
    try:
        data = response.json()
    except ValueError as err:
        raise web.HTTPBadGateway from err
    if not isinstance(data, dict):
        raise web.HTTPBadGateway
    outcome = data.get("status")
    review = data.get("review_id")
    if outcome == "not_bill" and review is None:
        return {"status": "not_bill", "review_id": None}
    if not isinstance(review, str) or not re.fullmatch(r"[0-9a-f]{64}", review):
        raise web.HTTPBadGateway
    if outcome not in ("pending", "imported", "duplicate", "archived"):
        raise web.HTTPBadGateway
    result: ScanResult = {"status": outcome, "review_id": review}
    if outcome == "pending" and (problem := data.get("problem")) is not None:
        if not isinstance(problem, dict) or not all(
            isinstance(problem.get(key), str) for key in ("code", "message")
        ):
            raise web.HTTPBadGateway
        result["problem"] = {"code": problem["code"], "message": problem["message"]}
    return result


async def async_route_automatic_mail_scan(
    hass: HomeAssistant,
    instance_id: str,
    item_id: str,
    revision: int,
    pages: tuple[str, ...],
    pdf: bytes,
) -> Outcome:
    """In-process hook for Mail's revision-checked integration actor."""
    result = await _route(hass, instance_id, item_id, revision, pages, pdf)
    return result["status"]


async def async_route_mail_scan(
    hass: HomeAssistant, user: User, instance_id: str, item_id: str, revision: int
) -> ScanResult:
    """Resolve the browser's selected scan against Mail using the actual HA user."""
    if "ha_mail" not in hass.config.components:
        raise web.HTTPServiceUnavailable(reason="Mail is unavailable")
    module = import_module("custom_components.ha_mail.http")
    read: DocumentReader | None = getattr(module, "async_read_scan_document", None)
    if read is None:
        raise web.HTTPServiceUnavailable(reason="Update Mail to review scans")
    pages, pdf = await read(hass, user, instance_id, item_id, revision)
    return await _route(hass, instance_id, item_id, revision, pages, pdf, user=user)
