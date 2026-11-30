"""Native Repairs for app versions and an existing provider's hosted sign-in."""

import asyncio
import json
from typing import TYPE_CHECKING
from urllib.parse import urlsplit
from uuid import UUID

from aiohttp import ClientError
from homeassistant.components.repairs import (
    RepairsFlow,
    RepairsFlowResult,
    repairs_flow_manager,
)
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import UnknownFlow
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from ._app_kit.repairs import VersionRepairSpec, create_version_fix_flow
from ._app_kit.version import LOADED_VERSION
from ._app_kit.versions import ReleaseVersion
from .client import ResponseTooLarge, UtilitiesClient
from .const import CONF_ADDON_SLUG, CONF_BACKEND_URL, CONF_TOKEN, DOMAIN
from .models import AccountIdentity, ProviderId, record, text, valid_system

if TYPE_CHECKING:
    from .coordinator import UtilitiesCoordinator

AUTH_REASONS = {
    "authentication",
    "authentication_required",
    "provider_reauthentication_required",
    "access_denied",
}
AUTH_RECOVERY_TIMEOUT = 660
AUTH_RECOVERY_RETRY = 30


async def _async_probe(hass: HomeAssistant, entry: ConfigEntry) -> ReleaseVersion:
    client = UtilitiesClient(
        async_get_clientsession(hass),
        entry.data[CONF_BACKEND_URL],
        entry.data[CONF_TOKEN],
    )
    response = await client.request("GET", "/v1/system")
    if response.status != 200:
        raise HomeAssistantError("Utilities version is unavailable")
    system = record(response.json())
    if not valid_system(system):
        raise HomeAssistantError("Utilities version is unavailable")
    return ReleaseVersion.parse(system.get("version"))


def _app_slug(entry: ConfigEntry) -> str | None:
    slug = entry.data.get(CONF_ADDON_SLUG)
    if slug is not None and not isinstance(slug, str):
        raise HomeAssistantError("Utilities app identity is invalid")
    return slug


VERSION_REPAIR = VersionRepairSpec(
    domain=DOMAIN,
    name="Utilities",
    repository_id="1452510907",
    loaded_version=ReleaseVersion.parse(LOADED_VERSION),
    probe=_async_probe,
    app_slug=_app_slug,
)


async def async_create_fix_flow(
    hass: HomeAssistant, issue_id: str, _data: dict[str, object] | None
) -> RepairsFlow:
    """Resolve ownership from the current issue, never from caller-supplied data."""
    issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
    if issue is not None and issue.translation_key == "provider_reauthentication":
        entry = hass.config_entries.async_get_entry(issue.config_entry_id or "")
        connection = (issue.data or {}).get("connection_id")
        if entry is not None and entry.domain == DOMAIN and isinstance(connection, str):
            try:
                connection = str(UUID(connection))
            except ValueError:
                pass
            else:
                return ProviderAuthenticationRepair(entry, connection)
    return create_version_fix_flow(hass, issue_id, VERSION_REPAIR)


class ProviderAuthenticationRepair(RepairsFlow):
    """Keep the private hosted link in the open flow, never the issue registry."""

    def __init__(
        self, entry: ConfigEntry[UtilitiesCoordinator], connection_id: str
    ) -> None:
        self.entry = entry
        self.coordinator = entry.runtime_data
        self.connection_id = connection_id
        self._accounts: tuple[str, ...] = ()
        self._url: str | None = None
        self._watcher: asyncio.Task[None] | None = None
        self._sync: asyncio.Task[bool] | None = None
        self._error: str | None = None

    def _assert_owner(self) -> None:
        if (
            self.hass.config_entries.async_get_entry(self.entry.entry_id)
            is not self.entry
            or self.entry.state is not ConfigEntryState.LOADED
            or self.entry.runtime_data is not self.coordinator
            or not self.coordinator.active
        ):
            raise ValueError("Utilities entry changed")

    async def _request(
        self, method: str, path: str, payload: dict[str, str] | None = None
    ) -> dict[str, object]:
        self._assert_owner()
        response = await self.coordinator.client.request(
            method, path, body=None if payload is None else json.dumps(payload).encode()
        )
        self._assert_owner()
        if response.status not in {200, 202}:
            raise ValueError("Provider repair request failed")
        return record(response.json())

    async def _refresh(self) -> bool:
        connection = await self._request(
            "POST", f"/v1/connections/{self.connection_id}/refresh", {}
        )
        if (
            connection.get("id") != self.connection_id
            or connection.get("provider") != "bayou"
        ):
            raise ValueError("Provider connection changed")
        linked = connection.get("linked_account_ids")
        if not isinstance(linked, list) or not 1 <= len(linked) <= 100:
            raise ValueError("Missing bound accounts")
        accounts = tuple(sorted(text(value) for value in linked))
        owned = {
            account.id
            for value in await self.coordinator.identity_rows("/v1/accounts")
            if (account := AccountIdentity.parse(value)).connection_id
            == self.connection_id
            and account.provider is ProviderId.BAYOU
        }
        self._assert_owner()
        if len(set(accounts)) != len(accounts) or set(accounts) != owned:
            raise ValueError("Provider account ownership changed")
        if self._accounts and self._accounts != accounts:
            raise ValueError("Bound accounts changed during repair")
        self._accounts = accounts
        return (
            connection.get("state") == "connected"
            and connection.get("auth_status") == "authenticated"
        )

    @callback
    def async_remove(self) -> None:
        # The backend owns accepted sync jobs. Closing a dialog only cancels
        # this flow's status readers, never the durable provider work.
        for task in (self._watcher, self._sync):
            if task is not None and task is not asyncio.current_task():
                task.cancel()

    async def async_step_init(
        self, user_input: dict[str, object] | None = None
    ) -> RepairsFlowResult:
        try:
            if await self._refresh():
                return await self.async_step_backfill()
            authorization = await self._request(
                "GET", f"/v1/connections/{self.connection_id}/authorization"
            )
            url = text(authorization.get("url"), max_length=8192)
            origin = urlsplit(url)
            if (
                origin.scheme != "https"
                or origin.hostname != "bayou.energy"
                or origin.username is not None
                or origin.password is not None
                or origin.port not in {None, 443}
                or origin.fragment
                or not origin.path.startswith("/companies/")
            ):
                raise ValueError("Invalid hosted sign-in origin")
            self._url = url
        except (
            ClientError,
            TimeoutError,
            ResponseTooLarge,
            ValueError,
            HomeAssistantError,
        ):
            return self.async_abort(reason="provider_unavailable")
        self._watcher = self.hass.async_create_background_task(
            self._watch_authorization(), "Wait for utility sign-in"
        )
        return self.async_external_step(step_id="authenticate", url=url)

    async def _watch_authorization(self) -> None:
        manager = repairs_flow_manager(self.hass)
        if manager is None:
            return
        try:
            async with asyncio.timeout(600):
                while True:
                    await asyncio.sleep(5)
                    result = await manager.async_configure(self.flow_id)
                    if result["type"] != "external":
                        return
        except TimeoutError:
            self._error = "authentication_timeout"
            try:
                await manager.async_configure(self.flow_id)
            except UnknownFlow:
                pass
        except UnknownFlow:
            return

    async def async_step_authenticate(
        self, user_input: dict[str, object] | None = None
    ) -> RepairsFlowResult:
        if self._error is None:
            try:
                if await self._refresh():
                    if (
                        self._watcher is not None
                        and self._watcher is not asyncio.current_task()
                    ):
                        self._watcher.cancel()
                    return self.async_external_step_done(next_step_id="backfill")
            except (
                ClientError,
                TimeoutError,
                ResponseTooLarge,
                ValueError,
                HomeAssistantError,
            ):
                self._error = "provider_unavailable"
        if self._error is not None:
            return self.async_external_step_done(next_step_id="finish")
        if self._url is None:
            raise ValueError("Missing hosted sign-in")
        return self.async_external_step(step_id="authenticate", url=self._url)

    async def _backfill(self) -> bool:
        preparing = False
        try:
            async with asyncio.timeout(AUTH_RECOVERY_TIMEOUT):
                while True:
                    for account in self._accounts:
                        job = await self._request(
                            "POST", "/v1/sync", {"account": account, "range": "all"}
                        )
                        identity = str(UUID(text(job.get("id"))))
                        if job.get("account_id") != account:
                            raise ValueError("Sync account changed")
                        while job.get("state") == "running":
                            await asyncio.sleep(2)
                            job = await self._request("GET", f"/v1/sync/{identity}")
                            if (
                                job.get("id") != identity
                                or job.get("account_id") != account
                            ):
                                raise ValueError("Sync ownership changed")
                        if job.get("state") not in {"complete", "partial"}:
                            raise ValueError("Backfill failed")
                    if not await self._refresh():
                        raise ValueError("Provider sign-in expired")
                    await self.coordinator.async_request_refresh()
                    self._assert_owner()
                    if any(
                        row.account_id in self._accounts and row.reason in AUTH_REASONS
                        for row in self.coordinator.data.summary.coverage
                    ):
                        raise ValueError("Provider authentication is still incomplete")
                    recovered = await self.coordinator.async_auth_recovery_complete(
                        set(self._accounts), self.coordinator.data.summary.coverage
                    )
                    self._assert_owner()
                    if recovered:
                        return True
                    preparing = True
                    await asyncio.sleep(AUTH_RECOVERY_RETRY)
        except TimeoutError:
            self._error = "provider_preparing" if preparing else "sync_failed"
            return False
        except (
            ClientError,
            ResponseTooLarge,
            ValueError,
            HomeAssistantError,
        ):
            self._error = "sync_failed"
            return False

    async def async_step_backfill(
        self, user_input: dict[str, object] | None = None
    ) -> RepairsFlowResult:
        if self._sync is None:
            self._sync = self.hass.async_create_background_task(
                self._backfill(), "Backfill utility history after sign-in"
            )
        if not self._sync.done():
            return self.async_show_progress(
                step_id="backfill", progress_action="syncing", progress_task=self._sync
            )
        return self.async_show_progress_done(next_step_id="finish")

    async def async_step_finish(
        self, user_input: dict[str, object] | None = None
    ) -> RepairsFlowResult:
        if self._error is not None:
            return self.async_abort(reason=self._error)
        if self._sync is None or not self._sync.done() or not self._sync.result():
            return self.async_abort(reason="sync_failed")
        return self.async_create_entry(data={})
