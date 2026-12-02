"""Exercise the Utilities panel's Mail document revision boundary."""

from aiohttp import web
from playwright.async_api import Page, expect
from pytest_aiohttp.plugin import AiohttpServer

from tests_web.conftest import ROOT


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
