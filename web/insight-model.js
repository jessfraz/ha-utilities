// Billing dates are inclusive Pacific calendar dates, independent of the viewer.
// UTC seconds remain the identity of an interval, including the repeated hour.
const pacific = new Intl.DateTimeFormat('en-CA', {
  timeZone: 'America/Los_Angeles', year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', hourCycle: 'h23',
});

function wallTime(seconds) {
  const parts = {};
  for (const { type, value } of pacific.formatToParts(seconds * 1000)) parts[type] = value;
  return { date: `${parts.year}-${parts.month}-${parts.day}`, hour: Number(parts.hour) };
}

function midnight(date) {
  // 08:00 UTC is either midnight or 01:00 Pacific, before the transition.
  const anchor = Date.parse(`${date}T08:00:00Z`) / 1000;
  return anchor - wallTime(anchor).hour * 3600;
}

function shift(date, days) {
  return new Date(Date.parse(date) + days * 86400000).toISOString().slice(0, 10);
}

function lengthInDays(from, to) {
  return from && to ? (Date.parse(to) - Date.parse(from)) / 86400000 + 1 : 0;
}

function weekday(date) {
  return (new Date(date).getUTCDay() + 6) % 7;
}

function sum(items, get = x => x) {
  return items.reduce((result, item) => result + get(item), 0);
}

function median(values) {
  const sorted = [...values].sort((a, b) => a - b);
  const middle = Math.floor(sorted.length / 2);
  return sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2;
}

function electricServices(bills) {
  const groups = new Map();
  for (const bill of bills) {
    const electric = bill.electricity;
    if (electric?.utility !== 'southern_california_edison' || !electric.service_id
        || !Number.isSafeInteger(electric.consumption_wh) || electric.consumption_wh < 0) continue;
    const account = bill.account_id;
    const service = electric.service_id;
    const key = JSON.stringify([account, service]);
    if (!groups.has(key)) groups.set(key, { account, service, bills: [] });
    groups.get(key).bills.push(bill);
  }
  for (const group of groups.values()) {
    group.bills.sort((a, b) => b.issued_on.localeCompare(a.issued_on));
  }
  return [...groups.values()];
}

function calendar(rows) {
  const dates = new Map();
  function day(date) {
    if (!dates.has(date)) {
      const start = midnight(date);
      const end = midnight(shift(date, 1));
      dates.set(date, {
        date, start, end, cursor: start, wh: 0, missing: 0, invalid: false, hourly: true,
        bins: Array(24).fill(0), seconds: Array(24).fill(0),
      });
    }
    return dates.get(date);
  }

  // The store returns ordered, non-overlapping readings. Fail closed on
  // duplicates or boundary crossings rather than pricing estimated hours.
  for (const { start, end, wh } of rows) {
    if (![start, end, wh].every(Number.isSafeInteger) || end <= start || wh < 0) {
      throw new Error('Invalid electricity reading');
    }
    const { date, hour } = wallTime(start);
    const entry = day(date);
    if (start < entry.cursor || end > entry.end) {
      entry.invalid = true;
      if (end > entry.end) day(wallTime(end - 1).date).invalid = true;
      continue;
    }
    if (start > entry.cursor) {
      entry.missing += start - entry.cursor;
      entry.firstGap ??= entry.cursor;
    }
    entry.cursor = end;
    entry.wh += wh;
    if (start % 3600 + end - start > 3600) entry.hourly = false;
    entry.bins[hour] += wh;
    entry.seconds[hour] += end - start;
  }
  for (const item of dates.values()) {
    item.missing += item.end - item.cursor;
    if (item.cursor < item.end) item.firstGap ??= item.cursor;
    item.complete = !item.invalid && item.missing === 0;
  }
  return dates;
}

function checkBill(bill, dates) {
  const count = lengthInDays(bill.period_from, bill.period_to);
  const billed = bill.electricity.consumption_wh;
  if (!(count > 0 && count <= 90)) return { bill, billed, state: 'unavailable', days: [] };
  const days = [];
  let missing = 0;
  let firstGap;
  for (let i = 0; i < count; i++) {
    const date = shift(bill.period_from, i);
    const entry = dates.get(date);
    if (entry?.invalid) return { bill, billed, state: 'invalid', days: [] };
    if (entry) days.push(entry);
    if (!entry?.complete) {
      missing += entry ? entry.missing : midnight(shift(date, 1)) - midnight(date);
      firstGap ??= entry?.firstGap ?? midnight(date);
    }
  }
  const measured = days.length ? sum(days, d => d.wh) : null;
  const delta = missing ? null : billed - measured;
  const state = missing ? 'gap' : Math.abs(delta) <= 1000 ? 'match' : 'review';
  return { bill, billed, days, count, measured, delta, missing, firstGap, state };
}

// Rounded SCE bundled prices in cents, reviewed December 2026. Model only,
// not a historical tariff engine or a quote. No automatic plan changes.
// https://www.sce.com/save-money/rates-financing/residential-rate-plans/time-of-use-plans
const plans = {
  'TOU-D-PRIME': { from: 16, to: 21, summer: [26, 61, 39], winter: [30, 24, 45], credit: 0 },
  'TOU-D-4-9PM': { from: 16, to: 21, summer: [33, 59, 44], winter: [36, 32, 50], credit: 9 },
  'TOU-D-5-8PM': { from: 17, to: 20, summer: [34, 72, 51], winter: [37, 32, 55], credit: 9 },
};

function peak(plan, hour) {
  return hour >= plan.from && hour < plan.to;
}

function rate(plan, date, hour) {
  const month = Number(date.slice(5, 7));
  if (month >= 6 && month <= 9) {
    if (!peak(plan, hour)) return plan.summer[0];
    return plan.summer[weekday(date) >= 5 ? 2 : 1];
  }
  if (peak(plan, hour)) return plan.winter[2];
  return plan.winter[hour >= 8 && hour < plan.from ? 1 : 0];
}

function price(days, plan, allowance) {
  if (!plan || !days.length || days.some(d => !d.complete || !d.hourly)) return null;
  const base = 79 * days.length;
  const energy = sum(days, day => day.wh);
  let variable = 0;
  for (const day of days) {
    day.bins.forEach((wh, h) => { variable += wh / 1000 * rate(plan, day.date, h); });
  }
  const credit = plan.credit * Math.min(energy / 1000, Math.max(0, allowance ?? 0));
  return { cents: base + variable - credit, credit, beforeCredit: plan.credit > 0 && allowance == null };
}

function loadShift(days, plan, share, destination) {
  if (!plan || !days.length || days.some(d => !d.complete || !d.hourly)) return null;
  let peakWh = 0;
  let cents = 0;
  for (const day of days) {
    const cheaper = rate(plan, day.date, destination);
    day.bins.forEach((wh, hour) => {
      if (!peak(plan, hour)) return;
      peakWh += wh;
      cents += wh * share / 1000 * (rate(plan, day.date, hour) - cheaper);
    });
  }
  return { peakWh, movedWh: peakWh * share, cents };
}

function profile(days) {
  const samples = Array.from({ length: 7 }, () => Array.from({ length: 24 }, () => []));
  for (const day of days) {
    // A repeated hour has two samples' worth of time. A skipped hour has none.
    day.seconds.forEach((seconds, hour) => {
      if (seconds) samples[weekday(day.date)][hour].push(day.bins[hour] * 3600 / seconds);
    });
  }
  const mean = values => values.length ? sum(values) / values.length : null;
  return {
    grid: samples.map(row => row.map(mean)),
    hourly: Array.from({ length: 24 }, (_, h) => mean(samples.flatMap(row => row[h]))),
  };
}

function nights(days) {
  // Compare recent nights with this service's own baseline, not another home.
  const complete = days.filter(day => day.hourly && day.complete && day.end - day.start === 86400);
  if (complete.length < 21) return null;
  const recent = complete.slice(-7);
  const earlier = complete.slice(-28, -7);
  const night = day => sum(day.bins.slice(0, 6));
  const previous = median(earlier.map(night));
  const current = sum(recent, night) / recent.length;
  return { previous, current, high: current - previous >= 1000 && current >= previous * 1.25 };
}

function forecast(latest, dates, today) {
  // Only extrapolate a normal cycle after a full week with no holes. Exclude
  // the meter's partial trailing day, but never skip a hole in the middle.
  if (!(latest?.count >= 21 && latest.count <= 40)) return { reason: 'A full billing period is needed.' };
  const start = shift(latest.bill.period_to, 1);
  const end = shift(start, latest.count - 1);
  if (today > shift(end, 1)) return { reason: 'Waiting for a newer bill.' };
  const actual = [];
  for (let date = start; date < today && date <= end; date = shift(date, 1)) {
    const day = dates.get(date);
    if (!day?.complete || !day.hourly) {
      if (day?.invalid || [...dates.values()].some(d => d.date > date && d.date < today && d.wh >= 0)) {
        return { reason: 'Missing or irregular readings in this cycle.' };
      }
      break;
    }
    actual.push(day);
  }
  if (actual.length < 7) return { reason: 'Waiting for seven complete days after the last bill.' };
  const through = actual.at(-1).date;
  if (shift(through, 3) < today) return { reason: 'Recent readings are missing.' };
  const { grid, hourly } = profile(actual);
  const days = [...actual];
  for (let date = shift(through, 1); date <= end; date = shift(date, 1)) {
    const bins = Array(24).fill(0);
    const limit = midnight(shift(date, 1));
    for (let t = midnight(date); t < limit; t += 3600) {
      const { hour } = wallTime(t);
      bins[hour] += grid[weekday(date)][hour] ?? hourly[hour];
    }
    days.push({ date, bins, wh: sum(bins), hourly: true, complete: true });
  }
  return {
    start, end, through, observed: actual.length, days, actualWh: sum(actual, d => d.wh),
    projectedWh: sum(days, d => d.wh), estimate: price(days, plans[latest.bill.electricity.tariff]),
  };
}

function review(bills, rows, today) {
  const dates = calendar(rows);
  const checks = bills.map(bill => checkBill(bill, dates));
  return { checks, next: forecast(checks[0], dates, today) };
}

function explainChange(current, previous) {
  if (!current?.count || !previous?.count || previous.billed <= 0
      || shift(previous.bill.period_to, 1) !== current.bill.period_from) return null;
  const before = previous.bill.electricity.charges;
  const after = current.bill.electricity.charges;
  const dailyChange = current.billed / current.count - previous.billed / previous.count;
  if (before?.currency !== 'USD' || after?.currency !== 'USD' || before.minor_units <= 0) return { dailyChange };
  const length = before.minor_units * (current.count / previous.count - 1);
  const usage = dailyChange * current.count * before.minor_units / previous.billed;
  const change = after.minor_units - before.minor_units;
  return { dailyChange, change, length, usage, priceAndFees: change - length - usage };
}

function historyGroups(bills, accounts) {
  const groups = new Map();
  for (const bill of bills) {
    const quantities = bill.reported_quantities ?? [];
    for (const { kind, service_id, quantity } of quantities) {
      if (!['billed_water', 'propane_delivered'].includes(kind)) continue;
      const amount = Number(quantity.value);
      if (!Number.isFinite(amount) || amount < 0) continue;
      const water = kind === 'billed_water';
      const currency = bill.total.currency;
      const key = JSON.stringify([bill.account_id, service_id, kind, quantity.unit, currency]);
      const account = accounts.find(a => a.id === bill.account_id);
      const exclusive = account?.services.length === 1 && account.services[0].id === service_id
        && quantities.length === 1 && bill.new_charges?.currency === currency;
      const cost = exclusive ? bill.new_charges.minor_units : null;
      const days = lengthInDays(bill.period_from, bill.period_to);
      const volume = water ? (days > 0 ? amount / days : null) : amount;
      const unitCost = cost != null && cost >= 0 && amount > 0 ? cost / amount : null;
      if (!groups.has(key)) groups.set(key, { account: bill.account_id, water, unit: quantity.unit, currency, rows: [] });
      groups.get(key).rows.push({ bill, amount, days, volume, unitCost, cost });
    }
  }
  for (const group of groups.values()) {
    group.rows.sort((a, b) => b.bill.issued_on.localeCompare(a.bill.issued_on));
    for (const metric of ['volume', 'unitCost']) {
      const current = group.rows[0][metric];
      const prior = group.rows.slice(1).map(row => row[metric]).filter(n => n != null).slice(0, 6);
      if (current == null || prior.length < 3) continue;
      const typical = median(prior);
      group[metric] = { current, typical, high: current > 0 && current >= typical * 1.25, count: prior.length };
    }
  }
  return [...groups.values()];
}
export {
  wallTime, shift, electricServices, review, plans, rate, peak, price, loadShift, profile,
  nights, explainChange, historyGroups,
};
