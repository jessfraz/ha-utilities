"""The actual HA adapter, entities and Assist read the seeded Rust/SQLite service."""

import asyncio
import json
import os
from datetime import datetime, time, timedelta
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest
from aiohttp import ClientSession
from homeassistant.components.homeassistant import exposed_entities
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import llm
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import MockUser
from pytest_homeassistant.typing import ClientSessionGenerator, WebSocketGenerator

from custom_components.utilities import UtilitiesConfigEntry
from custom_components.utilities.const import CONF_BACKEND_URL, CONF_TOKEN, DOMAIN
from custom_components.utilities.mail_review import (
    async_route_automatic_mail_scan,
    is_automatic_mail_candidate,
)
from custom_components.utilities.models import page, record, text
from custom_components.utilities.usage_spike import (
    CONF_WATER_ALERT_GALLONS,
    CONF_WATER_ALERT_METER,
    CONF_WATER_ALERT_RATIO,
)
from tests_web.conftest import WebBackend
from tests_web.conftest import web_backend as web_backend

from .conftest import entity_id
from .test_assist import assist_api

_ROOT = Path(__file__).resolve().parents[1]
_TRANSPORT_ENVIRONMENT = (
    "HOME_ASSISTANT_URL",
    "HOME_ASSISTANT_TOKEN",
    "UTILITIES_URL",
    "UTILITIES_TOKEN_FILE",
)


async def run_cli(
    arguments: list[str], environment: dict[str, str] | None = None
) -> tuple[int, bytes, bytes]:
    """Run the real binary with isolated, exclusively fictional configuration."""
    binary = Path(
        os.environ.get("HA_UTILITIES_TEST_BINARY", _ROOT / "target/debug/ha-utilities")
    )
    assert await asyncio.to_thread(binary.is_file), (
        "Build the ha-utilities CLI before the native HA transport test"
    )
    process_environment = os.environ.copy()
    for name in _TRANSPORT_ENVIRONMENT:
        process_environment.pop(name, None)
    if environment is not None:
        process_environment.update(environment)
    process = await asyncio.create_subprocess_exec(
        str(binary),
        *arguments,
        env=process_environment,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        async with asyncio.timeout(10):
            stdout, stderr = await process.communicate()
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    assert process.returncode is not None
    return process.returncode, stdout, stderr


async def connect_backend(
    hass: HomeAssistant, backend: WebBackend
) -> UtilitiesConfigEntry:
    """Keep all consumers on the actual configured entry and native transport."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_BACKEND_URL: backend.origin, CONF_TOKEN: backend.token},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    entry = result["result"]
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.state is ConfigEntryState.LOADED
    return entry


@pytest.mark.parametrize("web_backend", ["bayou_only"], indirect=True)
async def test_electricity_only_has_no_collection_entities(
    hass: HomeAssistant,
    web_backend: WebBackend,
    hass_client: ClientSessionGenerator,
) -> None:
    entry = await connect_backend(hass, web_backend)
    registry = er.async_get(hass)
    assert hass.states.get(entity_id(hass, entry, "bills")) is not None
    assert not hass.states.async_entity_ids("calendar")
    assert not any(
        row.unique_id.endswith(("_collections", "_collections_calendar"))
        for row in er.async_entries_for_config_entry(registry, entry.entry_id)
    )
    client = await hass_client()
    assert await (await client.get("/api/calendars")).json() == []


async def test_native_store_read_model_is_shared_by_ha_and_assist(
    hass: HomeAssistant,
    web_backend: WebBackend,
    hass_client: ClientSessionGenerator,
    hass_user: MockUser,
) -> None:
    entry = await connect_backend(hass, web_backend)
    bills = hass.states.get(entity_id(hass, entry, "bills"))
    assert bills is not None and bills.state == "70"
    status = hass.states.get(entity_id(hass, entry, "data_status"))
    assert status is not None and status.state == "incomplete"
    client = await hass_client()
    bridge = await client.get("/api/utilities/v1/bills?limit=1")
    assert bridge.status == 200
    page = await bridge.json()
    assert len(page["items"]) == 1
    assert page["next_page"] is not None
    exposed_entities.async_expose_entity(
        hass, "conversation", entity_id(hass, entry, "data_status"), True
    )
    api = await assist_api(hass, hass_user.id)
    answer = await api.async_call_tool(llm.ToolInput("utilities__bills", {"limit": 1}))
    assert not answer.error
    assert answer.data["items"] == page["items"]
    assert answer.data["coverage"] == page["coverage"]
    assert answer.data["next_page"] == page["next_page"]
    assert answer.data["stale"] is False
    accepted = await client.post(
        "/api/utilities/v1/sync",
        json={"account": "demo-wm", "from": "2026-01-01", "to": "2026-01-02"},
    )
    assert accepted.status == 202


async def test_measured_water_alert_from_import_through_home_assistant(
    hass: HomeAssistant,
    web_backend: WebBackend,
    hass_client: ClientSessionGenerator,
    hass_ws_client: WebSocketGenerator,
    hass_access_token: str,
) -> None:
    assert await async_setup_component(hass, "persistent_notification", {})
    entry = await connect_backend(hass, web_backend)
    client = await hass_client(hass_access_token)
    socket = await hass_ws_client(hass)
    prefix = "/api/utilities/v1"
    source = b"Fictional measured and unqualified water meter days"
    digest = sha256(source).hexdigest()
    assert (
        await client.put(
            f"{prefix}/documents/{digest}",
            data=source,
            headers={"Content-Type": "application/octet-stream"},
        )
    ).status == 204
    now = dt_util.now()
    midnight = datetime.combine(
        now.date() - timedelta(days=2), time.min, dt_util.DEFAULT_TIME_ZONE
    )
    meter = "example-water"
    account = "example-water-account"

    def interval(start: datetime, hours: int, gallons: int, quality: str) -> dict:
        return {
            "kind": "meter_interval",
            "service_id": meter,
            "start": start.isoformat(),
            "end": (start + timedelta(hours=hours)).isoformat(),
            "quantity": {"value": str(gallons), "unit": "us_gallon"},
            "quality": quality,
            "sources": [{"sha256": digest, "role": "usage_export"}],
        }

    async def ingest(intervals: list[dict]) -> None:
        response = await client.post(
            f"{prefix}/imports",
            json={
                "account": {
                    "id": account,
                    "provider": "lvmwd",
                    "start_on": (now.date() - timedelta(days=40)).isoformat(),
                    "provider_account_sha256": sha256(account.encode()).hexdigest(),
                    "services": [{"id": meter, "kind": "water"}],
                },
                "currency": "USD",
                "records": intervals,
            },
        )
        assert response.status == 200, await response.text()

    async def notifications(request_id: int) -> list[dict]:
        await socket.send_json(
            {"id": request_id, "type": "persistent_notification/get"}
        )
        result = await socket.receive_json()
        assert result["success"]
        return result["result"]

    await ingest(
        [
            interval(
                midnight - timedelta(weeks=week), 24, 0 if week == 1 else 100, "actual"
            )
            for week in range(1, 5)
        ]
        + [
            interval(midnight, 12, 300, "actual"),
            # If the unknown interval counted, the newer day would look
            # complete and hide the preceding day's measured spike.
            interval(midnight + timedelta(days=1), 12, 2000, "unknown"),
            interval(midnight + timedelta(hours=36), 12, 100, "actual"),
        ]
    )
    step = await hass.config_entries.options.async_init(entry.entry_id)
    assert step["type"] is FlowResultType.FORM
    options = await hass.config_entries.options.async_configure(
        step["flow_id"],
        {
            CONF_WATER_ALERT_METER: f"{account}/{meter}",
            CONF_WATER_ALERT_RATIO: 2,
            CONF_WATER_ALERT_GALLONS: 150,
        },
    )
    assert options["type"] is FlowResultType.CREATE_ENTRY
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert await notifications(1) == []

    await ingest([interval(midnight + timedelta(hours=12), 12, 100, "actual")])
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done(wait_background_tasks=True)
    visible = await notifications(2)
    assert len(visible) == 1
    assert visible[0]["title"] == "Unusually high water use"
    assert "400 gallons" in visible[0]["message"]
    assert "100 gallons" in visible[0]["message"]
    await hass.services.async_call(
        "persistent_notification",
        "dismiss",
        {"notification_id": visible[0]["notification_id"]},
        blocking=True,
    )
    await hass.config_entries.async_reload(entry.entry_id)
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert await notifications(3) == []


async def test_actual_cli_ha_consolidation_replays_without_recreating_accounts(
    hass: HomeAssistant,
    web_backend: WebBackend,
    hass_client: ClientSessionGenerator,
    hass_user_token: str,
    hass_access_token: str,
    tmp_path: Path,
) -> None:
    await connect_backend(hass, web_backend)
    client = await hass_client(hass_access_token)
    source_bytes = b"Fictional invoice PDF source"
    source_digest = sha256(source_bytes).hexdigest()
    prefix = "/api/utilities/v1"
    assert (
        await client.put(
            f"{prefix}/documents/{source_digest}",
            data=source_bytes,
            headers={"Content-Type": "application/octet-stream"},
        )
    ).status == 204
    accounts = [
        {
            "id": name,
            "provider": "spectrum",
            "provider_account_sha256": sha256(name.encode()).hexdigest(),
            "start_on": "2025-02-01",
            "services": [{"id": f"{name}-internet", "kind": "internet"}],
        }
        for name in ["fixture-construction", "fixture-recurring"]
    ]
    imports = [
        {
            "account": account,
            "currency": "USD",
            "records": [
                {
                    "kind": "bill",
                    "reference": {
                        "kind": "invoice_number",
                        "value": f"EXAMPLE-{index}",
                    },
                    "issued_on": "2025-02-20",
                    "due_on": "2025-03-10",
                    "totals": {"new_charges_minor": 12500},
                    "sources": [{"sha256": source_digest, "role": "invoice"}],
                }
            ],
        }
        for index, account in enumerate(accounts)
    ]
    for request in imports:
        response = await client.post(f"{prefix}/imports", json=request)
        assert response.status == 200, await response.text()
    operation = {
        "source": accounts[0],
        "target": accounts[1],
        "currency": "USD",
        "expected_source_records": 1,
        "expected_target_records": 1,
    }
    request_file = tmp_path / "consolidation.json"
    await asyncio.to_thread(request_file.write_text, json.dumps(operation))
    token_file = tmp_path / "ha-token"
    await asyncio.to_thread(token_file.write_text, hass_access_token)
    arguments = [
        "--transport",
        "ha",
        "--url",
        str(client.make_url("/")).rstrip("/"),
        "--token-file",
        str(token_file),
        "--json",
        "consolidate-imports",
        str(request_file),
    ]
    for replayed in [False, True]:
        result, stdout, stderr = await run_cli(arguments)
        assert result == 0, stderr.decode()
        receipt = record(json.loads(stdout))
        assert receipt["replayed"] is replayed
        assert receipt["account_id"] == "fixture-recurring"
    for request in imports:
        response = await client.post(f"{prefix}/imports", json=request)
        assert response.status == 200
        assert record(await response.json())["replayed"] is True
    response = await client.get(f"{prefix}/accounts")
    items, _, _ = page(await response.json())
    spectrum = [
        record(item) for item in items if record(item)["provider"] == "spectrum"
    ]
    assert len(spectrum) == 1
    assert spectrum[0]["id"] == "fixture-recurring"
    response = await client.get(f"{prefix}/bills?account=fixture-recurring")
    items, _, _ = page(await response.json())
    assert len(items) == 2
    construction = next(
        record(item)
        for item in items
        if text(record(item)["id"]).startswith("fixture-construction:")
    )
    recurring = next(
        record(item)
        for item in items
        if text(record(item)["id"]).startswith("fixture-recurring:")
    )
    deleted_id = text(construction["id"])
    async with ClientSession() as native:
        response = await native.get(
            f"{web_backend.origin}/v1/bills/{deleted_id}/details",
            headers={"Authorization": f"Bearer {web_backend.token}"},
        )
        assert response.status == 200
        revision = text(record(record(await response.json())["bill"])["revision"])
    reader = await hass_client(hass_user_token)
    assert (await reader.get(f"{prefix}/bills/{deleted_id}/details")).status == 403
    result, stdout, stderr = await run_cli(
        [*arguments[:-2], "bills", "details", deleted_id]
    )
    assert result == 0, stderr.decode()
    details = record(record(json.loads(stdout))["bill"])
    assert details["revision"] == revision and details["id"] == deleted_id
    sources = record(details["record"])["sources"]
    assert isinstance(sources, list) and len(sources) == 1
    assert record(sources[0])["sha256"] == source_digest
    arguments = arguments[:-2] + [
        "purge-imported-bill",
        deleted_id,
        "--origin-id",
        "fixture-construction",
        "--expected-revision",
        revision,
        "--remove-unused-service",
        "fixture-construction-internet",
    ]
    for removed in [True, False]:
        result, stdout, stderr = await run_cli(arguments)
        assert result == 0, stderr.decode()
        receipt = record(json.loads(stdout))
        assert receipt["removed"] is removed
        assert receipt["records"] == int(removed)
        assert receipt["documents"] == 0
    wrong_revision = list(arguments)
    wrong_revision[wrong_revision.index("--expected-revision") + 1] = "0" * 64
    result, _, stderr = await run_cli(wrong_revision)
    assert result != 0
    assert record(json.loads(stderr))["status"] == 409
    assert (await client.get(f"{prefix}/bills/{deleted_id}")).status == 404
    response = await client.get(f"{prefix}/bills?account=fixture-recurring")
    items, _, _ = page(await response.json())
    assert items == [recurring]
    assert (await client.post(f"{prefix}/imports", json=imports[0])).status == 409
    response = await client.post(f"{prefix}/imports", json=imports[1])
    assert response.status == 200
    assert record(await response.json())["replayed"] is True
    response = await client.get(f"{prefix}/accounts")
    items, _, _ = page(await response.json())
    surviving = [
        record(item) for item in items if record(item)["provider"] == "spectrum"
    ]
    assert surviving == [{**spectrum[0], "services": accounts[1]["services"]}]


@pytest.mark.parametrize("revocation", ["inactive", "revoked_token"])
async def test_actual_cli_ha_transport_reads_native_bridge_and_denies_revoked_access(
    hass: HomeAssistant,
    web_backend: WebBackend,
    hass_client: ClientSessionGenerator,
    hass_user: MockUser,
    hass_user_token: str,
    tmp_path: Path,
    revocation: str,
) -> None:
    await connect_backend(hass, web_backend)
    client = await hass_client(hass_user_token)
    ha_origin = str(client.make_url("/")).rstrip("/")
    token_file = tmp_path / "ha-credential"
    await asyncio.to_thread(token_file.write_text, hass_user_token)
    await asyncio.to_thread(token_file.chmod, 0o600)

    async def bills_cli(cursor: str | None = None) -> tuple[int, bytes, bytes]:
        arguments = [
            "--transport",
            "ha",
            "--url",
            ha_origin,
            "--token-file",
            str(token_file),
            "--json",
            "bills",
            "list",
            "--limit",
            "1",
        ]
        if cursor is not None:
            arguments.extend(["--page", cursor])
        return await run_cli(arguments)

    bridge = await client.get("/api/utilities/v1/bills?limit=1")
    assert bridge.status == 200
    expected = record(await bridge.json())
    expected_items, expected_cursor, expected_coverage = page(expected, maximum=1)
    assert len(expected_items) == 1 and expected_cursor is not None
    result, stdout, stderr = await bills_cli()
    assert result == 0, stderr.decode()
    assert stderr == b""
    items, cursor, coverage = page(json.loads(stdout), maximum=1)
    assert items == expected_items
    assert cursor == expected_cursor
    assert coverage == expected_coverage
    first_bill = record(items[0])
    amount = record(first_bill["total"])
    assert type(amount["minor_units"]) is int and amount["currency"] == "USD"

    result, stdout, stderr = await bills_cli(cursor)
    assert result == 0, stderr.decode()
    following, following_cursor, following_coverage = page(
        json.loads(stdout), maximum=1
    )
    assert len(following) == 1
    assert record(following[0])["id"] != first_bill["id"]
    assert following_cursor is not None and following_cursor != cursor
    assert following_coverage == coverage

    if revocation == "inactive":
        await hass.auth.async_update_user(hass_user, is_active=False)
    else:
        refresh_token = hass.auth.async_validate_access_token(hass_user_token)
        assert refresh_token is not None
        hass.auth.async_remove_refresh_token(refresh_token)
        assert hass_user.is_active
    assert hass.auth.async_validate_access_token(hass_user_token) is None
    assert (await client.get("/api/utilities/v1/bills?limit=1")).status == 401
    result, stdout, stderr = await bills_cli()
    assert result != 0 and stdout == b""
    error = record(json.loads(stderr))
    assert error == {
        "error": "authentication_required",
        "message": "authentication required",
        "status": 401,
    }
    assert hass_user_token.encode() not in stderr
    assert web_backend.token.encode() not in stderr


@pytest.mark.parametrize("transport", ["home-assistant", "ha"])
async def test_actual_cli_home_assistant_environment_isolated_from_native(
    hass: HomeAssistant,
    web_backend: WebBackend,
    hass_client: ClientSessionGenerator,
    hass_user_token: str,
    tmp_path: Path,
    transport: str,
) -> None:
    await connect_backend(hass, web_backend)
    client = await hass_client(hass_user_token)
    ha_origin = str(client.make_url("/")).rstrip("/")
    expected_response = await client.get("/api/utilities/v1/summary")
    assert expected_response.status == 200
    expected = record(await expected_response.json())
    assert expected["accounts"] == 2 and expected["bills"] == 70

    native_token_file = tmp_path / "native-credential"
    await asyncio.to_thread(native_token_file.write_text, web_backend.token)
    await asyncio.to_thread(native_token_file.chmod, 0o600)
    environment = {
        "HOME_ASSISTANT_URL": ha_origin,
        "HOME_ASSISTANT_TOKEN": hass_user_token,
        "UTILITIES_URL": web_backend.origin,
        "UTILITIES_TOKEN_FILE": str(native_token_file),
    }
    if transport == "ha":
        # Irrelevant native settings must not even be parsed or read.
        environment["UTILITIES_URL"] = "invalid-native-origin"
        environment["UTILITIES_TOKEN_FILE"] = str(tmp_path / "missing-native-token")
    result, stdout, stderr = await run_cli(
        ["--transport", transport, "--json", "summary"], environment
    )
    assert result == 0, stderr.decode()
    assert stderr == b""
    assert record(json.loads(stdout)) == expected


async def test_actual_cli_explicit_overrides_and_native_environment(
    hass: HomeAssistant,
    web_backend: WebBackend,
    hass_client: ClientSessionGenerator,
    hass_user_token: str,
    tmp_path: Path,
) -> None:
    await connect_backend(hass, web_backend)
    client = await hass_client(hass_user_token)
    ha_origin = str(client.make_url("/")).rstrip("/")
    expected_response = await client.get("/api/utilities/v1/summary")
    assert expected_response.status == 200
    expected = record(await expected_response.json())
    native_token_file = tmp_path / "native-credential"
    await asyncio.to_thread(native_token_file.write_text, web_backend.token)
    await asyncio.to_thread(native_token_file.chmod, 0o600)
    environment = {
        "UTILITIES_URL": web_backend.origin,
        "UTILITIES_TOKEN_FILE": str(native_token_file),
        "HOME_ASSISTANT_URL": "invalid-unused-origin",
        "HOME_ASSISTANT_TOKEN": "fictional-wrong-unused-token",
    }
    result, stdout, stderr = await run_cli(
        ["--transport", "native", "--json", "summary"], environment
    )
    assert result == 0, stderr.decode()
    assert stderr == b""
    assert record(json.loads(stdout)) == expected

    ha_token_file = tmp_path / "ha-explicit-credential"
    await asyncio.to_thread(ha_token_file.write_text, hass_user_token)
    await asyncio.to_thread(ha_token_file.chmod, 0o600)
    arguments = [
        "--transport",
        "home-assistant",
        "--url",
        ha_origin,
        "--token-file",
        str(ha_token_file),
        "--json",
        "summary",
    ]
    result, stdout, stderr = await run_cli(arguments, environment)
    assert result == 0, stderr.decode()
    assert stderr == b""
    assert record(json.loads(stdout)) == expected

    # A failed explicit override cannot fall back to a valid HA environment.
    arguments[5] = str(tmp_path / "missing-explicit-token")
    environment.update(
        HOME_ASSISTANT_URL=ha_origin, HOME_ASSISTANT_TOKEN=hass_user_token
    )
    result, stdout, stderr = await run_cli(arguments, environment)
    assert result != 0 and stdout == b""
    error = record(json.loads(stderr))
    assert error["error"] == "credential_file_unavailable"
    assert error["status"] is None
    assert hass_user_token.encode() not in stderr
    assert web_backend.token.encode() not in stderr


async def test_actual_cli_missing_ha_environment_never_falls_back_to_native(
    hass: HomeAssistant,
    web_backend: WebBackend,
    hass_client: ClientSessionGenerator,
    hass_user_token: str,
    tmp_path: Path,
) -> None:
    await connect_backend(hass, web_backend)
    client = await hass_client(hass_user_token)
    native_token_file = tmp_path / "native-credential"
    await asyncio.to_thread(native_token_file.write_text, web_backend.token)
    await asyncio.to_thread(native_token_file.chmod, 0o600)
    environment = {
        "HOME_ASSISTANT_URL": str(client.make_url("/")).rstrip("/"),
        "HOME_ASSISTANT_TOKEN": hass_user_token,
        "UTILITIES_URL": web_backend.origin,
        "UTILITIES_TOKEN_FILE": str(native_token_file),
    }
    for missing, expected_error in (
        ("HOME_ASSISTANT_URL", "url_required"),
        ("HOME_ASSISTANT_TOKEN", "credential_required"),
    ):
        incomplete = {
            name: value for name, value in environment.items() if name != missing
        }
        result, stdout, stderr = await run_cli(
            ["--transport", "home-assistant", "--json", "summary"], incomplete
        )
        assert result != 0 and stdout == b""
        error = record(json.loads(stderr))
        assert error["error"] == expected_error
        assert error["status"] is None
        assert hass_user_token.encode() not in stderr
        assert web_backend.token.encode() not in stderr


async def test_paper_bill_handoff_retains_original_for_admin_review(
    hass: HomeAssistant,
    web_backend: WebBackend,
    hass_client: ClientSessionGenerator,
    hass_user_token: str,
) -> None:
    await connect_backend(hass, web_backend)
    source = str(UUID("12345678-1111-4444-9999-123456789abc"))
    pdf = b"%PDF-1.4 original example water bill"
    text_pages = (
        "Las Virgenes Municipal Water District\n"
        "Account Number: 00000-00042\n"
        "Invoice Number: FAKE-123\nInvoice Date: 2026-10-01\n"
        "Amount Due: $50.00",
    )
    assert is_automatic_mail_candidate(
        "Example Issuer", "A water utility bill has a payment due."
    )
    assert not is_automatic_mail_candidate("Example Sender", "A household note")
    for _ in range(2):
        assert (
            await async_route_automatic_mail_scan(
                hass, source, "fictional-water", 3, text_pages, pdf
            )
            == "pending"
        )
    prefix = "/api/utilities/v1/mail-bills"
    admin = await hass_client()
    reader = await hass_client(hass_user_token)
    assert (await reader.get(prefix)).status == 403
    queue_response = await admin.get(prefix)
    assert queue_response.status == 200
    rows = record(await queue_response.json())["items"]
    assert isinstance(rows, list) and len(rows) == 1
    review = record(rows[0])
    assert review["status"] == "pending"
    assert review["source"] == {
        "instance_id": source,
        "item_id": "fictional-water",
        "revision": 3,
    }
    assert str(42).zfill(10) not in json.dumps(review)
    review_path = f"{prefix}/reviews/{text(review['id'])}"
    assert (await reader.get(f"{review_path}/document")).status == 403
    retained = await admin.get(f"{review_path}/document")
    assert retained.status == 200
    assert retained.headers["Content-Type"] == "application/pdf"
    assert await retained.read() == pdf
    assert (await admin.post(f"{prefix}/intake", json={})).status == 404
    assert (
        await admin.post(f"{prefix}/scan", json={"instance_id": source})
    ).status == 400
    filed = await admin.post(f"{review_path}/review", json={"action": "archive"})
    assert filed.status == 200
    assert record(await filed.json())["status"] == "archived"
    assert record(await (await admin.get(prefix)).json())["items"] == []
    assert await (await admin.get(f"{review_path}/document")).read() == pdf


async def test_mail_cli_bridges_a_pinned_scan_and_reports_changed_evidence(
    hass: HomeAssistant,
    web_backend: WebBackend,
    hass_client: ClientSessionGenerator,
    hass_access_token: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await connect_backend(hass, web_backend)
    admin = await hass_client(hass_access_token)
    scope = {
        "instance_id": "12345678-1111-4444-9999-123456789abc",
        "item_id": "fixture",
        "revision": 3,
    }
    pdf = b"%PDF-1.4 original private example"

    async def read(
        ha: HomeAssistant, user: object, instance: str, item: str, revision: int
    ) -> tuple[tuple[str, ...], bytes]:
        assert ha is hass and user is not None
        assert (instance, item, revision) == tuple(scope.values())
        return ("Spectrum\nAccount Number: 0000000042",), pdf

    hass.config.components.add("ha_mail")
    monkeypatch.setattr(
        "custom_components.utilities.mail_review.import_module",
        lambda name: SimpleNamespace(async_read_scan_document=read),
    )
    env = {
        "HOME_ASSISTANT_URL": str(admin.make_url("/")).rstrip("/"),
        "HOME_ASSISTANT_TOKEN": hass_access_token,
    }
    path = tmp_path / "scan.json"
    await asyncio.to_thread(path.write_text, json.dumps(scope))
    args = ["--transport", "home-assistant", "--json", "mail-bills", "scan", str(path)]
    result, stdout, stderr = await run_cli(args, env)
    assert result == 0 and stderr == b""
    saved = record(json.loads(stdout))
    assert saved["status"] == "pending"
    assert record(saved["problem"])["code"] == "missing_issue_date"
    pdf = b"%PDF-1.4 changed private example"
    result, stdout, stderr = await run_cli(args, env)
    assert result != 0 and stdout == b""
    error = record(json.loads(stderr))
    assert error["error"] == "scan_pdf_changed"
    assert "No bill changed." in text(error["message"])
    assert b"0000000042" not in stderr and pdf not in stderr
    assert hass_access_token.encode() not in stderr
    queue = record(await (await admin.get("/api/utilities/v1/mail-bills")).json())
    items = queue["items"]
    assert isinstance(items, list) and len(items) == 1
    assert record(items[0])["id"] == saved["review_id"]
