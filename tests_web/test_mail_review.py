"""Exercise the Utilities panel's Mail document revision boundary."""

from aiohttp import ClientSession, web
from playwright.async_api import Page, expect
from pytest_aiohttp.plugin import AiohttpServer

from tests_web.conftest import ROOT, WebBackend


async def test_replaced_scan_cannot_show_a_different_pdf(
    utility_page: Page, aiohttp_server: AiohttpServer
) -> None:
    source = "12345678-1111-4444-9999-123456789abc"
    item = "fictional-paper-bill"
    mail = f"/api/ha_mail/v1/instances/{source}/items/{item}"
    panel = f"/utilities-mail-review/{source}/{item}"
    revision = 7

    async def review_page(_request: web.Request) -> web.Response:
        return web.Response(
            content_type="text/html",
            text="""
                <utilities-mail-review></utilities-mail-review>
                <script type="module">
                  import '/assets/mail-review.js';
                  const panel = document.querySelector('utilities-mail-review');
                  panel.hass = { fetchWithAuth: (url, init) => fetch(url, init) };
                  panel.route = {
                    path: location.pathname.slice('/utilities-mail-review'.length)
                  };
                </script>
            """,
        )

    async def metadata(_request: web.Request) -> web.Response:
        return web.json_response(
            {
                "id": item,
                "sender": "Fictional Utility",
                "revision": revision,
                "has_pdf": True,
                "scan_status": "completed",
            }
        )

    async def pdf(request: web.Request) -> web.Response:
        requested = int(request.match_info.get("revision", revision))
        if requested != revision:
            raise web.HTTPConflict
        return web.Response(
            content_type="application/pdf",
            body=b"%PDF-1.4 fictional scan bytes",
        )

    app = web.Application()
    app.router.add_get(panel, review_page)
    app.router.add_static("/assets", ROOT / "custom_components/utilities/frontend")
    app.router.add_get(mail, metadata)
    app.router.add_get(f"{mail}/pdf", pdf)
    app.router.add_get(f"{mail}/revisions/{{revision}}/pdf", pdf)
    server = await aiohttp_server(app)

    page = utility_page
    await page.goto(str(server.make_url(panel)))
    await expect(page.get_by_role("heading", name="Fictional Utility")).to_be_visible()

    revision = 8
    await page.get_by_role("button", name="View original PDF").click()
    await expect(page.get_by_role("status")).to_contain_text(
        "The source or saved account changed."
    )
    await expect(page.get_by_title("Original paper bill")).to_have_count(0)


async def test_paper_bills_stays_in_utilities_on_click_back_and_refresh(
    utility_page: Page, web_backend: WebBackend, aiohttp_server: AiohttpServer
) -> None:
    prefix = "/api/hassio_ingress/fictional/"
    sidebar = "/abcd0123_utilities"
    key = "a" * 64
    async with ClientSession() as client:

        async def ingress(request: web.Request) -> web.Response:
            async with client.get(
                web_backend.ingress_origin + "/" + request.match_info["path"],
                params=request.query,
                headers={
                    "X-Ingress-Path": prefix.rstrip("/"),
                    "X-Remote-User-Id": "test",
                },
            ) as result:
                return web.Response(
                    body=await result.read(),
                    status=result.status,
                    content_type=result.content_type,
                )

        async def host(_request: web.Request) -> web.Response:
            return web.Response(
                content_type="text/html",
                text=f"""
                <home-assistant></home-assistant>
                <label>Shell note<input></label><iframe src="{prefix}"></iframe>
                <script>
                document.querySelector('home-assistant').hass = {{
                  panels: {{}}, fetchWithAuth: (path, init) => fetch(path, init)
                }};
                addEventListener('message', (e) => {{
                  if (e.source === document.querySelector('iframe').contentWindow &&
                      e.data?.type === 'home-assistant/navigate') {{
                    const {{replace}} = e.data.options;
                    const method = replace ? 'replaceState' : 'pushState';
                    history[method](e.data.options.data, '', e.data.path);
                  }}
                }});
                </script>""",
            )

        app = web.Application()
        app.router.add_get(sidebar + "{tail:.*}", host)
        app.router.add_get(prefix + "{path:.*}", ingress)
        app.router.add_static(
            "/utilities-review-assets", ROOT / "custom_components/utilities/frontend"
        )
        row = {"id": key, "status": "archived", "draft": {"issuer": "spectrum"}}

        async def queue(_request: web.Request) -> web.Response:
            return web.json_response({"items": [row]})

        async def detail(_request: web.Request) -> web.Response:
            return web.json_response(row)

        app.router.add_get("/api/utilities/v1/mail-bills", queue)
        app.router.add_get("/api/utilities/v1/mail-bills/reviews/" + key, detail)
        server = await aiohttp_server(app)
        page = utility_page
        await page.goto(str(server.make_url(sidebar)))
        frame = page.frame_locator("iframe")
        await expect(frame.get_by_role("heading", name="Overview")).to_be_visible()
        await page.get_by_role("textbox").fill("keep this shell")
        nav = frame.get_by_role("navigation")
        await nav.get_by_role("link", name="Paper bills").click()
        await expect(frame.get_by_role("link", name="Spectrum")).to_be_visible()
        await expect(page.get_by_role("textbox")).to_have_value("keep this shell")
        await frame.get_by_role("link", name="Spectrum").click()
        await expect(frame.get_by_role("heading", name="Spectrum")).to_be_visible()
        assert page.url == str(server.make_url(f"{sidebar}/paper-bills/review/{key}"))
        await page.reload()
        await expect(frame.get_by_role("heading", name="Spectrum")).to_be_visible()
        await page.go_back()
        await expect(frame.get_by_role("link", name="Spectrum")).to_be_visible()
        await nav.get_by_role("link", name="Settings").click()
        await expect(
            frame.get_by_role("heading", name="Settings", exact=True)
        ).to_be_visible()
