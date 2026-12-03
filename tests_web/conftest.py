"""Own the real server and fictional seed for each browser test."""

import asyncio
import json
import os
import shutil
import signal
import socket
import sqlite3
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from aiohttp import ClientError, ClientSession
from playwright.async_api import (
    Browser,
    BrowserContext,
    Page,
    Response,
    async_playwright,
)

ROOT = Path(__file__).resolve().parents[1]
TOKEN = "fictional-utilities-browser-token-not-a-real-credential"


@dataclass(frozen=True)
class WebBackend:
    """A live native service with temporary, fictional observations."""

    origin: str
    database: Path
    config: Path
    ingress_origin: str
    token: str = TOKEN


@pytest.fixture
async def web_backend(
    tmp_path: Path, socket_enabled: None, request: pytest.FixtureRequest
) -> AsyncIterator[WebBackend]:
    """Build first with cargo build --bins --examples, then run the real producer."""
    binary = Path(
        os.environ.get("UTILITIES_TEST_BINARY", ROOT / "target/debug/utilities")
    )
    seed = Path(
        os.environ.get("UTILITIES_TEST_SEED", ROOT / "target/debug/examples/seed")
    )
    assert await asyncio.to_thread(binary.is_file), (
        "Build the Utilities server before browser tests"
    )
    assert await asyncio.to_thread(seed.is_file), (
        "Build the fictional seed example before browser tests"
    )
    database = tmp_path / "utilities.sqlite3"
    config = tmp_path / "utilities.toml"
    await asyncio.to_thread(shutil.copyfile, ROOT / "config/example.toml", config)
    if getattr(request, "param", None) == "bayou_only":
        await asyncio.to_thread(
            config.write_text,
            """deployment = "demo"
[[accounts]]
id = "demo-energy"
deployment = "demo"
provider = "bayou"
customer_id = "900000002"
provider_account = "DEMO-ACCOUNT"
currency = "USD"
[[accounts.services]]
id = "demo-electric"
provider_service = "DEMO-METER"
kind = "electricity"
""",
        )
    if getattr(request, "param", None) == "vendor_prefix":
        original = await asyncio.to_thread(config.read_text)
        await asyncio.to_thread(
            config.write_text,
            original.replace('id = "demo-energy"', 'id = "import_provider:spectrum"'),
        )
    seed_process = await asyncio.create_subprocess_exec(
        str(seed),
        str(database),
        str(config),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    seed_out, seed_error = await seed_process.communicate()
    assert seed_process.returncode == 0, (seed_out + seed_error).decode()[:2000]
    assert await asyncio.to_thread(config.is_file), (
        "The seed requires explicit fictional account bindings"
    )
    if getattr(request, "param", None) == "account_cards":

        def attach_company() -> None:
            connection_id = "019f442a-1100-7000-8000-000000000001"
            progress = {
                "state": "connected",
                "customer_id": "fictional-customer",
                "auth_status": "authenticated",
                "has_filled_credentials": True,
                "bills_ready": True,
                "intervals_ready": True,
                "accounts": [],
                "linked_account_ids": ["demo-energy"],
                "issue": None,
            }
            with sqlite3.connect(database) as connection:
                connection.execute(
                    "INSERT INTO utility_connections(id,deployment,request_id,"
                    "external_id,utility_id,utility_name,currency,progress) "
                    "VALUES(?,?,?,?,?,?,?,?)",
                    (
                        connection_id,
                        "demo",
                        "fixture-request",
                        "fixture-external",
                        "speculoos_power",
                        "Speculoos Power",
                        "USD",
                        json.dumps(progress),
                    ),
                )
                connection.execute(
                    "UPDATE accounts SET connection_id=? WHERE id=?",
                    (connection_id, "demo-energy"),
                )

        await asyncio.to_thread(attach_company)
    token_file = tmp_path / "token"
    await asyncio.to_thread(token_file.write_text, TOKEN)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        ingress_port = listener.getsockname()[1]
    origin = f"http://127.0.0.1:{port}"
    with (tmp_path / "service.log").open("wb") as log:
        process = await asyncio.create_subprocess_exec(
            str(binary),
            "--config",
            str(config),
            "--database",
            str(database),
            "--token-file",
            str(token_file),
            "--bind",
            f"127.0.0.1:{port}",
            "--ingress-bind",
            f"127.0.0.1:{ingress_port}",
            "--ingress-peer",
            "127.0.0.1",
            stdout=log,
            stderr=asyncio.subprocess.STDOUT,
        )
        try:
            async with ClientSession() as client:
                for _ in range(100):
                    if process.returncode is not None:
                        raise AssertionError(
                            (tmp_path / "service.log").read_text()[:2000]
                        )
                    try:
                        async with client.get(
                            f"{origin}/v1/system",
                            headers={"Authorization": f"Bearer {TOKEN}"},
                        ) as response:
                            if response.status == 200:
                                break
                    except ClientError:
                        pass
                    await asyncio.sleep(0.05)
                else:
                    raise AssertionError("Utilities did not become ready")
            yield WebBackend(
                origin, database, config, f"http://127.0.0.1:{ingress_port}"
            )
        finally:
            if process.returncode is None:
                process.send_signal(signal.SIGTERM)
                try:
                    await asyncio.wait_for(process.wait(), timeout=10)
                except TimeoutError:
                    process.kill()
                    await process.wait()


@pytest.fixture
async def utility_page(
    web_backend: WebBackend, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Page]:
    """Use a task-owned background Chrome target for configured local checks."""
    endpoint = os.environ.get("UTILITIES_TEST_CHROME_CDP")
    if endpoint:
        monkeypatch.setenv("PW_CHROMIUM_ATTACH_TO_OTHER", "1")
    async with async_playwright() as playwright:
        browser = await (
            playwright.chromium.connect_over_cdp(endpoint, no_defaults=True)
            if endpoint
            else playwright.chromium.launch()
        )
        try:
            if endpoint:
                async with hidden_chrome_page(browser) as page:
                    await authenticate(page.context, web_backend)
                    yield page
            else:
                context = await browser.new_context()
                await authenticate(context, web_backend)
                yield await context.new_page()
        finally:
            await browser.close()


@asynccontextmanager
async def hidden_chrome_page(browser: Browser) -> AsyncGenerator[Page]:
    control = await browser.new_browser_cdp_session()
    target_id = None
    try:
        for _ in range(3):
            previous = set(
                (await control.send("Target.getBrowserContexts"))["browserContextIds"]
            )
            context = await browser.new_context()
            try:
                current = set(
                    (await control.send("Target.getBrowserContexts"))[
                        "browserContextIds"
                    ]
                )
                created = current - previous
                if len(created) == 1:
                    async with context.expect_page(timeout=10000) as opened:
                        result = await control.send(
                            "Target.createTarget",
                            {
                                "url": "about:blank",
                                "browserContextId": created.pop(),
                                "hidden": True,
                                "background": True,
                            },
                        )
                        target_id = result["targetId"]
                    yield await opened.value
                    return
            finally:
                await context.close()
            await asyncio.sleep(0.1)
        pytest.fail("A task-owned Chrome browser context could not be identified.")
    finally:
        try:
            if target_id:
                for attempt in range(50):
                    targets = (await control.send("Target.getTargets"))["targetInfos"]
                    if not any(target["targetId"] == target_id for target in targets):
                        break
                    if attempt == 10:
                        await control.send(
                            "Target.closeTarget", {"targetId": target_id}
                        )
                    await asyncio.sleep(0.1)
                else:
                    pytest.fail("A task-owned Chrome target remained open.")
        finally:
            await control.detach()


async def authenticate(context: BrowserContext, web_backend: WebBackend) -> None:
    await context.add_cookies(
        [
            {
                "name": "utilities_session",
                "value": web_backend.token,
                "url": web_backend.origin,
                "httpOnly": True,
                "sameSite": "Strict",
            }
        ]
    )


@asynccontextmanager
async def capture_asset_hashes(page: Page, file: Path) -> AsyncGenerator[None]:
    """Record the fingerprinted app and Kit assets used by the screenshot."""
    kit = {"shell.js", "shell.css"}
    names = {"app.js", "app.css", "connections.js"} | kit
    assets: dict[str, Response] = {}

    def collect(response: Response) -> None:
        directory, _, name = urlsplit(response.url).path.rpartition("/")
        if directory.endswith("/assets") and name in names:
            assets[name] = response

    page.on("response", collect)
    try:
        yield
    finally:
        page.remove_listener("response", collect)

    assert assets.keys() == names
    for group in (kit, names - kit):
        versions = {urlsplit(assets[name].url).query for name in group}
        assert len(versions) == 1 and next(iter(versions)).startswith("v=")
    hashes = {}
    for name, response in assets.items():
        assert response.ok, response.url
        assert (
            response.headers.get("cache-control")
            == "private, max-age=31536000, immutable"
        ), response.url
        hashes[name] = sha256(await response.body()).hexdigest()
    await asyncio.to_thread(
        file.write_text, json.dumps(hashes, indent=2, sort_keys=True) + "\n"
    )
