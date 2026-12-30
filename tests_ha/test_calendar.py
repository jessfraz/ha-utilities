"""Native HA calendar reads distinguish unsupported schedules from missing data."""

from datetime import timedelta

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant.typing import ClientSessionGenerator

from custom_components.utilities import UtilitiesConfigEntry
from custom_components.utilities.diagnostics import async_get_config_entry_diagnostics

from .conftest import Backend, coverage, entity_id, json_response


@pytest.mark.parametrize("reload", [False, True])
async def test_collection_entities_follow_service_changes(
    hass: HomeAssistant,
    entry: UtilitiesConfigEntry,
    backend: Backend,
    hass_client: ClientSessionGenerator,
    reload: bool,
) -> None:
    calendar = entity_id(hass, entry, "collections_calendar", "calendar")
    count = entity_id(hass, entry, "collections")
    registry = er.async_get(hass)
    registry.async_update_entity(calendar, name="My pickups")
    backend.collections = []
    backend.stale = True
    backend.coverage = [
        coverage("usage", "unavailable", "authentication_required"),
        coverage("collections", "unsupported", "provider_not_supported"),
        coverage("bills", "partial", "document_import"),
    ]
    backend.responses["/v1/summary"] = json_response(
        {**backend.summary(), "collection_sync": "not_configured"}
    )
    backend.responses["/v1/collections"] = (503, b"{}", {})
    backend.requests.clear()
    if reload:
        assert await hass.config_entries.async_reload(entry.entry_id)
    else:
        await entry.runtime_data.async_refresh()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert not any(request.path == "/v1/collections" for request in backend.requests)
    for identity in (calendar, count):
        assert hass.states.get(identity) is None
        assert registry.async_get(identity) is None
    client = await hass_client()
    assert await (await client.get("/api/calendars")).json() == []
    status = hass.states.get(entity_id(hass, entry, "data_status"))
    assert status and status.state == "stale"
    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    assert diagnostics["collection_sync"] == "not_configured"

    # A real service with zero upcoming events still has a calendar.
    del backend.responses["/v1/collections"]
    backend.coverage = [coverage()]
    backend.responses["/v1/summary"] = json_response(
        {**backend.summary(), "collection_sync": "fresh"}
    )
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done(wait_background_tasks=True)
    state = hass.states.get(calendar)
    assert state and state.state == "off"
    restored = registry.async_get(calendar)
    assert restored and restored.name == "My pickups"
    sensor = hass.states.get(count)
    assert sensor and sensor.state == "0"
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.async_entity_ids("calendar") == [calendar]


@pytest.mark.parametrize("sync", ["fresh", "stale"])
async def test_pickups_use_only_collection_sync_freshness(
    hass: HomeAssistant,
    entry: UtilitiesConfigEntry,
    backend: Backend,
    hass_client: ClientSessionGenerator,
    sync: str,
) -> None:
    backend.responses["/v1/summary"] = json_response(
        {**backend.summary(), "stale": True, "collection_sync": sync}
    )
    await entry.runtime_data.async_refresh()
    calendar = entity_id(hass, entry, "collections_calendar", "calendar")
    client = await hass_client()
    now = dt_util.now()
    response = await client.get(
        f"/api/calendars/{calendar}",
        params={"start": now.isoformat(), "end": (now + timedelta(days=3)).isoformat()},
    )
    state = hass.states.get(calendar)
    assert state is not None
    if sync == "fresh":
        assert state.state != "unavailable"
        assert response.status == 200, await response.text()
        assert len(await response.json()) == 1
    else:
        assert state.state == "unavailable"
        assert response.status == 500
        assert "Collection data is unavailable or stale" in await response.text()


@pytest.mark.parametrize("stale", [True, False])
async def test_legacy_app_with_only_unsupported_sources_skips_calendar(
    hass: HomeAssistant,
    entry: UtilitiesConfigEntry,
    backend: Backend,
    hass_client: ClientSessionGenerator,
    stale: bool,
) -> None:
    calendar = entity_id(hass, entry, "collections_calendar", "calendar")
    backend.collections = []
    backend.stale = stale
    backend.coverage = [
        coverage(state="unsupported", reason="provider_not_supported"),
        coverage("bills", state="partial", reason="document_import"),
    ]
    backend.responses["/v1/summary"] = json_response(
        {**backend.summary(), "accounts": 2, "import_only_accounts": 1}
    )
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(calendar) is None
    client = await hass_client()
    assert await (await client.get("/api/calendars")).json() == []


@pytest.mark.parametrize("state", ["partial", "unavailable", "not_configured", None])
async def test_calendar_does_not_hide_missing_collection_access_as_unsupported(
    entry: UtilitiesConfigEntry,
    backend: Backend,
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    state: str | None,
) -> None:
    backend.collections = []
    backend.coverage = [coverage(state="unsupported")]
    if state is not None:
        backend.coverage.append(coverage(state=state))
    else:
        backend.coverage = [coverage("bills", state="complete")]
    await entry.runtime_data.async_refresh()
    calendar = entity_id(hass, entry, "collections_calendar", "calendar")
    client = await hass_client()
    response = await client.get(
        f"/api/calendars/{calendar}",
        params={
            "start": "2026-11-17T00:00:00-08:00",
            "end": "2026-11-18T00:00:00-08:00",
        },
    )
    assert response.status == 500
    assert "Collection coverage is incomplete" in await response.text()


@pytest.mark.parametrize("status", [401, 503])
async def test_calendar_keeps_transport_and_authentication_failures_visible(
    hass: HomeAssistant,
    entry: UtilitiesConfigEntry,
    backend: Backend,
    hass_client: ClientSessionGenerator,
    status: int,
) -> None:
    backend.collections = []
    backend.coverage = [coverage()]
    await entry.runtime_data.async_refresh()
    backend.responses["/v1/collections"] = (status, b"{}", {})
    client = await hass_client()
    calendar = entity_id(hass, entry, "collections_calendar", "calendar")
    now = dt_util.now()
    response = await client.get(
        f"/api/calendars/{calendar}",
        params={"start": now.isoformat(), "end": (now + timedelta(days=1)).isoformat()},
    )
    assert response.status == 500


async def test_missing_coverage_from_a_second_live_account_is_not_unsupported(
    hass: HomeAssistant,
    entry: UtilitiesConfigEntry,
    backend: Backend,
    hass_client: ClientSessionGenerator,
) -> None:
    backend.collections = []
    backend.coverage = [coverage(state="unsupported")]
    backend.responses["/v1/summary"] = json_response(
        {**backend.summary(), "accounts": 2}
    )
    await entry.runtime_data.async_refresh()
    client = await hass_client()
    calendar = entity_id(hass, entry, "collections_calendar", "calendar")
    now = dt_util.now()
    response = await client.get(
        f"/api/calendars/{calendar}",
        params={"start": now.isoformat(), "end": (now + timedelta(days=1)).isoformat()},
    )
    assert response.status == 500
    assert "Collection coverage is incomplete" in await response.text()
