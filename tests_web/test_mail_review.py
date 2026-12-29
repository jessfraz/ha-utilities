"""Exercise the Utilities panel's Mail document revision boundary."""

from aiohttp import ClientSession, web
from playwright.async_api import Page, Route, expect
from pytest_aiohttp.plugin import AiohttpServer

from tests_web.conftest import ROOT, WebBackend


async def test_replaced_scan_cannot_show_a_different_pdf(
    utility_page: Page, aiohttp_server: AiohttpServer, web_backend: WebBackend
) -> None:
    source = "12345678-1111-4444-9999-123456789abc"
    item = "fictional-paper-bill"
    mail = f"/api/ha_mail/v1/instances/{source}/items/{item}"
    panel = f"/utilities-mail-review/{source}/{item}"
    revision = 7
    unavailable = True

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
        nonlocal unavailable
        if unavailable:
            unavailable = False
            raise web.HTTPServiceUnavailable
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

    async def kit(_request: web.Request) -> web.Response:
        async with ClientSession() as client:
            async with client.get(
                web_backend.ingress_origin + "/assets/shell.js",
                headers={
                    "X-Ingress-Path": "/api/hassio_ingress/fictional",
                    "X-Remote-User-Id": "test",
                },
            ) as response:
                response.raise_for_status()
                return web.Response(
                    body=await response.read(), content_type="text/javascript"
                )

    app = web.Application()
    app.router.add_get(panel, review_page)
    app.router.add_get("/assets/kit.js", kit)
    app.router.add_static("/assets", ROOT / "custom_components/utilities/frontend")
    app.router.add_get(mail, metadata)
    app.router.add_get(f"{mail}/pdf", pdf)
    app.router.add_get(f"{mail}/revisions/{{revision}}/pdf", pdf)
    server = await aiohttp_server(app)

    page = utility_page
    await page.goto(str(server.make_url(panel)))
    await page.get_by_role("button", name="Retry", exact=True).click()
    await expect(page.get_by_role("heading", name="Fictional Utility")).to_be_visible()

    revision = 8
    await page.get_by_role("button", name="View original PDF").click()
    await expect(page.get_by_role("status")).to_contain_text(
        "The source or saved account changed."
    )
    await expect(page.get_by_title("Original paper bill")).to_have_count(0)


async def test_standalone_intake_bookmarks_the_saved_review(
    utility_page: Page, aiohttp_server: AiohttpServer
) -> None:
    instance = "12345678-1111-4444-9999-123456789abc"
    item = "fictional-paper-bill"
    key = "a" * 64
    prefix = "/utilities-mail-review"
    scan = f"{prefix}/{instance}/{item}"
    saved = f"{prefix}/review/{key}"

    async def host(_request: web.Request) -> web.Response:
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

    async def mail(_request: web.Request) -> web.Response:
        return web.json_response(
            {
                "id": item,
                "sender": "Fictional Utility",
                "revision": 7,
                "has_pdf": True,
                "scan_status": "completed",
            }
        )

    async def intake(_request: web.Request) -> web.Response:
        return web.json_response({"review_id": key})

    async def review(_request: web.Request) -> web.Response:
        return web.json_response(
            {"id": key, "status": "archived", "draft": {"issuer": "spectrum"}}
        )

    app = web.Application()
    app.router.add_get(prefix + "/{tail:.*}", host)
    app.router.add_static("/assets", ROOT / "custom_components/utilities/frontend")
    app.router.add_get(f"/api/ha_mail/v1/instances/{instance}/items/{item}", mail)
    app.router.add_post("/api/utilities/v1/mail-bills/scan", intake)
    app.router.add_get("/api/utilities/v1/mail-bills/reviews/" + key, review)
    server = await aiohttp_server(app)
    page = utility_page
    await page.goto(str(server.make_url(scan)))
    await page.get_by_role("button", name="Add to review queue").click()
    await expect(page).to_have_url(str(server.make_url(saved)))
    await page.reload()
    await expect(page.get_by_role("heading", name="Spectrum")).to_be_visible()
    await expect(page.get_by_role("main")).to_have_count(1)


async def test_paper_bills_stays_in_utilities_on_click_back_and_refresh(
    utility_page: Page, web_backend: WebBackend, aiohttp_server: AiohttpServer
) -> None:
    prefix = "/api/hassio_ingress/fictional/"
    sidebar = "/abcd0123_utilities"
    key = "a" * 64
    second_key = "b" * 64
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

        async def host(request: web.Request) -> web.Response:
            # A restored panel can load the iframe with its own route fragment.
            route = "#paper-bills" if request.path.endswith("/paper-bills") else ""
            return web.Response(
                content_type="text/html",
                text=f"""
                <home-assistant></home-assistant>
                <label>Shell note<input></label>
                <iframe src="{prefix}{route}" width="320" height="540"></iframe>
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
        rows = {
            key: {
                "id": key,
                "status": "pending",
                "draft": {"issuer": "spectrum", "amount_due_minor": 12345},
            },
            second_key: {
                "id": second_key,
                "status": "archived",
                "draft": {"issuer": "starlink"},
            },
        }

        async def queue(request: web.Request) -> web.Response:
            if request.query.get("page") == "next":
                return web.json_response({"items": [rows[second_key]]})
            return web.json_response({"items": [rows[key]], "next_page": "next"})

        async def detail(request: web.Request) -> web.Response:
            return web.json_response(rows[request.match_info["key"]])

        async def origins(_request: web.Request) -> web.Response:
            return web.json_response(
                [
                    {
                        "id": "fictional-origin",
                        "account_id": "fictional-account",
                        "provider": "spectrum",
                    }
                ]
            )

        app.router.add_get("/api/utilities/v1/mail-bills", queue)
        app.router.add_get("/api/utilities/v1/mail-bills/origins", origins)
        app.router.add_get("/api/utilities/v1/mail-bills/reviews/{key}", detail)
        server = await aiohttp_server(app)
        page = utility_page
        await page.goto(str(server.make_url(sidebar)))
        frame = page.frame_locator("iframe")
        await expect(frame.get_by_role("heading", name="Overview")).to_be_visible()
        await page.get_by_role("textbox").fill("keep this shell")
        nav = frame.get_by_role("navigation")
        more_views = nav.locator('summary[aria-label^="More views"]')
        await more_views.click()
        await nav.get_by_role("link", name="Paper bills").click()
        await expect(more_views).to_have_accessible_name("More views, Paper bills")
        await expect(frame.get_by_role("link", name="Spectrum")).to_be_visible()
        await expect(frame.get_by_role("main")).to_have_count(1)
        more = frame.get_by_role("button", name="Load more")
        await more.focus()
        await more.press("Enter")
        second = frame.get_by_role("link", name="Starlink")
        await expect(second).to_be_focused()
        await expect(
            frame.locator("utilities-mail-review").get_by_role("status")
        ).to_contain_text("1 more paper bill")
        await second.press("Enter")
        await expect(frame.get_by_role("heading", name="Starlink")).to_be_focused()
        await page.go_back()
        await expect(second).to_be_focused()
        await expect(page.get_by_role("textbox")).to_have_value("keep this shell")
        await frame.get_by_role("link", name="Spectrum").click()
        await expect(frame.get_by_role("heading", name="Spectrum")).to_be_visible()
        review = frame.locator("utilities-mail-review")
        await expect(review.get_by_label("Issued on")).to_be_visible()
        for width in (320, 680):
            await page.locator("iframe").evaluate(
                "(el, width) => el.style.width = width + 'px'", width
            )
            assert await review.locator("input[type=date], select").evaluate_all(
                """fields => fields.length > 0 && fields.every(field => {
                  const box = field.getBoundingClientRect();
                  const owner = field.closest('label').getBoundingClientRect();
                  return box.height >= 44 && box.right <= owner.right + 1;
                })"""
            )
        assert page.url == str(server.make_url(f"{sidebar}/paper-bills/review/{key}"))
        provider_requests = 0

        async def unavailable_providers(route: Route) -> None:
            nonlocal provider_requests
            provider_requests += 1
            await route.fulfill(status=503)

        await page.route("**/v1/providers?*", unavailable_providers)
        await page.reload()
        await expect(frame.get_by_role("heading", name="Spectrum")).to_be_visible()
        assert provider_requests == 0
        await page.unroute("**/v1/providers?*", unavailable_providers)
        await page.go_back()
        await expect(frame.get_by_role("link", name="Spectrum")).to_be_visible()
        failed = False

        async def fail_first(route: Route) -> None:
            nonlocal failed
            if not failed:
                failed = True
                await route.fulfill(status=503)
            else:
                await route.continue_()

        await page.route("**/api/utilities/v1/mail-bills/reviews/" + key, fail_first)
        await frame.get_by_role("link", name="Spectrum").click()
        await expect(
            frame.get_by_text("could not confirm this request", exact=False)
        ).to_be_visible()
        await expect(
            frame.get_by_role("button", name="Retry", exact=True)
        ).to_be_visible()
        await more_views.click()
        await frame.get_by_role("button", name="Refresh local utility data").click()
        await expect(frame.get_by_role("heading", name="Spectrum")).to_be_visible()
        reference = frame.get_by_label("Invoice or statement number")
        await reference.fill("draft-fixture-reference")
        await more_views.click()
        await frame.get_by_role("button", name="Refresh local utility data").click()
        await more_views.click()
        await expect(
            frame.get_by_role("button", name="Refresh local utility data")
        ).to_be_enabled()
        await expect(reference).to_have_value("draft-fixture-reference")
        await nav.get_by_role("link", name="Settings").click()
        await expect(
            frame.get_by_role("heading", name="Settings", exact=True)
        ).to_be_visible()

        await page.goto(str(server.make_url(f"{sidebar}/paper-bills")))
        await expect(frame.get_by_role("link", name="Spectrum")).to_be_visible()
        await expect(more_views).to_have_accessible_name("More views, Paper bills")
        await expect(nav.get_by_role("link", name="Paper bills")).to_be_hidden()
        picker = frame.get_by_role("combobox", name="Paper bill status")
        await expect(picker).to_be_visible()
        assert await picker.evaluate("el => el.getBoundingClientRect().height >= 44")
