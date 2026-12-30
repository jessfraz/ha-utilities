"""Home Assistant entities and authenticated access to the Utilities read model."""

from collections.abc import Callable
from pathlib import Path

from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType
from homeassistant.setup import async_when_setup

from ._app_kit.repairs import VersionRepairs, async_check_startup_version
from .client import UtilitiesClient
from .const import CONF_BACKEND_URL, CONF_TOKEN, DOMAIN
from .coordinator import UtilitiesCoordinator
from .http import UtilitiesView
from .models import CollectionSync
from .repairs import VERSION_REPAIR

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
PLATFORMS = [Platform.SENSOR, Platform.CALENDAR]
type UtilitiesConfigEntry = ConfigEntry[UtilitiesCoordinator]


@callback
def async_track_collection_entity(
    hass: HomeAssistant,
    entry: UtilitiesConfigEntry,
    platform: Platform,
    key: str,
    add: Callable[[], None],
) -> None:
    """Reconcile pickup entities on setup and when live bindings change."""
    coordinator = entry.runtime_data
    published: bool | None = None

    @callback
    def reconcile() -> None:
        nonlocal published
        if not coordinator.active or not coordinator.last_update_success:
            return
        configured = (
            coordinator.data.summary.collection_sync
            is not CollectionSync.NOT_CONFIGURED
        )
        if configured == published:
            return
        if configured:
            add()
        else:
            # Skipping setup alone leaves an unavailable restored state in HA.
            registry = er.async_get(hass)
            identity = registry.async_get_entity_id(
                platform, DOMAIN, f"{entry.entry_id}_{key}"
            )
            if identity and (entity := registry.async_get(identity)):
                if entity.config_entry_id == entry.entry_id:
                    registry.async_remove(identity)
        published = configured

    reconcile()
    entry.async_on_unload(coordinator.async_add_listener(reconcile))


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register once; each request resolves the current loaded entry."""
    hass.http.register_view(UtilitiesView(hass))
    async_when_setup(hass, "frontend", async_setup_mail_panel)
    return True


async def async_setup_mail_panel(hass: HomeAssistant, _domain: str) -> None:
    """Mount the review page under an admin-only native Home Assistant panel."""
    from homeassistant.components.panel_custom import async_register_panel

    assets = "/utilities-review-assets"
    await hass.http.async_register_static_paths(
        [StaticPathConfig(assets, str(Path(__file__).with_name("frontend")), False)]
    )
    await async_register_panel(
        hass,
        "utilities-mail-review",
        "utilities-mail-review",
        module_url=f"{assets}/mail-review.js",
        require_admin=True,
    )


async def async_setup_entry(hass: HomeAssistant, entry: UtilitiesConfigEntry) -> bool:
    """Validate the service before publishing counts or a calendar."""
    client = UtilitiesClient(
        async_get_clientsession(hass),
        entry.data[CONF_BACKEND_URL],
        entry.data[CONF_TOKEN],
    )
    coordinator = UtilitiesCoordinator(hass, entry, client)
    try:
        await coordinator.async_config_entry_first_refresh()
    except ConfigEntryNotReady:
        await async_check_startup_version(hass, entry, VERSION_REPAIR)
        raise
    entry.runtime_data = coordinator
    entry.async_on_unload(coordinator.stop)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    coordinator.version_repairs = VersionRepairs(hass, entry, VERSION_REPAIR)
    coordinator.version_repairs.async_start()
    return True


async def async_unload_entry(hass: HomeAssistant, entry: UtilitiesConfigEntry) -> bool:
    """Invalidate late reads before the owned entities are removed."""
    coordinator = entry.runtime_data
    coordinator.active = False
    unloaded = False
    try:
        await coordinator.async_finish_water_alert()
        unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    finally:
        if unloaded:
            coordinator.stop()
        else:
            coordinator.active = True
    return unloaded
