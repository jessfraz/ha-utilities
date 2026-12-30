"""Entry-owned polling with explicit provider coverage."""

import asyncio
import logging
from datetime import date, datetime, timedelta
from hashlib import sha256
from urllib.parse import urlencode
from uuid import UUID

from aiohttp import ClientError
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from ._app_kit.repairs import VersionRepairs
from ._app_kit.versions import ReleaseVersion
from .client import ResponseTooLarge, UtilitiesClient
from .const import DOMAIN, MAX_CALENDAR_ROWS
from .energy import async_update as async_update_energy
from .models import (
    AccountIdentity,
    Collection,
    CollectionCoverage,
    CollectionSync,
    Coverage,
    ProviderId,
    Snapshot,
    StaleAutomaticAccount,
    Summary,
    Usage,
    page,
    record,
    text,
    valid_system,
)
from .repairs import AUTH_REASONS
from .usage_spike import WaterAlert, WaterAlertOptions

_LOGGER = logging.getLogger(__name__)
REPAIRS = (
    "provider_credentials",
    "provider_auth",
    "coverage_incomplete",
    "stale_data",
    "energy_statistics",
)
PROVIDER_ISSUES = {"provider_reauthentication", "provider_usage_delayed"}
type RepairIdentities = tuple[
    dict[str, AccountIdentity], dict[str, str], dict[str, set[str]]
]


class UtilitiesCoordinator(DataUpdateCoordinator[Snapshot]):
    """Core owns the shared HTTP session and cancels entry-owned polling."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        client: UtilitiesClient,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            config_entry=entry,
            update_interval=timedelta(minutes=5),
        )
        self.client = client
        self.entry = entry
        self.active = True
        self.backend_version: str | None = None
        self.version_repairs: VersionRepairs | None = None
        self._automatic_accounts: tuple[StaleAutomaticAccount, ...] = ()
        self._labels_task: asyncio.Task[None] | None = None
        self._auth_task: asyncio.Task[None] | None = None
        self._auth_coverage: tuple[Coverage, ...] = ()
        self._repairable_auth_accounts: set[str] = set()
        self._identity_task: asyncio.Task[RepairIdentities] | None = None
        self._water_alert: WaterAlert | None = None
        self._water_alert_task: asyncio.Task[None] | None = None

    @callback
    def stop(self) -> None:
        """Block late network completions from recreating entry-owned Repairs."""
        self.active = False
        if self._labels_task is not None:
            self._labels_task.cancel()
        if self._auth_task is not None:
            self._auth_task.cancel()
        if self._identity_task is not None:
            self._identity_task.cancel()
        if self._water_alert_task is not None:
            self._water_alert_task.cancel()
        for issue in REPAIRS:
            ir.async_delete_issue(self.hass, DOMAIN, f"{self.entry.entry_id}_{issue}")
        self._async_update_automatic_repairs((), {})
        for (domain, identity), issue in tuple(ir.async_get(self.hass).issues.items()):
            if (
                domain == DOMAIN
                and issue.config_entry_id == self.entry.entry_id
                and issue.translation_key in PROVIDER_ISSUES
            ):
                ir.async_delete_issue(self.hass, domain, identity)

    @callback
    def _async_schedule_auth_repairs(self, coverage: tuple[Coverage, ...]) -> None:
        """Provider ownership lookups cannot block the normal read model."""
        self._auth_coverage = coverage
        existing = any(
            domain == DOMAIN
            and issue.config_entry_id == self.entry.entry_id
            and issue.translation_key in PROVIDER_ISSUES
            for (domain, _), issue in ir.async_get(self.hass).issues.items()
        )
        if not existing and not any(row.reason in AUTH_REASONS for row in coverage):
            return
        if self._auth_task is None or self._auth_task.done():
            self._auth_task = self.entry.async_create_background_task(
                self.hass,
                self._async_refresh_auth_repairs(),
                "Utility sign-in Repairs",
                eager_start=False,
            )

    async def _async_refresh_auth_repairs(self) -> None:
        try:
            accounts, connections, verified = await self._repair_identities()
            owned: dict[str, set[str]] = {}
            for account in accounts.values():
                if (
                    account.provider is ProviderId.BAYOU
                    and account.connection_id is not None
                ):
                    identity = str(UUID(account.connection_id))
                    if identity not in connections:
                        raise ValueError("Missing provider connection")
                    owned.setdefault(identity, set()).add(account.id)
        except (
            ClientError,
            TimeoutError,
            ResponseTooLarge,
            ValueError,
            UpdateFailed,
            ConfigEntryAuthFailed,
        ):
            _LOGGER.debug("Cannot refresh utility sign-in Repair ownership")
            return
        if not self.active or self.entry.state in {
            ConfigEntryState.UNLOAD_IN_PROGRESS,
            ConfigEntryState.NOT_LOADED,
        }:
            return
        coverage = self._auth_coverage
        auth = {row.account_id for row in coverage if row.reason in AUTH_REASONS}
        self._repairable_auth_accounts = set().union(*owned.values())
        if auth <= self._repairable_auth_accounts:
            ir.async_delete_issue(
                self.hass, DOMAIN, f"{self.entry.entry_id}_provider_auth"
            )
        for connection, account_ids in owned.items():
            issue_id = f"{self.entry.entry_id}_provider_auth_{connection}"
            delayed_id = f"{self.entry.entry_id}_provider_usage_{connection}"
            if account_ids & auth:
                ir.async_delete_issue(self.hass, DOMAIN, delayed_id)
                ir.async_create_issue(
                    self.hass,
                    DOMAIN,
                    issue_id,
                    config_entry_id=self.entry.entry_id,
                    is_fixable=True,
                    is_persistent=True,
                    severity=ir.IssueSeverity.WARNING,
                    translation_key="provider_reauthentication",
                    translation_placeholders={"utility": connections[connection]},
                    data={"connection_id": connection},
                )
                continue
            registry = ir.async_get(self.hass)
            if verified.get(connection) != account_ids or not any(
                registry.async_get_issue(DOMAIN, key) for key in (issue_id, delayed_id)
            ):
                continue
            if not self.services_verified(account_ids, coverage):
                continue
            try:
                recent = await self._async_recent_usage(account_ids, coverage)
            except (
                ClientError,
                TimeoutError,
                ResponseTooLarge,
                ValueError,
                UpdateFailed,
                ConfigEntryAuthFailed,
            ):
                _LOGGER.debug("Cannot verify utility history after sign-in")
                recent = False
            if not self.active or coverage is not self._auth_coverage:
                return
            if recent:
                ir.async_delete_issue(self.hass, DOMAIN, delayed_id)
            else:
                ir.async_create_issue(
                    self.hass,
                    DOMAIN,
                    delayed_id,
                    config_entry_id=self.entry.entry_id,
                    is_fixable=False,
                    is_persistent=True,
                    severity=ir.IssueSeverity.WARNING,
                    translation_key="provider_usage_delayed",
                    translation_placeholders={"utility": connections[connection]},
                )
            ir.async_delete_issue(self.hass, DOMAIN, issue_id)

    @staticmethod
    def services_verified(
        account_ids: set[str], coverage: tuple[Coverage, ...]
    ) -> bool:
        """Require fresh service discovery without an authentication error."""
        now = dt_util.utcnow()
        return not any(
            row.account_id in account_ids and row.reason in AUTH_REASONS
            for row in coverage
        ) and account_ids <= {
            row.account_id
            for row in coverage
            if row.capability == "services"
            and row.state == "complete"
            and -300 <= (now - row.checked_at).total_seconds() < 24 * 3600
        }

    async def _async_recent_usage(
        self, account_ids: set[str], coverage: tuple[Coverage, ...]
    ) -> bool:
        """An actual recent reading overlaps the next seven-day sync window."""
        now = dt_util.utcnow()
        cutoff = (now - timedelta(days=6)).date()
        for account in account_ids:
            owned = [row for row in coverage if row.account_id == account]
            usage = [row for row in owned if row.capability == "usage"]
            if len(usage) != 1 or not (
                -300 <= (now - usage[0].checked_at).total_seconds() < 24 * 3600
            ):
                return False
            if usage[0].state == "unsupported":
                continue
            if usage[0].state not in {"complete", "partial"}:
                return False
            query = {
                "account": account,
                "from": cutoff.isoformat(),
                "to": now.date().isoformat(),
                "limit": "1",
            }
            items, _, current = page(
                await self.read("/v1/usage?" + urlencode(query)), maximum=1
            )
            if not self.active or any(
                row.account_id == account and row.reason in AUTH_REASONS
                for row in current
            ):
                return False
            if not items:
                return False
            reading = Usage.parse(items[0])
            if reading.account_id != account:
                raise ValueError("Usage account ownership changed")
            if reading.start.date() < cutoff or reading.end > now + timedelta(
                minutes=5
            ):
                return False
        return True

    @callback
    def _async_update_automatic_repairs(
        self, accounts: tuple[StaleAutomaticAccount, ...], labels: dict[str, str]
    ) -> None:
        """Keep dismissals for ongoing issues and remove resolved accounts."""
        prefix = f"{self.entry.entry_id}_stale_automatic_account_"
        current = {
            prefix + sha256(account.account_id.encode()).hexdigest()
            for account in accounts
        }
        for (domain, identity), issue in tuple(ir.async_get(self.hass).issues.items()):
            if (
                domain == DOMAIN
                and identity.startswith(prefix)
                and issue.config_entry_id == self.entry.entry_id
                and identity not in current
            ):
                ir.async_delete_issue(self.hass, DOMAIN, identity)
        for account in accounts:
            if account.account_id not in labels:
                # A failed/slow optional identity read does not resolve an
                # ongoing issue or discard its last known company label.
                continue
            identity = sha256(account.account_id.encode()).hexdigest()
            placeholders = {"account": labels[account.account_id]}
            key = "stale_automatic_account_without_data"
            if account.last_data_at is not None:
                key = "stale_automatic_account"
                placeholders["last_data_date"] = (
                    dt_util.as_local(account.last_data_at).date().isoformat()
                )
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                prefix + identity,
                config_entry_id=self.entry.entry_id,
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key=key,
                translation_placeholders=placeholders,
            )

    @callback
    def _async_schedule_automatic_repairs(
        self, accounts: tuple[StaleAutomaticAccount, ...]
    ) -> None:
        """Repair labels never gate Summary, calendar or Energy polling."""
        self._automatic_accounts = accounts
        self._async_update_automatic_repairs(accounts, {})
        if not accounts:
            if self._labels_task is not None:
                self._labels_task.cancel()
            return
        if self._labels_task is None or self._labels_task.done():
            self._labels_task = self.entry.async_create_background_task(
                self.hass,
                self._async_refresh_labels(accounts),
                "Utilities Repair labels",
                eager_start=False,
            )

    async def _async_refresh_labels(
        self, accounts: tuple[StaleAutomaticAccount, ...]
    ) -> None:
        try:
            labels = await self.account_labels(accounts)
        except (
            ClientError,
            TimeoutError,
            ResponseTooLarge,
            ValueError,
            UpdateFailed,
            ConfigEntryAuthFailed,
        ):
            _LOGGER.debug("Cannot refresh Utilities Repair labels")
            return
        if self.active and self.entry.state not in {
            ConfigEntryState.UNLOAD_IN_PROGRESS,
            ConfigEntryState.NOT_LOADED,
        }:
            self._async_update_automatic_repairs(self._automatic_accounts, labels)

    async def read(self, path: str) -> object:
        response = await self.client.request("GET", path)
        if response.status in {401, 403}:
            raise ConfigEntryAuthFailed("The Utilities credential was rejected")
        if response.status != 200:
            raise UpdateFailed("Utilities is unavailable")
        return response.json()

    @callback
    def _async_schedule_water_alert(self, summary: Summary) -> None:
        if self._water_alert_task is not None and not self._water_alert_task.done():
            return
        options = WaterAlertOptions.configured(self.entry.options)
        if self._water_alert is not None and self._water_alert.options != options:
            self._water_alert = None
        if options is None or summary.last_imported_at is None:
            return
        if self._water_alert is None:
            self._water_alert = WaterAlert(self.hass, self.entry.entry_id, options)
        self._water_alert_task = self.entry.async_create_background_task(
            self.hass,
            self._async_check_water_alert(self._water_alert, summary.last_imported_at),
            "Utilities water use check",
            eager_start=False,
        )

    async def async_finish_water_alert(self) -> None:
        """Cancel the read or let an already-shown alert finish saving."""
        task = self._water_alert_task
        if task is None or task.done():
            return
        if self._water_alert is None or not self._water_alert.saving:
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def _async_check_water_alert(
        self, water_alert: WaterAlert, imported_at: datetime
    ) -> None:
        try:
            await water_alert.async_check(
                imported_at,
                self.read,
                lambda: (
                    self.active
                    and self.entry.state is ConfigEntryState.LOADED
                    and WaterAlertOptions.configured(self.entry.options)
                    == water_alert.options
                ),
            )
        except (
            ClientError,
            ConfigEntryAuthFailed,
            OSError,
            ResponseTooLarge,
            TimeoutError,
            UpdateFailed,
            ValueError,
        ):
            _LOGGER.debug("Cannot check measured water use")

    async def identity_rows(self, route: str) -> list[object]:
        """Read one bounded listing, never a separate request for each account."""
        rows: list[object] = []
        cursor: str | None = None
        seen: set[str] = set()
        while len(rows) < 1000:
            limit = min(100, 1000 - len(rows))
            query = {"limit": str(limit)}
            if cursor is not None:
                query["page"] = cursor
            items, cursor, _ = page(
                await self.read(route + "?" + urlencode(query)), maximum=limit
            )
            rows.extend(items)
            if cursor is None:
                return rows
            if cursor in seen or not items:
                raise ValueError("Non-advancing identity page")
            seen.add(cursor)
        raise ValueError("Incomplete account identity listing")

    async def account_labels(
        self, stale: tuple[StaleAutomaticAccount, ...]
    ) -> dict[str, str]:
        """Company comes from the canonical connection or the closed provider."""
        if not stale:
            return {}
        accounts, connections, _ = await self._repair_identities()
        if any(account.account_id not in accounts for account in stale):
            raise ValueError("Missing automatic account identity")
        return {
            account.account_id: accounts[account.account_id].label(connections)
            for account in stale
        }

    async def _repair_identities(self) -> RepairIdentities:
        """Concurrent Repair readers share one bounded identity snapshot."""
        if self._identity_task is None or self._identity_task.done():
            self._identity_task = self.entry.async_create_background_task(
                self.hass,
                self._read_repair_identities(),
                "Utilities Repair identities",
                eager_start=False,
            )
        return await asyncio.shield(self._identity_task)

    async def _read_repair_identities(self) -> RepairIdentities:
        accounts: dict[str, AccountIdentity] = {}
        for value in await self.identity_rows("/v1/accounts"):
            account = AccountIdentity.parse(value)
            if account.id in accounts:
                raise ValueError("Repeated account identity")
            accounts[account.id] = account
        connections: dict[str, str] = {}
        verified: dict[str, set[str]] = {}
        if any(account.connection_id is not None for account in accounts.values()):
            for value in await self.identity_rows("/v1/connections"):
                row = record(value)
                identity = text(row.get("id"))
                if identity in connections:
                    raise ValueError("Repeated connection identity")
                connections[identity] = text(row.get("utility_name"), max_length=500)
                linked = row.get("linked_account_ids")
                if (
                    row.get("provider") == "bayou"
                    and row.get("state") == "connected"
                    and row.get("auth_status") == "authenticated"
                    and isinstance(linked, list)
                    and 1 <= len(linked) <= 100
                ):
                    ids = {text(value) for value in linked}
                    if len(ids) == len(linked):
                        verified[identity] = ids
        return accounts, connections, verified

    async def collections(
        self, start: str, end: str
    ) -> tuple[tuple[Collection, ...], CollectionCoverage]:
        """Read a bounded calendar window; never silently drop another page."""
        rows: list[Collection] = []
        identities: set[str] = set()
        cursors: set[str] = set()
        cursor: str | None = None
        current_coverage: tuple[Coverage, ...] = ()
        coverage_pages: list[Coverage] = []
        while len(rows) < MAX_CALENDAR_ROWS:
            query = {"from": start, "to": end, "limit": "100"}
            if cursor is not None:
                query["page"] = cursor
            items, cursor, current_coverage = page(
                await self.read("/v1/collections?" + urlencode(query))
            )
            coverage_pages.extend(current_coverage)
            for item in items:
                collection = Collection.parse(item)
                if collection.id in identities:
                    raise ValueError("Repeated collection")
                identities.add(collection.id)
                rows.append(collection)
            if cursor is None:
                collection_coverage = [
                    row for row in coverage_pages if row.capability == "collections"
                ]
                eligible = [
                    row for row in collection_coverage if row.state != "unsupported"
                ]
                if collection_coverage and not eligible and not rows:
                    return (), CollectionCoverage.UNSUPPORTED
                now = dt_util.utcnow()
                complete = bool(eligible) and all(
                    row.state == "complete"
                    and row.start is not None
                    and row.end is not None
                    and row.start.date() <= date.fromisoformat(start)
                    and row.end.date() > date.fromisoformat(end)
                    and -300 <= (now - row.checked_at).total_seconds() < 24 * 3600
                    for row in eligible
                )
                return tuple(rows), (
                    CollectionCoverage.COMPLETE
                    if complete
                    else CollectionCoverage.INCOMPLETE
                )
            if cursor in cursors or not items:
                raise ValueError("Non-advancing collection page")
            cursors.add(cursor)
        return tuple(rows), CollectionCoverage.INCOMPLETE

    async def _async_update_data(self) -> Snapshot:
        try:
            system = record(await self.read("/v1/system"))
            if not valid_system(system):
                raise ValueError("Unexpected backend")
            self.backend_version = text(system.get("version"))
            if self.active and self.version_repairs is not None:
                try:
                    version = ReleaseVersion.parse(self.backend_version)
                except ValueError:
                    # A development build cannot establish released version parity.
                    pass
                else:
                    self.version_repairs.async_report(version)
            summary = Summary.parse(await self.read("/v1/summary"))
            if summary.collection_sync is CollectionSync.NOT_CONFIGURED:
                collections, collection_coverage = (), CollectionCoverage.UNSUPPORTED
            else:
                today = dt_util.now().date()
                collections, collection_coverage = await self.collections(
                    today.isoformat(), (today + timedelta(days=31)).isoformat()
                )
        except (ClientError, TimeoutError, ResponseTooLarge, ValueError) as err:
            raise UpdateFailed("Cannot read Utilities") from err
        energy_incomplete = False
        if self.active and self.entry.state is ConfigEntryState.LOADED:
            self._async_schedule_water_alert(summary)
            try:
                energy_incomplete = await async_update_energy(
                    self.hass,
                    self.entry.entry_id,
                    summary,
                    self.read,
                    lambda: self.active and self.entry.state is ConfigEntryState.LOADED,
                )
            except ClientError, TimeoutError, ValueError, UpdateFailed:
                energy_incomplete = True
        if self.active and self.entry.state not in {
            ConfigEntryState.UNLOAD_IN_PROGRESS,
            ConfigEntryState.NOT_LOADED,
        }:
            states = {row.state for row in summary.coverage}
            issues = {
                "provider_credentials": "not_configured" in states,
                "provider_auth": any(
                    row.reason in AUTH_REASONS
                    and row.account_id not in self._repairable_auth_accounts
                    for row in summary.coverage
                ),
                # Imported records are partial by design. When sign-in blocks
                # a read, its own Repair already explains the missing data.
                "coverage_incomplete": not summary.coverage
                or any(
                    (row.state == "partial" and row.reason != "document_import")
                    or (row.state == "unavailable" and row.reason not in AUTH_REASONS)
                    for row in summary.coverage
                ),
                "stale_data": summary.manual_accounts_stale,
                "energy_statistics": energy_incomplete,
            }
            for issue, present in issues.items():
                issue_id = f"{self.entry.entry_id}_{issue}"
                if present:
                    ir.async_create_issue(
                        self.hass,
                        DOMAIN,
                        issue_id,
                        is_fixable=False,
                        severity=ir.IssueSeverity.WARNING,
                        translation_key=issue,
                    )
                else:
                    ir.async_delete_issue(self.hass, DOMAIN, issue_id)
            self._async_schedule_automatic_repairs(summary.stale_automatic_accounts)
            self._async_schedule_auth_repairs(summary.coverage)
        return Snapshot(summary, collections, collection_coverage)
