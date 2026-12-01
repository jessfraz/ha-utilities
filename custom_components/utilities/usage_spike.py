"""Detect unusually high water use using complete, measured local days."""

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from hashlib import sha256
from statistics import median
from urllib.parse import urlencode

from homeassistant.components import persistent_notification
from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import DOMAIN, MAX_USAGE_ROWS
from .models import Usage, page

CONF_WATER_ALERT_METER = "water_alert_meter"
CONF_WATER_ALERT_RATIO = "water_alert_ratio"
CONF_WATER_ALERT_GALLONS = "water_alert_gallons"
OFF = "off"
MAX_READ_AGE = timedelta(days=7)


@dataclass(frozen=True, slots=True)
class WaterAlertOptions:
    account: str
    service: str
    ratio: Decimal
    gallons: Decimal

    @classmethod
    def configured(cls, options: Mapping[str, object]) -> WaterAlertOptions | None:
        try:
            return cls.parse(
                options.get(CONF_WATER_ALERT_METER),
                options.get(CONF_WATER_ALERT_RATIO),
                options.get(CONF_WATER_ALERT_GALLONS),
            )
        except ValueError:
            return None

    @classmethod
    def parse(cls, meter: object, ratio: object, gallons: object) -> WaterAlertOptions:
        if not isinstance(meter, str) or meter.count("/") != 1:
            raise ValueError("Select a water meter")
        account, service = meter.split("/")
        if not account or not service:
            raise ValueError("Select a water meter")
        if type(ratio) not in {int, float} or type(gallons) not in {int, float}:
            raise ValueError("Enter both alert thresholds")
        factor, difference = Decimal(str(ratio)), Decimal(str(gallons))
        if (
            not factor.is_finite()
            or not difference.is_finite()
            or not Decimal(1) < factor <= Decimal(100)
            or not Decimal(0) < difference <= Decimal(100_000)
        ):
            raise ValueError("Enter valid alert thresholds")
        return cls(account, service, factor, difference)


@dataclass(frozen=True, slots=True)
class DailyWaterUse:
    day: date
    gallons: Decimal
    usual_gallons: Decimal

    def exceeds(self, options: WaterAlertOptions) -> bool:
        return (
            self.gallons > self.usual_gallons * options.ratio
            and self.gallons - self.usual_gallons >= options.gallons
        )


def _midnight(day: date) -> datetime:
    return dt_util.as_utc(datetime.combine(day, time.min, dt_util.DEFAULT_TIME_ZONE))


def _total_gallons(
    rows: Sequence[Usage], start: datetime, end: datetime
) -> Decimal | None:
    """A gap, overlap, wrong unit or crossing midnight is unassessable."""
    cursor = start
    total = Decimal(0)
    for row in rows:
        if row.end <= start or row.start >= end:
            continue
        if row.start != cursor or row.end > end or row.unit != "Gallon":
            return None
        total += row.quantity
        cursor = row.end
    return total if cursor == end else None


def compare_days(rows: list[Usage], now: datetime) -> DailyWaterUse | None:
    """Compare the newest complete day to the preceding four matching weekdays."""
    ordered = sorted(rows, key=lambda row: row.start)
    today = dt_util.as_local(now).date()

    def daily_total(day: date) -> Decimal | None:
        return _total_gallons(
            ordered, _midnight(day), _midnight(day + timedelta(days=1))
        )

    for age in range(1, MAX_READ_AGE.days + 1):
        day = today - timedelta(days=age)
        current = daily_total(day)
        if current is None:
            continue
        baseline: list[Decimal] = []
        for weeks in range(1, 5):
            amount = daily_total(day - timedelta(weeks=weeks))
            if amount is None:
                return None
            baseline.append(amount)
        return DailyWaterUse(day, current, median(baseline))
    return None


class WaterAlert:
    """Check measured history and show at most one HA alert per local day."""

    def __init__(
        self, hass: HomeAssistant, entry_id: str, options: WaterAlertOptions
    ) -> None:
        self.hass = hass
        self.options = options
        meter_key = sha256(f"{options.account}/{options.service}".encode()).hexdigest()
        self._identity = f"{DOMAIN}.{entry_id}.water_alert.{meter_key}"
        self._store = Store[str](hass, 1, self._identity)
        self._checked: tuple[date, datetime] | None = None
        self.saving = False

    async def async_check(
        self,
        imported_at: datetime,
        read: Callable[[str], Awaitable[object]],
        active: Callable[[], bool],
    ) -> None:
        now = dt_util.now()
        marker = (now.date(), imported_at)
        if marker == self._checked:
            return
        end = _midnight(now.date())
        start = _midnight(now.date() - MAX_READ_AGE - timedelta(weeks=4))
        query = {
            "account": self.options.account,
            "service": self.options.service,
            "actual_only": "true",
            "from": start.date().isoformat(),
            "to": (end - timedelta(microseconds=1)).date().isoformat(),
            "limit": "200",
        }
        readings: list[Usage] = []
        seen_cursors: set[str] = set()
        while len(readings) < MAX_USAGE_ROWS:
            items, cursor, coverage = page(
                await read("/v1/usage?" + urlencode(query)), maximum=200
            )
            if not active():
                return
            if any(
                row.account_id == self.options.account
                and row.capability == "usage"
                and row.state not in {"complete", "partial"}
                for row in coverage
            ):
                self._checked = marker
                return
            for item in items:
                row = Usage.parse(item)
                if (row.account_id, row.service_id) != (
                    self.options.account,
                    self.options.service,
                ):
                    raise ValueError("Usage does not match the selected water meter")
                readings.append(row)
            if cursor is None:
                break
            if cursor in seen_cursors or not items:
                raise ValueError("Non-advancing measured usage page")
            seen_cursors.add(cursor)
            query["page"] = cursor
        else:
            self._checked = marker
            return
        use = compare_days(readings, now)
        if use is not None and use.exceeds(self.options):
            day = use.day.isoformat()
            last_alert = await self._store.async_load()
            if not active():
                return
            if last_alert is None or last_alert < day:
                # Notify while this entry owns the action. Unload waits for the
                # local write and cannot publish after ownership has ended.
                self.saving = True
                try:
                    persistent_notification.async_create(
                        self.hass,
                        f"On {day}, the meter reported {use.gallons:,.0f} gallons. "
                        f"The median for the previous four matching weekdays was "
                        f"{use.usual_gallons:,.0f} gallons.",
                        title="Unusually high water use",
                        notification_id=self._identity,
                    )
                    await self._store.async_save(day)
                finally:
                    self.saving = False
        self._checked = marker
