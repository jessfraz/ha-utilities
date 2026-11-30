"""Provider sign-in is repaired through native HA, retaining account ownership."""

import asyncio
import json

import pytest
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component
from pytest_homeassistant.typing import ClientSessionGenerator

from custom_components.utilities import UtilitiesConfigEntry
from custom_components.utilities.const import DOMAIN

from .conftest import Backend, coverage, json_response

CONNECTION_ID = "10000000-0000-4000-8000-000000000001"
JOB_ID = "20000000-0000-4000-8000-000000000001"
SIGN_IN = "https://bayou.energy/companies/12345/onboard/fictional-private-link"


async def auth_issue(
    hass: HomeAssistant, entry: UtilitiesConfigEntry, backend: Backend
) -> str:
    backend.accounts[0]["connection_id"] = CONNECTION_ID
    backend.connections = [
        {"id": CONNECTION_ID, "utility_name": "Example Electric Company"}
    ]
    backend.coverage = [coverage("usage", "unavailable", "authentication_required")]
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done(wait_background_tasks=True)
    issues = [
        issue
        for issue in ir.async_get(hass).issues.values()
        if issue.translation_key == "provider_reauthentication"
    ]
    assert len(issues) == 1
    return issues[0].issue_id


def connection_response(backend: Backend, *, authenticated: bool) -> None:
    backend.responses[f"/v1/connections/{CONNECTION_ID}/refresh"] = json_response(
        {
            "id": CONNECTION_ID,
            "provider": "bayou",
            "linked_account_ids": ["example-account"],
            "state": "connected" if authenticated else "awaiting_authorization",
            "auth_status": "authenticated"
            if authenticated
            else "onboarding_mfa_needed",
        }
    )
    backend.responses[f"/v1/connections/{CONNECTION_ID}/authorization"] = json_response(
        {"url": SIGN_IN}
    )


async def test_live_auth_failure_creates_an_owned_fixable_native_repair(
    hass: HomeAssistant, entry: UtilitiesConfigEntry, backend: Backend
) -> None:
    await auth_issue(hass, entry, backend)
    issues = [
        issue
        for issue in ir.async_get(hass).issues.values()
        if issue.translation_key == "provider_reauthentication"
    ]
    assert len(issues) == 1
    issue = issues[0]
    assert issue.is_fixable and issue.config_entry_id == entry.entry_id
    assert issue.data == {"connection_id": CONNECTION_ID}
    assert issue.translation_placeholders == {"utility": "Example Electric Company"}
    assert "sign_up" not in json.dumps(issue.to_json())
    assert (
        ir.async_get(hass).async_get_issue(DOMAIN, f"{entry.entry_id}_provider_auth")
        is None
    )


async def test_native_fix_opens_existing_sign_in_and_backfills_only_after_verification(
    hass: HomeAssistant,
    entry: UtilitiesConfigEntry,
    backend: Backend,
    hass_client: ClientSessionGenerator,
) -> None:
    issue_id = await auth_issue(hass, entry, backend)
    connection_response(backend, authenticated=False)
    assert await async_setup_component(hass, "repairs", {})
    client = await hass_client()
    response = await client.post(
        "/api/repairs/issues/fix", json={"handler": DOMAIN, "issue_id": issue_id}
    )
    assert response.status == 200
    flow = await response.json()
    assert flow["type"] == "external" and flow["url"] == SIGN_IN
    issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert SIGN_IN not in json.dumps(issue.to_json())
    route = f"/api/repairs/issues/fix/{flow['flow_id']}"
    waiting = await (await client.post(route, json={})).json()
    assert waiting["type"] == "external"
    assert not any(row.path == "/v1/sync" for row in backend.requests)
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is not None
    connection_response(backend, authenticated=True)
    verified = await (await client.post(route, json={})).json()
    assert verified["type"] == "external_done"
    backend.responses["/v1/sync"] = json_response(
        {"id": JOB_ID, "account_id": "example-account", "state": "running"}, 202
    )
    backend.responses[f"/v1/sync/{JOB_ID}"] = json_response(
        {"id": JOB_ID, "account_id": "example-account", "state": "partial"}
    )
    backend.coverage = [
        coverage("services"),
        coverage("usage", "partial", "interval_gaps_or_data_not_ready"),
    ]
    progress = await (await client.post(route, json={})).json()
    assert progress["type"] == "progress"
    await hass.async_block_till_done(wait_background_tasks=True)
    result = await (await client.post(route, json={})).json()
    assert result["type"] == "create_entry"
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None
    assert [
        json.loads(row.body) for row in backend.requests if row.path == "/v1/sync"
    ] == [{"account": "example-account", "range": "all"}]
    assert not any(
        row.path.endswith("/bind")
        or row.path == "/v1/connections"
        and row.method == "POST"
        for row in backend.requests
    )


async def test_verified_sign_in_advances_native_flow_without_another_confirmation(
    hass: HomeAssistant,
    entry: UtilitiesConfigEntry,
    backend: Backend,
    hass_client: ClientSessionGenerator,
) -> None:
    issue_id = await auth_issue(hass, entry, backend)
    connection_response(backend, authenticated=False)
    assert await async_setup_component(hass, "repairs", {})
    client = await hass_client()
    flow = await (
        await client.post(
            "/api/repairs/issues/fix", json={"handler": DOMAIN, "issue_id": issue_id}
        )
    ).json()
    assert flow["type"] == "external"
    changed = asyncio.Event()

    @callback
    def flow_changed(event: Event) -> None:
        if event.data.get("flow_id") == flow["flow_id"]:
            changed.set()

    unsubscribe = hass.bus.async_listen("data_entry_flow_progressed", flow_changed)
    route = f"/api/repairs/issues/fix/{flow['flow_id']}"
    try:
        connection_response(backend, authenticated=True)
        await asyncio.wait_for(changed.wait(), 6)
        advanced = await (await client.get(route)).json()
        assert advanced["type"] == "progress" and advanced["step_id"] == "backfill"
    finally:
        unsubscribe()
        await client.delete(route)


@pytest.mark.parametrize(
    "failure",
    [
        "unsafe_link",
        "ownership_changed",
        "backend_unavailable",
        "ownership_unavailable",
    ],
)
async def test_native_fix_preserves_issue_and_accounts_on_failed_preflight(
    hass: HomeAssistant,
    entry: UtilitiesConfigEntry,
    backend: Backend,
    hass_client: ClientSessionGenerator,
    failure: str,
) -> None:
    issue_id = await auth_issue(hass, entry, backend)
    connection_response(backend, authenticated=False)
    if failure == "unsafe_link":
        backend.responses[f"/v1/connections/{CONNECTION_ID}/authorization"] = (
            json_response({"url": "https://untrusted.invalid/onboard/private"})
        )
    elif failure == "ownership_changed":
        backend.accounts[0]["connection_id"] = "10000000-0000-4000-8000-000000000002"
    elif failure == "ownership_unavailable":
        backend.responses["/v1/accounts"] = (503, b"{}", {})
    else:
        backend.responses[f"/v1/connections/{CONNECTION_ID}/refresh"] = (503, b"{}", {})
    assert await async_setup_component(hass, "repairs", {})
    client = await hass_client()
    result = await (
        await client.post(
            "/api/repairs/issues/fix", json={"handler": DOMAIN, "issue_id": issue_id}
        )
    ).json()
    assert result["type"] == "abort" and result["reason"] == "provider_unavailable"
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is not None
    assert not any(row.path == "/v1/sync" for row in backend.requests)


async def test_closing_native_sign_in_cancels_polling_and_preserves_the_repair(
    hass: HomeAssistant,
    entry: UtilitiesConfigEntry,
    backend: Backend,
    hass_client: ClientSessionGenerator,
) -> None:
    issue_id = await auth_issue(hass, entry, backend)
    connection_response(backend, authenticated=False)
    assert await async_setup_component(hass, "repairs", {})
    client = await hass_client()
    result = await (
        await client.post(
            "/api/repairs/issues/fix", json={"handler": DOMAIN, "issue_id": issue_id}
        )
    ).json()
    assert result["type"] == "external"
    assert (
        await client.delete(f"/api/repairs/issues/fix/{result['flow_id']}")
    ).status == 200
    backend.requests.clear()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert not backend.requests
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is not None


async def test_auth_repairs_preserve_other_connections_and_unavailable_evidence(
    hass: HomeAssistant, entry: UtilitiesConfigEntry, backend: Backend
) -> None:
    first = await auth_issue(hass, entry, backend)
    other_connection = "10000000-0000-4000-8000-000000000002"
    backend.accounts.append(
        {
            **backend.accounts[0],
            "id": "other-account",
            "connection_id": other_connection,
        }
    )
    backend.connections.append({"id": other_connection, "utility_name": "Other Energy"})
    other_auth = {
        **coverage("usage", "unavailable", "authentication_required"),
        "account_id": "other-account",
    }
    backend.coverage.append(other_auth)
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done(wait_background_tasks=True)
    registry = ir.async_get(hass)
    issues = [
        issue
        for issue in registry.issues.values()
        if issue.translation_key == "provider_reauthentication"
    ]
    assert len(issues) == 2
    (other,) = (issue for issue in issues if issue.issue_id != first)
    backend.coverage = [coverage("services"), other_auth]
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert registry.async_get_issue(DOMAIN, first) is None
    assert registry.async_get_issue(DOMAIN, other.issue_id) == other
    backend.coverage = [{**other_auth, "reason": "provider_unavailable"}]
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert registry.async_get_issue(DOMAIN, other.issue_id) == other


async def test_failed_backfill_keeps_native_auth_repair_open(
    hass: HomeAssistant,
    entry: UtilitiesConfigEntry,
    backend: Backend,
    hass_client: ClientSessionGenerator,
) -> None:
    issue_id = await auth_issue(hass, entry, backend)
    connection_response(backend, authenticated=True)
    backend.responses["/v1/sync"] = json_response(
        {
            "id": JOB_ID,
            "account_id": "example-account",
            "state": "failed",
        },
        202,
    )
    assert await async_setup_component(hass, "repairs", {})
    client = await hass_client()
    flow = await (
        await client.post(
            "/api/repairs/issues/fix", json={"handler": DOMAIN, "issue_id": issue_id}
        )
    ).json()
    assert flow["type"] == "progress"
    await hass.async_block_till_done(wait_background_tasks=True)
    result = await (
        await client.post(f"/api/repairs/issues/fix/{flow['flow_id']}", json={})
    ).json()
    assert result["type"] == "abort" and result["reason"] == "sync_failed"
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is not None
