import { wallTime, shift, electricServices, review, plans, peak, price, loadShift, profile,
  nights, explainChange, historyGroups } from './insight-model.js?v=__HA_APP_ASSET_ID__';
const rateSource = 'https://www.sce.com/save-money/rates-financing/residential-rate-plans/time-of-use-plans';
const weekdays = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];
const shortDate = value => new Date(value).toLocaleDateString('en-US', { timeZone: 'UTC', month: 'short', day: 'numeric' });
const number = (value, precision = 1) => value.toLocaleString(undefined, { maximumFractionDigits: precision });
const kwh = wh => `${number(wh / 1000, 3)} kWh`;
const signed = (value, format) => format(Math.abs(value)) === format(0) ? format(0) : `${value > 0 ? '+' : value < 0 ? '−' : ''}${format(Math.abs(value))}`;
const cash = (cents, currency = 'USD', digits = 2) => (cents / 100).toLocaleString(undefined, {
  style: 'currency', currency, minimumFractionDigits: digits, maximumFractionDigits: digits,
});
const time = h => `${h % 12 || 12} ${h < 12 ? 'am' : 'pm'}`;
const windowText = plan => `${time(plan.from)} to ${time(plan.to)}`;
const statusText = { match: 'Within 1 kWh', review: 'Check difference', gap: 'Missing readings', invalid: 'Conflicting readings', unavailable: 'Dates unavailable' };
const tones = { match: 'complete', review: 'exception', invalid: 'exception' };

function cycleLabel(bill) {
  if (!bill.period_from || !bill.period_to) return `Issued ${shortDate(bill.issued_on)}, ${bill.issued_on.slice(0, 4)}`;
  return `${shortDate(bill.period_from)} – ${shortDate(bill.period_to)}, ${bill.period_to.slice(0, 4)}`;
}

function formatGap(check) {
  const first = new Date(check.firstGap * 1000).toLocaleString('en-US', {
    timeZone: 'America/Los_Angeles', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit', timeZoneName: 'short',
  });
  const duration = check.missing < 3600 ? `${number(check.missing / 60)} min` : `${number(check.missing / 3600, 2)} h`;
  return `${duration} missing, starting ${first}. No comparison or savings estimate for this period.`;
}

export function createInsights({ node, api, panel, badge, openBill, accountName, billingUnits, accounts }) {

  const cache = new Map();
  const para = (text) => node('p', text, 'ins-note');
  const row = (...items) => {
    const element = node('div', undefined, 'ins-row');
    element.append(...items);
    return element;
  };
  function container(title, ...items) {
    const section = panel(title);
    const body = node('div', undefined, 'panel-body ins-body');
    body.append(...items);
    section.append(body);
    return section;
  }
  function metric(title, value, description) {
    const metric = node('div', undefined, 'ins-metric');
    metric.append(node('span', title), node('strong', value));
    if (description) metric.append(para(description));
    return metric;
  }
  function group(className, ...items) {
    const div = node('div', undefined, className);
    div.append(...items);
    return div;
  }
  function scale(ratio, tone = 'meter') {
    const track = node('div', undefined, `ins-track ins-${tone}`);
    track.setAttribute('aria-hidden', 'true');
    const fill = node('span');
    fill.style.width = `${Math.max(0, Math.min(1, ratio)) * 100}%`;
    track.append(fill);
    return track;
  }
  function picker(name, entries) {
    const label = node('label', name, 'form-field');
    const input = node('select');
    for (const [key, text] of entries) input.add(new Option(text, key));
    label.append(input);
    return { label, input };
  }
  function action(text, onClick) {
    const button = node('button', text, 'text-action');
    button.type = 'button';
    button.addEventListener('click', onClick);
    return button;
  }
  const today = () => wallTime(Math.floor(Date.now() / 1000)).date;
  async function readings(group, signal) {
    const date = today();
    const query = new URLSearchParams({
      account: group.account, service: group.service, from: shift(date, -398), to: shift(date, 1),
    });
    const key = String(query);
    if (!cache.has(key)) {
      const intervals = await api(`v1/electricity?${query}`, { signal });
      signal.throwIfAborted();
      cache.set(key, review(group.bills, intervals, date));
    }
    return cache.get(key);
  }
  function summary(bills, signal) {
    const services = electricServices(bills);
    if (!services.length) return null;
    const section = panel('Electricity check', ['Insights', 'insights']);
    section.classList.add('ins-summary');
    for (const service of services) {
      const line = node('div', 'Comparing billed and measured use…', 'panel-body ins-overview');
      line.setAttribute('role', 'status');
      section.append(line);
      readings(service, signal).then(({ checks, next }) => {
        if (signal.aborted) return;
        const latest = checks[0];
        const matches = checks.filter(item => item.state === 'match').length;
        const note = latest.state === 'match' ? `${matches} of ${checks.length} bills within 1 kWh`
          : latest.state === 'gap' ? 'A reading is missing' : statusText[latest.state];
        const text = [cycleLabel(latest.bill), `${kwh(latest.billed)} billed`];
        if (latest.delta != null) text.push(`${kwh(latest.measured)} measured`);
        if (next.projectedWh != null) text.push(`Next cycle: ~${number(next.projectedWh / 1000, 0)} kWh`);
        line.replaceChildren(group('ins-copy', node('strong', accountName(service.account)), para(text.join(' · '))),
          badge(checks.some(item => ['review', 'invalid'].includes(item.state)) ? 'exception'
            : matches === checks.length ? 'complete' : 'unknown', note));
      }).catch(() => {
        if (!signal.aborted) line.textContent = 'Meter data could not be loaded. Refresh to check the bills again.';
      });
    }
    return section;
  }

  function compare(check) {
    const { billed, measured, delta, state, bill } = check;
    const elements = [
      row(badge(tones[state] ?? 'unknown', statusText[state]), action('View bill', () => openBill(bill.id))),
    ];
    const max = Math.max(1, billed, measured ?? 0);
    for (const [name, amount, color] of [
      ['Billed', billed, 'billed'], [state === 'gap' ? 'Meter · partial' : 'Meter', measured, 'meter'],
    ]) {
      elements.push(group('ins-pair', row(node('span', name), node('strong', amount == null ? 'Not available' : kwh(amount))),
        scale((amount ?? 0) / max, color)));
    }
    if (delta != null) {
      elements.push(para(`${signed(delta, kwh)} billed minus measured. A difference of up to 1 kWh allows for statement rounding.`));
      if (state === 'review') elements.push(para('Check the service dates and meter changes before questioning the charge. This is a usage check, not a dollar audit.'));
    } else {
      elements.push(para(state === 'gap' ? formatGap(check)
        : state === 'invalid' ? 'Overlapping or irregular readings prevent a reliable comparison.'
          : 'This statement lacks a usable date range.'));
    }
    return container('Bill vs. meter', ...elements);
  }

  function change(check, previous) {
    const comparison = explainChange(check, previous);
    const charges = check.bill.electricity.charges;
    const items = [];
    if (charges) items.push(metric('Electricity charges', cash(charges.minor_units, charges.currency), check.bill.electricity.tariff));
    if (comparison) {
      const { change, length, usage, priceAndFees, dailyChange } = comparison;
      if (change != null) {
        items.push(row(node('strong', 'From the previous bill'), node('strong', signed(change, cash))));
        const max = Math.max(1, Math.abs(length), Math.abs(usage), Math.abs(priceAndFees));
        for (const [label, value] of [['Days in the cycle', length], ['Daily usage', usage], ['Rates, fees and other changes', priceAndFees]]) {
          items.push(group('ins-pair', row(node('span', label), node('strong', signed(value, cash))),
            scale(Math.abs(value) / max, value > 0 ? 'peak' : 'meter')));
        }
      }
      items.push(para(`${signed(dailyChange, kwh)} per day compared with the previous bill. ${change != null
        ? 'Estimates use the previous bill’s average cost per kWh. The remainder includes pricing, fees and credits.' : 'No comparable electricity charges on the two bills.'}`));
    } else items.push(para('Two consecutive statements with billed usage are needed to explain a change.'));
    return container('What changed', ...items);
  }

  function outlook(next) {
    if (next.reason) return container('Next bill estimate', para(next.reason));
    const { start, end, projectedWh, actualWh, through, days, observed, estimate } = next;
    const left = Math.max(0, projectedWh - actualWh);
    const values = [metric('Projected usage', `${number(projectedWh / 1000, 0)} kWh`)];
    if (estimate) values.push(metric(estimate.beforeCredit ? 'Before baseline credit' : 'Estimated charges', cash(estimate.cents, 'USD', 0)));
    const sub = `${observed} of ${days.length} days measured through ${shortDate(through)}. The projection repeats your weekday and hourly pattern over a cycle as long as the last one.`;
    return container('Next bill estimate',
      row(node('strong', `${shortDate(start)} – ${shortDate(end)}`), badge('unknown', 'Projection')),
      group('ins-grid', ...values), scale(actualWh / Math.max(1, projectedWh), 'forecast'),
      row(node('span', `${number(actualWh / 1000)} kWh read`), node('span', `${number(left / 1000)} kWh projected`)),
      para(sub), para(estimate ? 'Uses illustrative rates for the last billed plan. Excludes taxes, prior balances, solar credits and alternate generation charges.'
        : 'No price estimate without a recognized rate plan.'));
  }

  function axis(detailed = false) {
    const labels = node('div', undefined, 'ins-axis');
    labels.setAttribute('aria-hidden', 'true');
    if (detailed) labels.append(node('span'));
    for (let h = 0; h < 24; h += detailed ? 1 : 6) labels.append(node('span', time(h)));
    return labels;
  }

  function hourMap(grid) {
    const chart = node('div', undefined, 'ins-matrix');
    const viewport = group('ins-map', axis(true), chart);
    const selection = node('p', undefined, 'ins-caption');
    selection.setAttribute('role', 'status');
    const cells = [];
    const readings = grid.flat();
    const highest = Math.max(...readings.filter(value => value != null));
    let selected = readings.indexOf(highest);
    const minStep = 44 + 2; // Hit target and column gap.
    let step = minStep;
    let columns = 1;

    function pan(direction) {
      viewport.scrollLeft = (Math.round(viewport.scrollLeft / step) + direction * columns) * step;
    }
    const earlier = action('Earlier', () => pan(-1));
    const later = action('Later', () => pan(1));
    earlier.setAttribute('aria-label', 'Earlier hours');
    later.setAttribute('aria-label', 'Later hours');
    const pager = row(earlier, later);
    function updatePager() {
      earlier.disabled = viewport.scrollLeft < 1;
      later.disabled = viewport.scrollLeft + viewport.clientWidth >= viewport.scrollWidth - 1;
    }
    viewport.addEventListener('scroll', updatePager);

    function reveal() {
      viewport.scrollLeft = (selected % 24 - Math.floor(columns / 2)) * step;
    }
    // Fit whole hours next to the fixed weekday. Never scroll the page on load.
    const sizing = new ResizeObserver(() => {
      if (!viewport.isConnected) return sizing.disconnect();
      const space = viewport.clientWidth - 34;
      if (space <= 0) return;
      columns = Math.min(24, Math.max(1, Math.floor(space / minStep)));
      step = space / columns;
      viewport.style.setProperty('--hour-step', step + 'px');
      pager.hidden = columns === 24;
      reveal();
      updatePager();
    });
    sizing.observe(viewport);

    function select(index, focus = false) {
      const cell = cells[index];
      cells[selected].tabIndex = -1;
      cells[selected].setAttribute('aria-pressed', 'false');
      selected = index;
      cell.tabIndex = 0;
      cell.setAttribute('aria-pressed', 'true');
      selection.textContent = cell.getAttribute('aria-label');
      if (focus) cell.focus();
      const start = (index % 24) * step - viewport.scrollLeft;
      if (start < -1 || start + step > columns * step + 1) reveal();
    }
    grid.forEach((values, day) => {
      const line = node('div', undefined, 'ins-mapline');
      line.append(node('span', weekdays[day].slice(0, 3)));
      values.forEach((value, hour) => {
        const index = day * 24 + hour;
        const text = `${weekdays[day]}, ${time(hour)}: ${value == null ? 'No readings' : kwh(value)}`;
        const button = node('button');
        button.type = 'button';
        button.tabIndex = -1;
        button.setAttribute('aria-pressed', 'false');
        button.setAttribute('aria-label', text);
        button.title = text;
        if (value != null) button.style.setProperty('--level', `${8 + 92 * value / Math.max(1, highest)}%`);
        button.addEventListener('click', () => select(index));
        button.addEventListener('keydown', event => {
          const offsets = {
            ArrowRight: hour < 23 ? 1 : 0, ArrowLeft: hour ? -1 : 0,
            ArrowUp: day ? -24 : 0, ArrowDown: day < 6 ? 24 : 0,
            Home: -hour, End: 23 - hour,
          };
          if (!Object.hasOwn(offsets, event.key)) return;
          event.preventDefault();
          select(index + offsets[event.key], true);
        });
        cells.push(button);
        line.append(button);
      });
      chart.append(line);
    });
    select(selected);
    return group('ins-hour-map', row(node('h3', 'By day and hour'), pager), viewport, selection,
      para('Select an hour or use the arrow keys. Stronger color means higher use. Blank squares have no readings. All times Pacific.'));
  }

  function rhythm(days, plan) {
    const { grid, hourly } = profile(days);
    const active = hourly.filter(value => value != null);
    if (!active.length) return container('Daily pattern', para('No hourly readings for this period.'));
    const largest = Math.max(...active);
    const busiest = hourly.indexOf(largest);
    const hourChart = node('div', undefined, 'ins-hours');
    hourChart.setAttribute('aria-hidden', 'true');
    hourly.forEach((value, hour) => {
      const col = node('div', undefined, plan && peak(plan, hour) ? 'is-peak' : '');
      const bar = node('span');
      bar.style.height = `${100 * (value ?? 0) / Math.max(1, largest)}%`;
      col.append(bar);
      hourChart.append(col);
    });
    const note = plan ? `Orange marks ${windowText(plan)} on the billed plan.` : 'The billed plan is unknown.';
    const summary = largest ? `${time(busiest)} has the highest average use at ${kwh(largest)}.` : 'The meter reported zero use.';
    const section = container('Daily pattern', para(`${summary} ${note}`), group('ins-box', hourChart, axis()),
      hourMap(grid));
    const baseline = nights(days);
    if (baseline) {
      const { previous, current, high } = baseline;
      const foot = group('ins-night', row(node('strong', 'Midnight to 6 am'), badge(high ? 'exception' : 'unknown', high ? 'Use is up' : 'Overnight')),
        para(`${kwh(current)} per night in the last seven full nights, compared with a prior median of ${kwh(previous)}. A rise of at least 25% and 1 kWh per night is flagged.`));
      section.querySelector('.ins-body').append(foot);
    }
    return section;
  }

  function shifting(days, plan) {
    if (!plan) return container('Move flexible use', para('No time-of-use plan was identified on the bill.'));
    const slider = node('input');
    Object.assign(slider, { type: 'range', min: '0', max: '100', step: '5', value: '25' });
    const label = node('label', undefined, 'form-field ins-slider');
    const labelText = node('span');
    label.append(labelText, slider);
    const target = picker('Move it to', [['12', 'Midday · noon'], ['0', 'Overnight · midnight']]);
    const result = node('div', undefined, 'ins-shift');
    result.setAttribute('role', 'status');
    const update = () => {
      const percent = Number(slider.value);
      const move = loadShift(days, plan, percent / 100, Number(target.input.value));
      labelText.textContent = `Share of peak use: ${percent}%`;
      slider.setAttribute('aria-valuetext', `${percent}%`);
      result.replaceChildren(metric('Estimated savings this period', cash(move.cents)),
        para(`${kwh(move.movedWh)} moved out of ${kwh(move.peakWh)} used from ${windowText(plan)}.`));
    };
    slider.addEventListener('input', update);
    target.input.addEventListener('change', update);
    update();
    return container('Move flexible use', result, label, target.label,
      para('Try a different charging or laundry time. The estimate moves the same energy on the same days, not a percentage of your entire bill. Nothing is scheduled or switched.'));
  }

  function rates(days, tariff) {
    const label = node('label', 'Baseline allowance for this bill (kWh)', 'form-field');
    const input = node('input');
    Object.assign(input, { type: 'number', min: '0', step: 'any', inputMode: 'decimal', placeholder: 'Optional · from your bill' });
    label.append(input);
    const result = node('div', undefined, 'ins-rates');
    result.setAttribute('role', 'status');
    const update = () => {
      if (!input.validity.valid || (input.value && !Number.isFinite(input.valueAsNumber))) {
        result.replaceChildren(para('Use zero or a positive number for the baseline allowance.'));
        return;
      }
      const credit = input.value === '' ? null : input.valueAsNumber;
      const quotes = Object.entries(plans).map(([name, plan]) => ({ name, ...price(days, plan, credit) }));
      const max = Math.max(1, ...quotes.map(q => q.cents));
      result.replaceChildren();
      for (const { name, cents, beforeCredit } of quotes) {
        const line = row(node('strong', name), node('strong', cash(cents)));
        const active = name === tariff;
        const item = group('ins-pair', line, scale(cents / max, active ? 'meter' : 'billed'));
        const notes = [];
        if (active) notes.push('Billed plan');
        if (beforeCredit) notes.push('Before baseline credit');
        if (name === 'TOU-D-PRIME' && !active) notes.push('Check PRIME eligibility');
        if (notes.length) item.append(para(notes.join(' · ')));
        result.append(item);
      }
    };
    input.addEventListener('input', update);
    update();
    const link = node('a', 'SCE plan details and eligibility', 'text-action');
    Object.assign(link, { href: rateSource, target: '_blank', rel: 'noreferrer noopener' });
    const facts = node('details', undefined, 'ins-method');
    facts.append(node('summary', 'How prices are estimated'), para('Rounded bundled SCE rates reviewed in December 2026. Includes 79¢ a day. A 9¢ per kWh credit applies to the smaller of use or the entered allowance on 4–9 and 5–8. PRIME has no baseline credit.'),
      para('Summer is June through September. The model uses weekday and weekend prices, with no holiday overrides. It excludes other discounts, taxes, third-party generation, solar exports and prior balances. It is not a quote.'),
      link);
    return container('Compare plans', para('Same meter readings on three SCE plans. Enter the baseline allowance to include the credit.'), result, label, facts);
  }

  function checksPanel(checks) {
    const section = panel('Bill history');
    const list = node('ul', undefined, 'record-list ins-bills');
    const max = Math.max(1, ...checks.map(c => c.billed));
    for (const check of checks) {
      const item = node('li');
      const label = cycleLabel(check.bill);
      const change = check.delta == null ? null : signed(check.delta, kwh);
      const name = action(label, () => openBill(check.bill.id));
      name.setAttribute('aria-label', `View bill for ${label}`);
      item.append(group('ins-copy', name, para(`${kwh(check.billed)} billed${change ? ` · ${change} vs. meter` : ''}`),
        scale(check.billed / max, 'billed')), badge(tones[check.state] ?? 'unknown', statusText[check.state]));
      list.append(item);
    }
    section.append(list, node('p', 'The bar shows billed use. Select a date for the original bill. Missing hours are never counted as zero.', 'section-note'));
    return section;
  }


  function volumeHistory(grouped) {
    const { water, rows, unit, currency, account } = grouped;
    const units = billingUnits[unit] ?? unit;
    const volumeLabel = water ? 'Daily use' : 'Delivery size';
    const volume = n => n == null ? 'Period missing' : `${number(n, 3)} ${units}${water ? '/day' : ''}`;
    const unitCost = n => n == null ? 'Cost not split' : `${cash(n, currency, 3)}/${units}`;
    const section = panel(water ? 'Water use' : 'Propane deliveries');
    const items = node('ul', undefined, 'record-list ins-bills');
    const top = Math.max(1, ...rows.map(entry => entry.volume ?? 0));
    const header = group('panel-body ins-body', node('strong', accountName(account)));
    for (const [key, title, format] of [['volume', volumeLabel, volume], ['unitCost', 'Cost per unit', unitCost]]) {
      const comparison = grouped[key];
      if (!comparison) continue;
      const { current, typical, count, high } = comparison;
      const note = `${title}: ${format(current)} vs. ${format(typical)} median for the prior ${count}.`;
      header.append(high ? row(para(note), badge('exception', 'Up 25% or more')) : para(note));
    }
    if (!grouped.volume && !grouped.unitCost) header.append(para('Three prior readings are needed to flag a change.'));
    for (const entry of rows) {
      const title = water ? cycleLabel(entry.bill) : `${shortDate(entry.bill.issued_on)}, ${entry.bill.issued_on.slice(0, 4)}`;
      const period = water ? `${number(entry.amount, 3)} ${units} · ` : '';
      const bar = group('ins-copy', action(title, () => openBill(entry.bill.id)), para(`${period}${unitCost(entry.unitCost)}`));
      if (entry.volume != null) bar.append(scale(entry.volume / top, water ? 'billed' : 'peak'));
      const item = node('li');
      item.append(bar, node('strong', volume(entry.volume)));
      items.append(item);
    }
    section.append(header, items, node('p', `Unit cost uses new charges, including fees, only on single-service bills. ${water ? 'Daily averages account for different cycle lengths.' : 'Delivered volume is not measured consumption.'}`, 'section-note'));
    return section;
  }

  async function render(parent, bills, signal) {
    const services = electricServices(bills);
    const histories = historyGroups(bills, accounts());
    const root = node('div', undefined, 'insights');
    if (!services.length && !histories.length) {
      root.append(container('No comparable bills yet',
        para('Electricity checks need a statement with usage tied to one Edison service. Water and propane history appears when a bill has a measured quantity.')));
    }
    const electricity = node('div', undefined, 'ins-electric');
    if (services.length) {
      const service = picker('Electricity service', services.map((s, i) => [i,
        `${accountName(s.account)}${services.length > 1 ? ` · ${s.service}` : ''}`]));
      const period = picker('Billing period', []);
      const tools = group('ins-tools', service.label, period.label);
      const selected = node('div', undefined, 'ins-selected');
      const content = node('div');
      electricity.append(tools, selected, content);
      root.append(electricity);
      let ticket = 0;
      const choose = async () => {
        const active = ++ticket;
        const chosen = services[Number(service.input.value)];
        period.input.replaceChildren(...chosen.bills.map((bill, i) => new Option(cycleLabel(bill), i)));
        period.input.disabled = true;
        selected.replaceChildren(para('Checking meter coverage…'));
        content.replaceChildren();
        try {
          const { checks, next } = await readings(chosen, signal);
          if (signal.aborted || ticket !== active) return;
          const pick = () => {
            const i = Number(period.input.value);
            const check = checks[i];
            const tariff = check.bill.electricity.tariff;
            selected.replaceChildren(group('two-column', compare(check), change(check, checks[i + 1])));
            if (check.delta != null && check.days.every(d => d.hourly)) {
              selected.append(group('two-column', rhythm(check.days, plans[tariff]),
                group('ins-stack', shifting(check.days, plans[tariff]), rates(check.days, tariff))));
            } else {
              selected.append(para('Daily patterns, plan comparison and load shifting need complete hourly coverage. Choose another period above.'));
            }
          };
          period.input.onchange = pick;
          period.input.disabled = false;
          pick();
          content.append(group('two-column', checksPanel(checks), outlook(next)));
        } catch (error) {
          if (signal.aborted || ticket !== active) return;
          selected.replaceChildren(container('Unable to check the meter',
            para('The interval request failed or returned invalid readings. No bills were changed.'), action('Try again', choose)));
        }
      };
      service.input.addEventListener('change', choose);
      parent.replaceChildren(root);
      await choose();
    }
    if (signal.aborted) return;
    if (histories.length) root.append(group('two-column', ...histories.map(volumeHistory)));
    if (!services.length) parent.replaceChildren(root);
  }
  return { summary, render, reset: () => cache.clear() };
}
