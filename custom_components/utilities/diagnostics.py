"""Cached operational metadata only, never utility records or credentials."""

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from . import UtilitiesConfigEntry
from .const import DOMAIN
from .coordinator import PROVIDER_ISSUES, REPAIRS


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: UtilitiesConfigEntry
) -> dict[str, object]:
    coordinator = getattr(entry, "runtime_data", None)
    summary = coordinator.data.summary if coordinator and coordinator.data else None
    # Per-connection and per-account issues have opaque IDs. Report their
    # categories only, never the IDs, labels, or contents of a repair.
    owned = {f"{entry.entry_id}_{key}" for key in REPAIRS}
    active = {
        issue.translation_key
        for (domain, identity), issue in ir.async_get(hass).issues.items()
        if domain == DOMAIN
        and issue.active
        and (issue.config_entry_id == entry.entry_id or identity in owned)
    }
    flags = {
        key: key in active
        for key in (
            *REPAIRS,
            *sorted(PROVIDER_ISSUES),
            "stale_automatic_account",
            "stale_automatic_account_without_data",
            "version_mismatch",
        )
    }
    flags["provider_auth"] |= flags["provider_reauthentication"]
    return {
        "entry_state": entry.state.value,
        "available": bool(
            entry.state is ConfigEntryState.LOADED
            and coordinator
            and coordinator.active
            and coordinator.last_update_success
        ),
        "backend_version": coordinator.backend_version if coordinator else None,
        "last_error_type": type(coordinator.last_exception).__name__
        if coordinator and coordinator.last_exception
        else None,
        "stale": summary.stale if summary else None,
        "collection_sync": summary.collection_sync if summary else None,
        "coverage_states": sorted({row.state for row in summary.coverage})
        if summary
        else [],
        "repairs": flags,
    }
