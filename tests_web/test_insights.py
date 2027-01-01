"""Read-only billing review with fictional bills and meter intervals."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.async_api import Page, Route, expect

from tests_web.conftest import WebBackend


async def test_no_billing_facts_does_not_imply_zero_usage(
    utility_page: Page, web_backend: WebBackend
) -> None:
    await utility_page.goto(web_backend.origin + "/#insights")
    await expect(utility_page.get_by_role("heading", name="Insights")).to_be_visible()
    await expect(utility_page.get_by_text("No comparable bills yet")).to_be_visible()
    await expect(utility_page.get_by_text("Within 1 kWh")).to_have_count(0)


def sample_data() -> tuple[list[dict[str, object]], list[dict[str, int]]]:
    """Two ordinary billing months and seven days of a new one, Pacific time."""
    start = datetime(2026, 1, 1, 8, tzinfo=UTC)
    bills: list[dict[str, object]] = []
    for month, count in [(2, 28), (1, 31)]:
        first = f"2026-0{month}-01"
        end = f"2026-0{month}-{count}"
        charges = {"currency": "USD", "minor_units": count * 900}
        bills.append(
            dict(
                id=f"sample-{month}",
                account_id="demo-energy",
                issued_on=end,
                period_from=first,
                period_to=end,
                total=charges,
                electricity={
                    "utility": "southern_california_edison",
                    "service_id": "demo-electric",
                    "tariff": "TOU-D-PRIME",
                    "consumption_wh": count * 24000,
                    "charges": charges,
                },
            )
        )
    for month in range(1, 5):
        bills.append(
            dict(
                id=f"water-{month}",
                account_id="demo-water",
                issued_on=f"2025-0{month}-28",
                period_from=f"2025-0{month}-01",
                period_to=f"2025-0{month}-28",
                total={"currency": "USD", "minor_units": 2500},
                reported_quantities=[
                    {
                        "kind": "billed_water",
                        "service_id": "water",
                        "quantity": {
                            "value": "56" if month == 4 else "28",
                            "unit": "us_gallon",
                        },
                    }
                ],
            )
        )
    intervals = []
    for i in range((31 + 28 + 7) * 24):
        t = int((start + timedelta(hours=i)).timestamp())
        intervals.append({"start": t, "end": t + 3600, "wh": 1000})
    return bills, intervals


async def display(
    page: Page, backend: WebBackend, *, gap: bool = False, evening_peak: bool = False
) -> None:
    bills, intervals = sample_data()
    if evening_peak:
        for reading in intervals[20::24]:
            reading["wh"] = 2000
    if gap:
        intervals.pop(31 * 24 + 8)

    async def list_bills(route: Route) -> None:
        await route.fulfill(json={"items": bills, "coverage": [], "next_page": None})

    async def intervals_for_account(route: Route) -> None:
        query = parse_qs(urlsplit(route.request.url).query)
        assert query["account"] == ["demo-energy"] and query["service"] == [
            "demo-electric"
        ]
        await route.fulfill(json=intervals)

    await page.clock.set_fixed_time(datetime(2026, 3, 8, 12, tzinfo=UTC))
    await page.route("**/v1/bills?*", list_bills)
    await page.route("**/v1/electricity?*", intervals_for_account)
    await page.goto(backend.origin + "/#insights")
    await expect(page.get_by_role("heading", name="Bill vs. meter")).to_be_visible()


async def test_bill_check_costs_rates_and_moving_peak_load(
    utility_page: Page, web_backend: WebBackend
) -> None:
    page = utility_page
    requests = []
    page.on("request", lambda request: requests.append(request.method))
    await display(page, web_backend)
    await expect(page.get_by_text("Within 1 kWh", exact=True)).to_have_count(3)
    await expect(page.get_by_text("672 kWh", exact=True).first).to_be_visible()
    await expect(page.get_by_text("7 of 28 days measured", exact=False)).to_be_visible()
    await expect(page.get_by_text("Up 25% or more")).to_be_visible()
    await expect(page.get_by_text("−$27.00").first).to_be_visible()
    await expect(page.get_by_text("$7.35", exact=True)).to_be_visible()
    await page.get_by_label("Move it to").select_option("0")
    await expect(page.get_by_text("$5.25", exact=True)).to_be_visible()
    await page.get_by_role("slider").press("End")
    await expect(page.get_by_text("$21.00", exact=True)).to_be_visible()
    await expect(page.get_by_text("Before baseline credit", exact=True)).to_have_count(
        2
    )
    await page.get_by_label("Baseline allowance").fill("250")
    await expect(page.get_by_text("Before baseline credit", exact=True)).to_have_count(
        0
    )
    await page.get_by_role("button", name="Monday, 12 am: 1 kWh").press("ArrowRight")
    await expect(page.get_by_role("button", name="Monday, 1 am: 1 kWh")).to_be_focused()
    await page.get_by_role("combobox", name="Billing period", exact=True).select_option(
        "1"
    )
    await expect(page.get_by_text("744 kWh", exact=True).first).to_be_visible()
    assert "POST" not in requests


async def test_hour_map_opens_on_the_reading_and_follows_rotation(
    utility_page: Page, web_backend: WebBackend
) -> None:
    page = utility_page
    await page.set_viewport_size({"width": 320, "height": 820})
    await display(page, web_backend, evening_peak=True)
    day = page.locator(".ins-map")
    peak = page.get_by_role("button", name="Monday, 8 pm: 2 kWh")
    await expect(peak).to_have_attribute("aria-pressed", "true")
    await day.scroll_into_view_if_needed()
    await expect(peak).to_be_in_viewport(ratio=0.99)

    await page.get_by_role("button", name="Earlier hours").click()
    await expect(peak).not_to_be_in_viewport()
    await page.get_by_role("button", name="Later hours").click()
    await expect(peak).to_be_in_viewport(ratio=0.99)

    await peak.press("ArrowUp")
    await expect(peak).to_be_focused()
    await peak.press("ArrowDown")
    tuesday = page.get_by_role("button", name="Tuesday, 8 pm: 2 kWh")
    await expect(tuesday).to_be_focused()
    await expect(page.locator(".ins-caption")).to_have_text("Tuesday, 8 pm: 2 kWh")
    for width in (950, 390, 320):
        await page.set_viewport_size({"width": width, "height": 820})
        await day.scroll_into_view_if_needed()
        await expect(tuesday).to_be_in_viewport(ratio=0.99)
        assert await day.get_by_role("button").evaluate_all(
            "cells => cells.length === 168 && cells.every(cell => "
            "cell.clientWidth >= 44 && cell.clientHeight >= 44)"
        )
    await tuesday.press("Home")
    midnight = page.get_by_role("button", name="Tuesday, 12 am: 1 kWh")
    await expect(midnight).to_be_focused()
    await expect(midnight).to_be_in_viewport(ratio=0.99)
    await midnight.press("End")
    late = page.get_by_role("button", name="Tuesday, 11 pm: 1 kWh")
    await expect(late).to_be_focused()
    await expect(late).to_be_in_viewport(ratio=0.99)


async def test_gaps_disable_estimates_only_for_the_affected_period(
    utility_page: Page, web_backend: WebBackend
) -> None:
    await display(utility_page, web_backend, gap=True)
    await expect(
        utility_page.get_by_text("1 h missing, starting", exact=False)
    ).to_be_visible()
    await expect(utility_page.get_by_role("slider")).to_have_count(0)
    await expect(utility_page.get_by_text("Compare plans")).to_have_count(0)
    await utility_page.get_by_role(
        "combobox", name="Billing period", exact=True
    ).select_option("1")
    await expect(utility_page.get_by_role("slider")).to_be_visible()


@pytest.mark.parametrize(
    ("width", "theme"), [(320, "light"), (390, "dark"), (1280, "light")]
)
async def test_insights_layout(
    utility_page: Page,
    web_backend: WebBackend,
    width: int,
    theme: Literal["light", "dark"],
    tmp_path: Path,
) -> None:
    await utility_page.set_viewport_size({"width": width, "height": 900})
    await utility_page.emulate_media(color_scheme=theme)
    await display(utility_page, web_backend)
    await expect(utility_page.get_by_role("slider")).to_be_visible()
    await utility_page.screenshot(
        path=tmp_path / f"insight-{width}.png", full_page=True
    )
    assert await utility_page.evaluate(
        "document.documentElement.scrollWidth <= innerWidth"
    )
    assert not await utility_page.locator(".insights .panel").evaluate_all(
        "nodes => nodes.some(n=>n.scrollWidth>n.clientWidth+1)"
    )


async def test_pacific_meter_hours_and_forecast_stop_on_missing_readings(
    utility_page: Page, web_backend: WebBackend
) -> None:
    await utility_page.goto(web_backend.origin)
    result = await utility_page.evaluate("""async () => {
        const {review, profile, plans, rate, nights} =
            await import('/assets/insight-model.js');
        const intervals = (date, count) => {
            const start = Date.parse(date) / 1000;
            return Array.from({length: count}, (_, i) => ({
                start: start + i * 3600, end: start + (i+1) * 3600, wh: 1000
            }));
        };
        const daily = (date, wh) => ({
            period_from: date, period_to: date, electricity: {consumption_wh: wh}
        });
        const rows = intervals('2026-11-01T07:00:00Z', 25);
        const check = data =>
            review([daily('2026-11-01', 25000)], data, '2026-11-03').checks[0];
        const repeated = check(rows);
        const missing = check(rows.filter((_,i) => i !== 2));
        const overlap = check([...rows,rows[0]]);
        const spring = intervals('2026-03-08T08:00:00Z', 23);
        const skipped = review(
            [daily('2026-03-08', 23000)], spring, '2026-03-09'
        ).checks[0];
        const changed = daily('2026-11-01', 26001);
        const days = Array.from({length:28}, (_,i) => ({
            complete:true, hourly:true, start:0, end:86400,
            bins:Array(24).fill(i<21 ? 500 : 1000)
        }));
        return [
            repeated.state, repeated.measured, profile(repeated.days).hourly[1],
            missing.state, missing.missing, missing.delta, overlap.state,
            skipped.state, profile(skipped.days).hourly[2],
            review([changed],rows,'2026-11-03').checks[0].state,
            rate(plans['TOU-D-PRIME'],'2026-07-04',17),
            rate(plans['TOU-D-PRIME'],'2026-07-06',17),
            nights(days).high, nights(days.slice(0,14))
        ];
    }""")
    assert result == [
        "match",
        25000,
        1000,
        "gap",
        3600,
        None,
        "invalid",
        "match",
        None,
        "review",
        39,
        61,
        True,
        None,
    ]


async def test_daily_chart_separates_meters_and_never_totals_incomplete_days(
    utility_page: Page, web_backend: WebBackend
) -> None:
    page = utility_page
    today = datetime(2026, 4, 9, tzinfo=UTC)
    await page.clock.set_fixed_time(today + timedelta(hours=12))

    async def usage(route: Route) -> None:
        readings = [
            dict(
                account_id="demo-energy",
                service_id=service,
                start=(today - timedelta(days=i)).isoformat(),
                end=(today - timedelta(days=i - 1)).isoformat(),
                quantity=str(0 if i == 1 else 1250),
                unit="Wh",
            )
            for service in ("first", "second")
            for i in range(1, 8)
            if not (service == "second" and i == 4)
        ]
        readings.append(readings[-1])
        await route.fulfill(json={"items": readings, "coverage": [], "next_page": None})

    await page.route("**/v1/usage?*", usage)
    await page.set_viewport_size({"width": 669, "height": 867})
    await page.goto(web_backend.origin + "/#usage")
    await expect(page.get_by_text("7.5 kWh", exact=True)).to_be_visible()
    zero = page.get_by_role("button", name="Apr 8, 2026: 0 kWh")
    await zero.click()
    await expect(page.get_by_text("0 kWh", exact=True)).to_be_visible()
    await zero.press("ArrowLeft")
    previous = page.get_by_role("button", name="Apr 7, 2026: 1.25 kWh")
    await expect(previous).to_be_focused()
    await expect(previous).to_have_attribute("aria-pressed", "true")
    await page.set_viewport_size({"width": 382, "height": 580})
    await expect(previous).to_be_focused()
    await expect(previous).to_be_visible()
    await page.set_viewport_size({"width": 951, "height": 585})
    await expect(previous).to_be_focused()
    await expect(previous).to_have_attribute("aria-pressed", "true")
    await previous.click()
    await expect(page.get_by_text("7.5 kWh", exact=True)).to_be_visible()
    await page.get_by_label("Chart meter").select_option("1")
    await expect(page.get_by_text("5 of 7 complete days · kWh")).to_be_visible()
    await expect(page.get_by_text("7.5 kWh", exact=True)).to_have_count(0)
    await page.get_by_role("button", name="Apr 5, 2026: Incomplete").click()
    await expect(page.get_by_text("Incomplete day", exact=True)).to_be_visible()
