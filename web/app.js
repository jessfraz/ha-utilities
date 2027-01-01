import { adaptDisclosure, createAppNavigation, createViewMenu, createMetricGroup, createPdfDocument, createStatusBadge, homeAssistantReviewHost, dismissOnBackdrop, isPlainNavigationClick, mountAppShell, revealCurrentView, setNotice } from './shell.js?v=__HA_KIT_ASSET_ID__';
import { shift } from './insight-model.js?v=__HA_APP_ASSET_ID__';
import { createInsights } from './insights.js?v=__HA_APP_ASSET_ID__';
import { createConnections } from './connections.js?v=__HA_APP_ASSET_ID__';

const byId = (id) => document.getElementById(id);
const content = byId('content');
const viewSwitch = document.querySelector('.view-switch');
const notice = byId('notice');
const errorNotice = byId('error');
const signInAgain = byId('sign-in-again');
const isIngress = document.documentElement.dataset.ingress === 'true';
// A matching fragment id would make the browser open More over the queue.
viewSwitch.querySelector('[data-view="paper-bills"]').hidden = !isIngress;
const retry = byId('retry');
const detail = byId('bill-detail');
const views = {
  overview: ['Overview', 'Bills and service data from your utilities.'],
  insights: ['Insights', 'Compare bills with meter readings and explore what changes your costs.'],
  bills: ['Bills', 'Billing history, charges, and source documents.'],
  collections: ['Trash collections', 'Scheduled pickups, completion reports, and exceptions.'],
  usage: ['Usage', 'Billed quantities and meter intervals from your utilities.'],
  ...(isIngress ? { 'paper-bills': ['Paper bills', 'Review paper bills received in Mail.'] } : {}),
  settings: ['Settings', 'Utility connections and sync.'],
};
const names = {
  waste_management: 'Waste Management', bayou: 'Bayou',
  lvmwd: 'LVMWD', superior_propane: 'Superior Propane', starlink: 'Starlink', spectrum: 'Spectrum',
  bills: 'Bills', balances: 'Balances', payments: 'Payments', services: 'Services',
  collections: 'Trash collections', usage: 'Usage',
  complete: 'Available', partial: 'Partial coverage', unavailable: 'Unavailable',
  unsupported: 'Not supported', not_configured: 'Not configured',
  scheduled: 'Scheduled', completed: 'Completed', exception: 'Exception', unknown: 'Unknown',
  running: 'Syncing', failed: 'Sync failed', interrupted: 'Sync interrupted',
  waste: 'Waste', recycling: 'Recycling', electricity: 'Electricity', gas: 'Gas', water: 'Water',
  internet: 'Internet', propane: 'Propane',
};
const billingUnits = {
  hundred_cubic_feet: 'CCF', us_gallon: 'US gal', cubic_meter: 'm³', byte: 'B',
  gigabyte: 'GB', terabyte: 'TB', count: 'unit', cubic_yard: 'yd³', day: 'day', month: 'month',
};
const reportedQuantityNames = { billed_water: 'Billed water', propane_delivered: 'Propane delivered' };
const sourceNames = {
  invoice: 'Invoice', statement: 'Statement', supporting: 'Supporting document',
  payment_confirmation: 'Payment confirmation', delivery_ticket: 'Delivery ticket', usage_export: 'Usage export',
};
const reasonLabels = {
  not_configured: 'Provider credentials are not configured.',
  credentials_missing: 'Provider credentials are not configured.',
  credentials_not_configured: 'Provider credentials are not configured.',
  not_synced: 'This account has not been synced yet.',
  authentication: 'Provider authentication needs attention.',
  authentication_required: 'Provider authentication needs attention.',
  access_denied: 'Provider access has not been granted.',
  rate_limited: 'The provider has limited requests. Try syncing later.',
  unavailable: 'The provider could not be reached.',
  provider_unavailable: 'The provider could not be reached.',
  provider_preparing_history: 'The provider is still preparing your history. Try again later.',
  invalid_response: 'The provider response could not be verified.',
  binding_mismatch: 'Provider data did not match the configured account or service.',
  unsupported: 'This provider does not report this data through the supported API.',
  provider_not_supported: 'This provider does not report this data through the supported API.',
  no_documented_payment_history: 'The supported API does not document payment history. Payment or settlement cannot be established here.',
  not_a_collection_provider: 'This provider does not report waste collections.',
  previous_cycle_balance_only: 'Bills include the previous-cycle balance, not a live account balance.',
  invoice_associated_payments_only: 'Only payments attached to returned invoices are reported, not a complete payment ledger.',
  bounded_history_and_next_pickup: 'Reported history and the next pickup are available. A complete future collection calendar is not provided.',
  provider_reauthentication_required: 'Reauthentication is needed through the provider. Utilities cannot change authentication factors.',
  bills_not_ready_or_locked: 'Some bills are still processing or unavailable to the API. Utilities does not unlock bills.',
  utility_has_no_intervals: 'This utility does not provide interval data through Bayou.',
  account_has_no_intervals: 'No interval data is available for this account.',
  no_bound_services: 'No service is explicitly bound to this account.',
  interval_gaps_or_data_not_ready: 'Intervals have gaps or are still processing. They are not continuous energy statistics.',
  document_import: 'Additional history may be available from the utility.',
  more_pages: 'The sync has more provider data to read.',
  sync_in_progress: 'The sync is still reading provider data.',
  process_interrupted: 'The last sync was interrupted. Saved observations remain available.',
  fictional_demo: 'Fictional example data. No utility provider is connected.',
};

let view = 'overview';
let activeRoute = { view };
let detailOpener = null;
let accounts = [];
const insights = createInsights({ node, api, panel, badge, openBill, accountName, billingUnits, accounts: () => accounts });
let providers = [];
let connections = [];
let summary = null;
let health = null;
let ready = false;
let paperReady = false;
let started = false;
let sessionExpired = false;
let generation = 0;
let viewController = null;
let detailController = null;
let syncTimer = null;
let syncPollController = null;
let syncJobs = [];
let updateSyncView = null;
const startingSyncAccounts = new Set();
let loadController = null;
const listState = new Map();
const importProviderPrefix = 'import_provider/';
const refresh = node('button', 'Refresh');
refresh.type = 'button';
refresh.className = 'quiet';
refresh.setAttribute('aria-label', 'Refresh local utility data');
const shell = mountAppShell({
  viewBar: viewSwitch,
  name: 'Utilities', header: byId('header'), footer: byId('footer'),
  sourceUrl: 'https://github.com/jessfraz/ha-utilities',
  actions: [refresh], status: 'Connecting',
});
const embedded = byId('header').classList.contains('kit-view-bar');
if (embedded) createViewMenu(viewSwitch, { primary: 3, actions: [refresh] });
const connectionManager = createConnections({
  api, node, providers: () => providers, onError: showError,
  updated: load,
  details: renderConnectionDetails,
});

function node(tag, text, className) {
  const value = document.createElement(tag);
  if (text !== undefined) value.textContent = text;
  if (className) value.className = className;
  return value;
}

function label(value) { return names[value] ?? String(value).replaceAll('_', ' '); }
function accountName(id) {
  const account = accounts.find((item) => item.id === id);
  return account ? companyName(account) : 'Unknown utility';
}
function companyName(account) {
  return connections.find((item) => item.id === account.connection_id)?.utility_name ?? providerName(account.provider);
}
function companyKey(account) {
  const connection = connections.find((item) => item.id === account.connection_id);
  return connection ? `bayou/${connection.utility_id}` : account.provider;
}
function providerName(id) { return providers.find((provider) => provider.id === id)?.name ?? label(id); }
function accountLabel(id) {
  return accountName(id);
}
function importedVendors(bindings = accounts) {
  const vendors = new Map();
  for (const account of bindings) {
    if (account.source.kind !== 'manual_import') continue;
    if (!vendors.has(account.provider)) vendors.set(account.provider, []);
    vendors.get(account.provider).push(account);
  }
  return vendors;
}
function accountBadge(id) {
  const account = accounts.find((item) => item.id === id);
  const identity = account ? companyKey(account) : id;
  let hash = 2166136261;
  for (const character of identity) hash = Math.imul(hash ^ character.codePointAt(0), 16777619) >>> 0;
  return node('span', accountName(id), `account-badge account-color-${hash % 6}`);
}
function accountCell(id) {
  const result = cell();
  result.append(accountBadge(id));
  return result;
}
function serviceName(id) {
  for (const account of accounts) {
    const service = account.services.find((item) => item.id === id);
    if (service) return label(service.kind);
  }
  return 'Unknown service';
}
function calendarDate(value) {
  if (!value) return 'Date unavailable';
  const date = new Date(`${value}T12:00:00`);
  return Number.isNaN(date.valueOf()) ? 'Invalid date' : date.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' });
}
function timestamp(value) {
  if (!value) return 'Not reported';
  const date = new Date(value);
  return Number.isNaN(date.valueOf()) ? 'Invalid date' : date.toLocaleString(undefined, { year: 'numeric', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit', timeZoneName: 'short' });
}
function money(value) {
  if (!value) return 'Not reported';
  try {
    return new Intl.NumberFormat(undefined, { style: 'currency', currency: value.currency }).format(value.minor_units / 100);
  } catch {
    return `${value.minor_units} minor units (${value.currency})`;
  }
}
function count(value) { return new Intl.NumberFormat().format(value); }
function dateInputValue(date) {
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`;
}
function dateOffset(days) {
  const date = new Date();
  date.setDate(date.getDate() + days);
  return dateInputValue(date);
}
function defaultSyncDates() {
  const today = new Date();
  const from = new Date(today);
  from.setDate(1);
  from.setMonth(from.getMonth() - 3);
  const lastDay = new Date(from.getFullYear(), from.getMonth() + 1, 0).getDate();
  from.setDate(Math.min(today.getDate(), lastDay));
  return [dateInputValue(from), dateInputValue(today)];
}
function badge(value, text = label(value)) {
  const tone = ['complete', 'completed'].includes(value) ? 'success'
    : ['partial', 'unavailable', 'exception', 'failed', 'interrupted'].includes(value) ? 'warning' : 'neutral';
  return createStatusBadge(text, tone);
}
const routeBillId = /^[A-Za-z0-9][A-Za-z0-9_:.-]{0,511}$/;
const home = { view: 'overview' };
const navigation = createAppNavigation({
  scope: 'utilities',
  parse: (path) => {
    if (path === '/') return home;
    const [next, dialog, id, section, ...extra] = path.slice(1).split('/');
    if (!Object.hasOwn(views, next) || extra.length) return null;
    if (!dialog && !id && !section) return { view: next };
    if (next === 'paper-bills') {
      if (dialog === 'review' && /^[a-f0-9]{64}$/.test(id) && !section)
        return { view: next, paperPath: `/review/${id}` };
      if (dialog === 'scan' && /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/.test(id) && section && /^[A-Za-z0-9_-]{1,200}$/.test(section))
        return { view: next, paperPath: `/scan/${id}/${section}` };
      return null;
    }
    if (dialog === 'bill' && id && (!section || section === 'documents')) {
      try {
        const bill = decodeURIComponent(id);
        if (routeBillId.test(bill)) return { view: next, id: bill, documents: section === 'documents' };
      } catch { return null; }
    }
    return null;
  },
  format: (route) => route.view === 'overview' && !route.id ? '/' : `/${route.view}${route.paperPath ?? ''}${route.id ? `/bill/${encodeURIComponent(route.id)}${route.documents ? '/documents' : ''}` : ''}`,
  fallback: (path) => {
    const next = path.split('/')[1];
    return Object.hasOwn(views, next) ? { view: next } : home;
  },
  readLocal: (url) => `/${url.hash.slice(1).replace(/^\//, '')}`,
  writeLocal: (path, base) => new URL(path === '/' ? './' : `#${path.slice(1)}`, base),
  render: renderRoute,
  onHostChange: updateRouteLinks,
});

function updateRouteLinks() {
  for (const link of document.querySelectorAll('[data-view]'))
    link.href = navigation.url({ view: link.dataset.view });
  document.querySelector('.wordmark').href = navigation.url(home);
}

async function renderRoute(route, opener) {
  const previous = activeRoute;
  activeRoute = route;
  const changed = route.view !== view;
  view = route.view;
  if (changed && previous.view === 'paper-bills') content.querySelector('utilities-mail-review')?.remove();
  if (started && changed && (view === 'paper-bills' || previous.view === 'paper-bills')
      && (!ready || sessionExpired || loadController)) return load();
  if (ready && view === 'collections' && !accountsFor('collections').length)
    return navigation.go(home, { replace: true });
  const closing = detail.open && !route.id;
  if (closing) {
    detailController?.abort();
    detail.close();
  }
  if (changed || (view === 'paper-bills' && previous.paperPath !== route.paperPath)) await renderView();
  if (activeRoute !== route || !ready) return;
  signInAgain.href = `login#${view}`;
  if (route.id) {
    if (opener) detailOpener = opener;
    if (previous.id !== route.id || previous.documents !== route.documents || !detail.open)
      await showBill(route.id, { showDocuments: route.documents });
  } else if (closing) {
    (detailOpener?.isConnected && detailOpener.getClientRects().length ? detailOpener : byId('main')).focus();
    detailOpener = null;
  }
}

function navigate(next) {
  if (Object.hasOwn(views, next)) return navigation.go({ view: next });
}

function openBill(id, { showDocuments = false } = {}) {
  if (!routeBillId.test(id)) return;
  return navigation.go({ view, id, documents: showDocuments }, { opener: document.activeElement });
}

function accountSupports(account, capability) {
  if (account.source.kind === 'manual_import') {
    return !!summary?.coverage.some((item) => item.account_id === account.id && item.capability === capability && item.state !== 'unsupported');
  }
  const provider = providers.find((provider) => provider.id === account.provider);
  return !!provider?.capabilities.includes(capability)
    && !summary?.coverage.some((item) => item.account_id === account.id && item.capability === capability && item.state === 'unsupported');
}

function accountsFor(capability) {
  return accounts.filter((account) => accountSupports(account, capability));
}

class ApiError extends Error {
  constructor(status, code) {
    super(status === 401 ? 'This session has expired. Sign in again to refresh saved data.'
      : status === 403 ? 'This user does not have permission for this action.'
      : status === 404 ? 'This record is no longer available.'
      : status === 409 ? 'A sync is already running for this account. Wait for it to finish before starting another.'
      : status === 400 || status === 422 ? 'These filters or dates could not be accepted. Check the selected range.'
      : status === 429 ? 'Too many requests. Try again in a moment.'
      : 'Utilities could not load this data. Previously saved records have not changed.');
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
  }
}

async function api(path, { signal, body } = {}) {
  let response;
  try {
    response = await fetch(path, {
      method: body === undefined ? 'GET' : 'POST', signal,
      credentials: 'same-origin', headers: body === undefined ? { Accept: 'application/json' } : { Accept: 'application/json', 'Content-Type': 'application/json', 'X-Utilities-Request': '1' },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch (error) {
    if (error.name === 'AbortError') throw error;
    throw new ApiError(0);
  }
  if (!response.ok) {
    let code;
    if (response.status === 503) {
      try {
        const payload = await response.json();
        if (typeof payload?.error_code === 'string') code = payload.error_code;
      } catch (error) {
        if (error.name === 'AbortError') throw error;
      }
    }
    throw new ApiError(response.status, code);
  }
  try { return await response.json(); }
  catch { throw new ApiError(502); }
}

function requirePage(value) {
  if (!value || !Array.isArray(value.items) || !Array.isArray(value.coverage)
      || (value.next_page !== null && typeof value.next_page !== 'string')) throw new ApiError(502);
  return value;
}

async function allBindings(path, signal, filters) {
  const items = [];
  const seen = new Set();
  let cursor = null;
  do {
    const query = new URLSearchParams({ limit: '100', ...filters });
    if (cursor) query.set('page', cursor);
    const page = requirePage(await api(`${path}?${query}`, { signal }));
    items.push(...page.items);
    cursor = page.next_page;
    if (cursor && (seen.has(cursor) || seen.size >= 100)) throw new ApiError(502);
    if (cursor) seen.add(cursor);
  } while (cursor);
  return items;
}

function showError(error, accountId) {
  if (error.name === 'AbortError') return;
  if (error instanceof ApiError && error.status === 401) {
    sessionExpired = true;
    updateSyncView?.();
    const value = byId('freshness-badge');
    value.replaceChildren(createStatusBadge(isIngress ? 'Home Assistant session expired' : 'Session expired', 'warning'));
    shell.setStatus(`${isIngress ? 'Home Assistant sign-in' : 'Sign-in'} required · showing saved data`);
    signInAgain.href = `login#${view}`;
    signInAgain.hidden = isIngress;
    showNotice(isIngress ? 'Your Home Assistant session has expired. Reopen Utilities from Home Assistant.' : error.message, 'error');
    retry.hidden = true;
    return;
  }
  const message = error instanceof ApiError ? error.message : 'Utilities received an unexpected response. Try refreshing.';
  showNotice(accountId ? `${accountLabel(accountId)} · ${message}` : message, 'error');
  retry.hidden = false;
}

function showNotice(message, kind = 'status') {
  errorNotice.textContent = kind === 'error' ? message : '';
  setNotice(notice, kind === 'error' ? '' : message);
}

function importStatus() {
  if (!summary?.import_only_accounts || summary.import_only_accounts !== summary.accounts) return null;
  return summary.last_imported_at ? `Last imported ${timestamp(summary.last_imported_at)}` : 'Imported records';
}

function accountWarnings() {
  const warnings = [];
  for (const account of accounts.filter((item) => item.source.kind === 'live')) {
    const job = syncJobs.find((item) => item.account_id === account.id);
    if (job?.state === 'running') continue;
    const manual = summary?.stale_manual_accounts?.find((item) => item.account_id === account.id);
    const automatic = summary?.stale_automatic_accounts?.find((item) => item.account_id === account.id);
    const gaps = (summary?.coverage ?? []).filter((item) => item.account_id === account.id
      && ['partial', 'unavailable', 'not_configured'].includes(item.state) && item.reason !== 'document_import');
    const credentialsMissing = gaps.some((item) => item.state === 'not_configured');
    const messages = [];
    if (job && ['failed', 'interrupted', 'partial'].includes(job.state)) {
      if (job.state !== 'partial' || !credentialsMissing) messages.push(job.state === 'partial' ? 'The latest sync finished with coverage gaps.' : `${label(job.state)}.`);
      if (job.error) messages.push(reasonLabels[job.error] ?? 'Check this account’s provider coverage and configuration.');
    }
    for (const gap of gaps) {
      if (gap.reason === 'not_synced' && (!job || manual)) continue;
      const reason = reasonLabels[gap.reason] ?? `${label(gap.capability)} coverage needs attention.`;
      if (!messages.includes(reason)) messages.push(reason);
    }
    if (manual) messages.push(manual.last_synced_at
      ? `Last successful sync ${timestamp(manual.last_synced_at)}. Saved data may be out of date.`
      : 'No successful sync yet.');
    if (automatic) messages.push(automatic.last_data_at
      ? `Latest provider data ${timestamp(automatic.last_data_at)}. Newer data has not been reported.`
      : 'No provider data reported yet.');
    if (!job && !manual && !automatic) messages.push('Awaiting the first provider sync.');
    if (messages.length) warnings.push({ accountId: account.id, description: messages.join(' ') });
  }
  return warnings;
}

function updateFreshness() {
  const value = byId('freshness-badge');
  const running = syncJobs.filter((job) => job.state === 'running');
  const imported = importStatus();
  if (imported) {
    value.replaceChildren(createStatusBadge('Imported records'));
    shell.setStatus(imported);
    return;
  }
  value.replaceChildren(...running.map((job) => createStatusBadge(runningSyncDescription(job), 'info')));
  if (view === 'settings') updateAccountNotes(content);
  shell.setStatus(running.length ? running.map(runningSyncDescription).join(' ')
    : summary?.last_synced_at ? `Most recent sync ${timestamp(summary.last_synced_at)}` : 'Connected to Utilities');
}

function markConnectionLost() {
  const value = byId('freshness-badge');
  value.replaceChildren(createStatusBadge('Connection lost', 'warning'));
  shell.setStatus('App connection lost · showing saved data');
}

async function load() {
  insights.reset();
  loadController?.abort();
  loadController = new AbortController();
  const controller = loadController;
  refresh.disabled = true;
  retry.hidden = true;
  showNotice(ready ? 'Refreshing local data…' : 'Connecting to Utilities…');
  try {
    if (view === 'paper-bills') {
      const system = await api('v1/system', { signal: controller.signal });
      if (controller.signal.aborted) return;
      paperReady = true;
      sessionExpired = false;
      signInAgain.hidden = true;
      shell.setVersion(system.version ?? '');
      if (!ready) {
        byId('freshness-badge').replaceChildren(createStatusBadge('Connected'));
        shell.setStatus('Connected to Utilities');
      }
      showNotice('');
      await renderView();
      content.querySelector('utilities-mail-review')?.retry?.();
      return;
    }
    const [system, nextHealth, nextSummary, nextAccounts, nextProviders, nextConnections, nextJobs] = await Promise.all([
      api('v1/system', { signal: controller.signal }), api('health', { signal: controller.signal }),
      api('v1/summary', { signal: controller.signal }),
      allBindings('v1/accounts', controller.signal), allBindings('v1/providers', controller.signal),
      allBindings('v1/connections', controller.signal),
      api('v1/sync', { signal: controller.signal }),
    ]);
    if (controller.signal.aborted) return;
    accounts = nextAccounts;
    providers = nextProviders;
    connections = nextConnections;
    summary = nextSummary;
    health = nextHealth;
    syncJobs = nextJobs;
    sessionExpired = false;
    updateSyncView?.();
    if (!Array.isArray(summary.coverage) || !Array.isArray(health.coverage)) throw new ApiError(502);
    ready = true;
    paperReady = true;
    signInAgain.hidden = true;
    shell.setVersion(system.version ?? '');
    updateFreshness();
    showNotice('');
    await renderView();
    await navigation.restore();
    content.querySelector('utilities-mail-review')?.retry?.();
    pollSync();
  } catch (error) {
    if (controller.signal.aborted) return;
    const denied = error instanceof ApiError && [401, 403].includes(error.status);
    if (denied) paperReady = false;
    if (ready && !denied) markConnectionLost();
    showError(error);
    if (!ready || (view === 'paper-bills' && denied)) content.replaceChildren(empty('Utilities is not available', 'Check the app connection, then try again. Provider data has not been changed.'));
  } finally {
    if (loadController === controller) {
      loadController = null;
      refresh.disabled = false;
      if (!ready) content.setAttribute('aria-busy', 'false');
    }
  }
}

function empty(title, description) {
  const section = node('section', undefined, 'empty');
  section.append(node('h2', title), node('p', description));
  return section;
}
function panel(title, action) {
  const section = node('section', undefined, 'panel');
  const heading = node('div', undefined, 'section-heading');
  heading.append(node('h2', title));
  if (action) {
    const button = node('button', action[0], 'text-action');
    button.type = 'button';
    button.addEventListener('click', () => navigate(action[1]));
    heading.append(button);
  }
  section.append(heading);
  return section;
}
function table(headers, caption, className = '') {
  const wrapper = node('div', undefined, 'table-scroll');
  wrapper.tabIndex = 0;
  wrapper.setAttribute('role', 'region');
  wrapper.setAttribute('aria-label', caption);
  const value = node('table', undefined, className);
  const title = node('caption', caption, 'screen-reader-only');
  const head = node('thead');
  const row = node('tr');
  for (const heading of headers) {
    const cell = node('th', heading.text ?? heading, heading.numeric ? 'numeric' : undefined);
    cell.scope = 'col';
    row.append(cell);
  }
  head.append(row);
  const body = node('tbody');
  value.append(title, head, body);
  wrapper.append(value);
  return { wrapper, body };
}
function cell(text, numeric = false, heading) {
  const value = node('td', numeric ? undefined : text, numeric ? 'numeric' : undefined);
  if (numeric && text !== undefined) value.append(node('span', text, 'numeric-value'));
  if (heading) value.dataset.label = heading;
  return value;
}

function coveragePanel(items) {
  const section = panel('Data coverage');
  section.classList.add('coverage-panel');
  const note = node('p', 'Available means the provider returned the requested data, not that all history is present. Missing coverage is never treated as a zero balance or a completed pickup.', 'coverage-note');
  section.append(note);
  const irrelevant = new Set(['provider_not_supported', 'no_documented_payment_history', 'not_a_collection_provider']);
  const relevant = items.filter((item) => item.state !== 'unsupported' || !irrelevant.has(item.reason));
  if (!relevant.length) {
    section.append(node('p', 'No provider coverage has been checked yet. Configure an account and run a sync to establish what is available.', 'panel-empty'));
    return section;
  }
  const { wrapper, body } = table(['Account', 'Data', 'Coverage', 'Range checked', 'Checked'], 'Provider coverage by account and data type', 'coverage-table');
  for (const item of relevant) {
    const row = node('tr');
    const status = cell();
    if (item.reason === 'not_synced') {
      status.append(badge('awaiting', 'Awaiting first sync'));
    } else {
      status.append(badge(item.state, item.reason === 'document_import' ? 'Imported documents' : label(item.state)));
      if (item.reason) status.append(node('small', reasonLabels[item.reason] ?? 'The provider reported a coverage limitation. Check provider configuration and try syncing again.'));
    }
    row.append(accountCell(item.account_id), cell(label(item.capability)), status,
      cell(item.from && item.to ? `${timestamp(item.from)} to ${timestamp(item.to)} (end exclusive)` : 'Not reported'), cell(timestamp(item.checked_at)));
    body.append(row);
  }
  section.append(wrapper);
  return section;
}

async function renderView() {
  const current = ++generation;
  viewController?.abort();
  viewController = new AbortController();
  const controller = viewController;
  const trash = document.querySelector('[data-view="collections"]');
  const hasCollections = accountsFor('collections').length > 0;
  trash.hidden = !hasCollections;
  if (ready && view === 'collections' && !hasCollections) {
    return navigation.go(home, { replace: true });
  }
  for (const link of document.querySelectorAll('[data-view]')) {
    if (link.dataset.view === view) link.setAttribute('aria-current', 'page');
    else link.removeAttribute('aria-current');
  }
  revealCurrentView(viewSwitch);
  byId('page-title').textContent = views[view][0];
  byId('page-title').classList.toggle('kit-visually-hidden', embedded && ['overview', 'usage', 'bills'].includes(view));
  byId('page-description').textContent = views[view][1];
  document.title = `${views[view][0]} · Utilities`;
  if (view === 'paper-bills' ? !paperReady : !ready) return;
  content.setAttribute('aria-busy', 'true');
  retry.hidden = true;
  showNotice('');
  try {
    if (view === 'overview') await renderOverview(controller.signal, current);
    else if (view === 'paper-bills') await renderPaperBills(controller.signal);
    else if (view === 'insights') {
      const bills = await allBindings('v1/bills', controller.signal, { from: dateOffset(-365), to: dateOffset(0) });
      if (current === generation) await insights.render(content, bills, controller.signal);
    }
    else if (view === 'settings') renderSettings();
    else if (view === 'usage') await renderUsage(controller.signal, current);
    else await renderList(view, controller.signal, current);
  } catch (error) {
    if (current === generation) showError(error);
  } finally {
    if (current === generation) content.setAttribute('aria-busy', 'false');
  }
}

async function renderPaperBills(signal) {
  const host = homeAssistantReviewHost();
  if (!host) {
    content.replaceChildren(empty('Paper bills unavailable', 'Open Utilities from the Home Assistant sidebar to review paper bills.'));
    return;
  }
  let panel = content.querySelector('utilities-mail-review');
  if (!panel) {
    content.replaceChildren();
    await import('/utilities-review-assets/mail-review.js');
    if (signal.aborted) return;
    panel = document.createElement('utilities-mail-review');
    const route = path => ({ view: 'paper-bills', paperPath: path || undefined });
    panel.navigation = {
      url: path => navigation.url(route(path)).href,
      go: path => navigation.go(route(path)),
      isPlainClick: isPlainNavigationClick,
    };
    panel.hass = host;
    content.replaceChildren(panel);
  }
  panel.route = { path: activeRoute.paperPath ?? '' };
}

const metrics = node('section', undefined, 'metrics kit-inline-metrics');
metrics.setAttribute('aria-label', 'Saved utility data');
const overviewMetrics = createMetricGroup(metrics);

async function renderOverview(signal, current) {
  if (!accounts.length) {
    const setup = empty('Connect your first utility', 'Add your utility connection to see bills and usage here.');
    setup.append(connectionManager.startAction());
    content.replaceChildren(setup, connectionManager.section({ showStart: false }));
    return;
  }
  const hasCollections = accountsFor('collections').length > 0;
  const upcoming = new URLSearchParams({ from: dateOffset(0), to: dateOffset(30), limit: '5' });
  const [balances, collections, bills] = await Promise.all([
    allBindings('v1/balances', signal, { limit: '200' }),
    hasCollections ? api(`v1/collections?${upcoming}`, { signal }).then(requirePage) : null,
    summary.bills ? allBindings('v1/bills', signal, { from: dateOffset(-365), to: dateOffset(0) }) : [],
  ]);
  if (current !== generation) return;
  const fragment = document.createDocumentFragment();
  const vendors = importedVendors();
  const values = [
    { id: 'utilities', label: vendors.size ? 'Utilities' : 'Utility accounts', value: count(new Set(accounts.map(companyKey)).size) },
    { id: 'bills', label: 'Saved bills', value: count(summary.bills) },
  ];
  if (hasCollections) values.push({ id: 'collections', label: 'Saved trash collections', value: count(summary.collections) });
  values.push({ id: 'usage', label: 'Usage intervals', value: count(summary.usage_intervals) });
  overviewMetrics.update(values);
  const imported = importStatus();
  const warnings = accountWarnings();
  const freshness = node('section', undefined, `freshness${warnings.length ? ' attention' : ''}`);
  freshness.setAttribute('aria-label', 'Account freshness');
  if (imported) freshness.append(node('strong', imported));
  else {
    const freshnessText = node('div', undefined, 'freshness-accounts');
    for (const warning of warnings) {
      const item = node('div');
      item.append(node('strong', accountLabel(warning.accountId)), node('p', warning.description));
      freshnessText.append(item);
    }
    if (!warnings.length) freshnessText.append(node('strong', summary.last_synced_at ? `Most recent sync ${timestamp(summary.last_synced_at)}` : 'Connected to Utilities'));
    const syncLink = node('button', 'Sync settings', 'text-action');
    syncLink.type = 'button';
    syncLink.addEventListener('click', () => navigate('settings'));
    freshness.append(freshnessText, syncLink);
  }
  if (warnings.length) fragment.append(freshness);
  const columns = node('div', undefined, 'two-column');
  const balancePanel = panel('Reported balances', ['View bills', 'bills']);
  // The balance feed starts with the oldest observations. Never present its
  // first page as current or fold different accounts into a single amount.
  const latest = new Map();
  for (const balance of balances) {
    const key = JSON.stringify([balance.account_id, balance.amount.currency]);
    if (!latest.has(key) || Date.parse(balance.as_of) > Date.parse(latest.get(key).as_of)) latest.set(key, balance);
  }
  if (!latest.size) {
    const bill = bills[0];
    if (bill) {
      const heading = balancePanel.querySelector('.section-heading');
      if (!warnings.length) {
        heading.querySelector('button').remove();
        heading.classList.add('kit-visually-hidden');
      }
      const statement = node('a', undefined, 'statement');
      statement.href = navigation.url({ view, id: bill.id });
      statement.addEventListener('click', (event) => {
        if (!isPlainNavigationClick(event)) return;
        event.preventDefault();
        navigation.go({ view, id: bill.id }, { opener: statement });
      });
      const value = bill.new_charges ?? bill.total;
      statement.append(node('span', `${bill.new_charges ? 'New charges' : 'Statement'} · ${calendarDate(bill.issued_on)}`),
        node('strong', money(value), 'kit-reading'), node('span', accountName(bill.account_id), 'muted'));
      const note = node('p', 'Current balance not reported', 'section-note');
      if (warnings.length) balancePanel.append(note, statement);
      else balancePanel.append(statement, note);
    } else balancePanel.append(node('p', 'No balances reported. This does not mean nothing is owed.', 'panel-empty'));
  } else {
    const list = node('ul', undefined, 'record-list kit-ledger');
    list.classList.toggle('single-balance', latest.size === 1);
    for (const balance of latest.values()) {
      const item = node('li', undefined, 'kit-ledger-row');
      const description = node('div');
      description.append(node('strong', accountName(balance.account_id)), node('p', `As of ${timestamp(balance.as_of)}`));
      item.append(description, node('strong', money(balance.amount), latest.size === 1 ? 'kit-reading' : 'amount kit-ledger-value'));
      list.append(item);
    }
    balancePanel.append(list, node('p', 'A missing account balance is not confirmation that nothing is owed.', 'section-note'));
  }
  columns.append(balancePanel);
  if (summary.usage_intervals) columns.append(dailyChart(signal));
  fragment.append(columns);
  if (collections) {
    const collectionPanel = panel('Next 30 days', ['All trash collections', 'collections']);
    if (!collections.items.length) collectionPanel.append(node('p', 'No collections reported for the next 30 days.', 'panel-empty'));
    else {
      const list = node('ul', undefined, 'record-list kit-ledger');
      for (const collection of collections.items) {
        const item = node('li', undefined, 'kit-ledger-row');
        const description = node('div');
        description.append(node('strong', serviceName(collection.service_id)), node('p', calendarDate(collection.scheduled_date)));
        item.append(description, badge(collection.status));
        list.append(item);
      }
      collectionPanel.append(list);
      if (collections.next_page) collectionPanel.append(node('p', 'Showing the first 5 collections. Open All trash collections for the full paginated schedule.', 'section-note'));
    }
    fragment.append(collectionPanel);
  }
  const review = insights.summary(bills, signal);
  if (review) fragment.append(review);
  const cost = billingTrend(bills);
  if (cost) fragment.append(cost);
  const reportedUsage = reportedUsageTrend(bills);
  if (reportedUsage) fragment.append(reportedUsage);
  if (!warnings.length) fragment.append(freshness);
  fragment.append(metrics);
  content.replaceChildren(fragment);
}

function billingTrend(bills) {
  const currencies = new Map();
  for (const { issued_on, new_charges } of bills) {
    if (!new_charges) continue;
    const { currency, minor_units } = new_charges;
    if (!currencies.has(currency)) currencies.set(currency, new Map());
    const months = currencies.get(currency);
    const month = issued_on.slice(0, 7);
    months.set(month, (months.get(month) ?? 0) + minor_units);
  }
  if (!currencies.size) return null;

  const section = panel('Monthly utility charges', ['View bills', 'bills']);
  section.classList.add('billing-trend');
  const body = node('div', undefined, 'panel-body');
  body.append(node('p', 'New charges shown on saved bills issued in the past year.', 'muted'));
  for (const [currency, months] of currencies) {
    if (currencies.size > 1) body.append(node('h3', currency));
    body.append(monthlyHistory(months, (minor_units) => money({ currency, minor_units })));
  }
  section.append(body);
  return section;
}

function monthlyHistory(months, formatAmount) {
  const dateFormat = new Intl.DateTimeFormat(undefined, { month: 'short', year: 'numeric', timeZone: 'UTC' });
  const rows = node('ul');
  const scale = Math.max(...Array.from(months.values(), (value) => Math.abs(Number(value)))) || 1;
  for (const [month, amount] of Array.from(months).sort(([a], [b]) => a.localeCompare(b))) {
    const row = node('li');
    const track = node('div', undefined, 'billing-track');
    const bar = node('div', undefined, Number(amount) < 0 ? 'billing-bar credit' : 'billing-bar');
    bar.style.width = `${Math.abs(Number(amount)) / scale * 100}%`;
    track.setAttribute('aria-hidden', 'true');
    track.append(bar);
    row.append(node('span', dateFormat.format(new Date(`${month}-01T00:00:00Z`))), track,
      node('strong', formatAmount(amount)));
    rows.append(row);
  }
  return rows;
}

function addReportedQuantities(total, value) {
  // Reported quantities are nonnegative decimal strings. Preserve their precision in the displayed total.
  const parts = [total, value].map((item) => item.split('.'));
  const places = Math.max(...parts.map(([, fraction = '']) => fraction.length));
  const [left, right] = parts.map(([whole, fraction = '']) => BigInt(whole + fraction.padEnd(places, '0')));
  const digits = (left + right).toString().padStart(places + 1, '0');
  if (!places) return digits;
  const fraction = digits.slice(-places).replace(/0+$/, '');
  const whole = digits.slice(0, -places);
  return fraction ? `${whole}.${fraction}` : whole;
}

// The saved interval filters use UTC dates. A gap, overlap or interval
// spanning midnight makes a daily quantity unknowable, not zero.
function dailyReadings(items, from, to) {
  const meters = new Map();
  for (const item of items) {
    const key = JSON.stringify([item.account_id, item.service_id, item.unit]);
    if (!meters.has(key)) meters.set(key, { ...item, readings: [] });
    meters.get(key).readings.push(item);
  }
  for (const meter of meters.values()) {
    meter.readings.sort((a, b) => Date.parse(a.start) - Date.parse(b.start));
    meter.days = [];
    for (let day = from; day <= to; day = shift(day, 1)) {
      const start = Date.parse(day);
      const end = start + 86400000;
      const readings = meter.readings.filter(item => Date.parse(item.start) < end && Date.parse(item.end) > start);
      let boundary = start;
      let total = '0';
      for (const item of readings) {
        if (Date.parse(item.start) !== boundary || Date.parse(item.end) > end) {
          total = null;
          break;
        }
        boundary = Date.parse(item.end);
        total = addReportedQuantities(total, item.quantity);
      }
      meter.days.push({ day, value: boundary === end ? total : null, present: readings.length > 0 });
    }
  }
  return [...meters.values()].filter(meter => meter.days.some(day => day.present));
}

function dailyChart(signal, filters) {
  const section = panel('Daily use', filters ? null : ['View usage', 'usage']);
  section.classList.add('daily');
  const body = node('div', 'Reading saved intervals…', 'daily-body muted');
  section.append(body);
  const today = new Date().toISOString().slice(0, 10);
  const to = !filters || (filters.to === today && filters.from !== today) ? shift(today, -1) : filters.to;
  const from = filters?.from > shift(to, -6) ? filters.from : shift(to, -6);
  const query = { limit: '200', from: shift(from, -1), to };
  if (filters?.account) query.account = filters.account;
  if (filters?.service) query.service = filters.service;
  // Load independently: the intervals table is paginated and a failure here
  // must not hide saved bills, balance warnings or individual readings.
  allBindings('v1/usage', signal, query).then(items => {
    if (signal.aborted) return;
    const meters = dailyReadings(items, from, to);
    if (!meters.length) {
      body.textContent = `No readings for ${calendarDate(from)} – ${calendarDate(to)} (UTC).`;
      return;
    }
    const name = meter => `${accountName(meter.account_id)} · ${serviceName(meter.service_id)}`;
    if (meters.length > 1) {
      const select = node('select');
      select.setAttribute('aria-label', 'Chart meter');
      meters.forEach((meter, index) => select.append(new Option(`${name(meter)} · ${meter.service_id} · ${meter.unit}`, String(index))));
      select.addEventListener('change', () => draw(meters[select.selectedIndex]));
      section.insertBefore(select, body);
    }
    const lead = node('div', undefined, 'kit-lead');
    const chart = node('details', undefined, 'kit-disclosure');
    const plot = node('div');
    chart.append(node('summary', 'Daily readings'), plot);
    body.classList.add('kit-overview');
    body.replaceChildren(lead, chart);
    adaptDisclosure(chart);
    function draw(meter) {
      const factor = meter.unit === 'Wh' ? 1000 : 1;
      const unit = ['Wh', 'KWh'].includes(meter.unit) ? 'kWh' : meter.unit;
      const format = value => (Number(value) / factor).toLocaleString(undefined, { maximumSignificantDigits: 8 });
      const days = meter.days;
      const complete = days.filter(entry => entry.value !== null);
      const range = `${calendarDate(from)} – ${calendarDate(to)} · UTC`;
      lead.replaceChildren();
      if (meters.length === 1) lead.append(node('span', name(meter)));
      const readout = node('div', undefined, 'daily-selection');
      readout.setAttribute('role', 'status');
      readout.setAttribute('aria-atomic', 'true');
      const reading = node('strong');
      const subtitle = node('span', range);
      readout.append(reading, subtitle);
      lead.append(readout);
      if (complete.length === days.length) {
        const total = complete.reduce((sum, entry) => addReportedQuantities(sum, entry.value), '0');
        reading.textContent = `${format(total)} ${unit}`;
      } else {
        reading.textContent = `${complete.length} of ${days.length} complete days · ${unit}`;
      }
      const summaryText = reading.textContent;
      reading.classList.toggle('kit-reading', complete.length === days.length);
      const bars = node('ol', undefined, 'daily-bars');
      bars.setAttribute('aria-label', 'Daily readings in UTC');
      const controls = [];
      function selectDay(index) {
        const day = days[index];
        const reset = controls[index].getAttribute('aria-pressed') === 'true';
        controls.forEach((control, i) => control.setAttribute('aria-pressed', String(i === index && !reset)));
        reading.textContent = reset ? summaryText : day.value === null ? 'Incomplete day' : `${format(day.value)} ${unit}`;
        reading.classList.toggle('kit-reading', reset ? complete.length === days.length : day.value !== null);
        subtitle.textContent = reset ? range : `${calendarDate(day.day)} · UTC`;
      }
      const peak = Math.max(0, ...complete.map(entry => Number(entry.value)));
      for (const { day, value } of days) {
        const bar = node('li');
        const date = new Date(day).toLocaleDateString(undefined, { weekday: 'short', timeZone: 'UTC' });
        const text = value === null ? 'Incomplete' : `${format(value)} ${unit}`;
        bar.title = `${calendarDate(day)}: ${text}`;
        const column = node('button');
        column.type = 'button';
        column.setAttribute('aria-label', bar.title);
        column.setAttribute('aria-pressed', 'false');
        const index = controls.length;
        controls.push(column);
        column.addEventListener('click', () => selectDay(index));
        column.addEventListener('keydown', event => {
          if (!['ArrowLeft', 'ArrowRight'].includes(event.key)) return;
          const next = index + (event.key === 'ArrowRight' ? 1 : -1);
          event.preventDefault();
          if (!controls[next]) return;
          controls[next].focus({ preventScroll: true });
          controls[next].scrollIntoView({ block: 'nearest', inline: 'nearest' });
          if (controls[next].getAttribute('aria-pressed') !== 'true') selectDay(next);
        });
        const fill = node('span');
        if (value !== null) {
          fill.style.height = `${100 * Number(value) / (peak || 1)}px`;
          if (Number(value) === peak) fill.className = 'peak';
        }
        const amount = node('span', value === null ? '–' : (Number(value) / factor).toLocaleString(undefined, { maximumSignificantDigits: 3, notation: 'compact' }));
        column.append(amount, fill, node('span', date));
        bar.append(column);
        bars.append(bar);
      }
      chart.hidden = complete.length === 0;
      plot.replaceChildren(bars);
      if (complete.length !== days.length) lead.append(node('span', 'Missing or overlapping readings. Incomplete days have no total.'));
      else if (filters && days.length > 1) {
        const high = complete.find(entry => Number(entry.value) === peak);
        lead.append(node('span', `Highest: ${format(peak)} ${unit} on ${calendarDate(high.day)}`));
      }
    }
    draw(meters[0]);
  }).catch(error => {
    if (signal.aborted) return;
    body.textContent = 'Could not load daily use. Refresh to try again.';
    if (error instanceof ApiError && error.status === 401) showError(error);
  });
  return section;
}

function reportedUsageTrend(bills) {
  const groups = new Map();
  for (const { issued_on, reported_quantities = [] } of bills) {
    for (const { kind, quantity: { value, unit } } of reported_quantities) {
      if (!Object.hasOwn(reportedQuantityNames, kind)) continue;
      const key = `${kind}:${unit}`;
      if (!groups.has(key)) groups.set(key, { kind, unit, months: new Map() });
      const { months } = groups.get(key);
      const month = issued_on.slice(0, 7);
      months.set(month, addReportedQuantities(months.get(month) ?? '0', value));
    }
  }
  if (!groups.size) return null;

  const section = panel('Water and propane history');
  section.classList.add('billing-trend');
  const body = node('div', undefined, 'panel-body');
  body.append(node('p', 'Quantities from saved bills issued in the past year, grouped by bill issue month.', 'muted'));
  for (const { kind, unit, months } of groups.values()) {
    body.append(node('h3', `${reportedQuantityNames[kind]} · ${billingUnits[unit] ?? label(unit)}`),
      monthlyHistory(months, (value) => quantity({ value, unit })));
  }
  section.append(body);
  return section;
}

async function renderUsage(signal, current) {
  if (!accounts.some((account) => account.services.some((service) => ['water', 'propane'].includes(service.kind)))) {
    await renderList('usage', signal, current);
    return;
  }
  const billed = panel('Billed usage');
  billed.classList.add('usage-panel');
  billed.setAttribute('aria-label', 'Billed usage');
  const reported = node('div');
  reported.append(node('p', 'Loading billed quantities…', 'panel-empty'));
  billed.append(reported);
  const intervals = panel('Meter intervals');
  intervals.setAttribute('aria-label', 'Meter intervals');
  const intervalResults = node('div', undefined, 'panel-body');
  intervals.append(intervalResults);
  content.replaceChildren(intervals, billed);
  const history = async () => {
    try {
      const bills = await allBindings('v1/bills', signal, { from: dateOffset(-365), to: dateOffset(0) });
      if (current !== generation) return;
      const { wrapper, body } = table([
        'Billing period', 'Utility and service', { text: 'Quantity', numeric: true }, 'Bill',
      ], 'Billed usage from saved bills', 'billed-usage-table responsive-table');
      const records = bills.flatMap((bill) => (bill.reported_quantities ?? [])
        .filter((item) => Object.hasOwn(reportedQuantityNames, item.kind))
        .map((item) => ({ bill, item })));
      let page = 0;
      const limit = 10;
      const pagination = node('div', undefined, 'list-meta billed-pagination');
      const previous = node('button', 'Previous', 'quiet');
      const next = node('button', 'Next', 'quiet');
      previous.type = next.type = 'button';
      previous.setAttribute('aria-label', 'Previous billed usage');
      next.setAttribute('aria-label', 'Next billed usage');
      const range = node('span');
      range.setAttribute('role', 'status');
      pagination.append(previous, range, next);
      billed.tabIndex = -1;
      function renderPage() {
        body.replaceChildren();
        const start = page * limit;
        for (const { bill, item } of records.slice(start, start + limit)) {
          const row = node('tr');
          const service = accountCell(bill.account_id);
          service.append(node('small', serviceName(item.service_id)));
          const source = cell();
          const open = node('button', 'View bill and documents', 'record-button');
          open.type = 'button';
          open.setAttribute('aria-label', `View ${accountName(bill.account_id)} bill and documents issued ${calendarDate(bill.issued_on)}`);
          open.addEventListener('click', () => openBill(bill.id));
          source.append(open, node('small', `Issued ${calendarDate(bill.issued_on)}`));
          const period = bill.period_from && bill.period_to
            ? `${calendarDate(bill.period_from)} – ${calendarDate(bill.period_to)}` : 'Date unavailable';
          row.append(cell(period, false, 'Billing period'), service, cell(quantity(item.quantity), true, 'Quantity'), source);
          body.append(row);
        }
        previous.disabled = page === 0;
        next.disabled = start + limit >= records.length;
        range.textContent = `${start + 1}–${Math.min(start + limit, records.length)} of ${count(records.length)}`;
      }
      function turnPage(delta) {
        if (signal.aborted || current !== generation) return;
        page += delta;
        renderPage();
        // Keep keyboard readers at the start of the new records, not below them.
        billed.focus({ preventScroll: true });
        billed.scrollIntoView({ block: 'start' });
      }
      previous.addEventListener('click', () => turnPage(-1));
      next.addEventListener('click', () => turnPage(1));
      if (records.length) {
        renderPage();
        reported.replaceChildren(wrapper);
        if (records.length > limit) reported.append(pagination);
      } else reported.replaceChildren(empty('No billed usage reported', 'Saved bills issued in the past year have no reported water use or propane deliveries.'));
      reported.append(node('p', 'Quantities from bills issued in the past year. Open a bill for its original documents.', 'section-note'));
    } catch (error) {
      if (current === generation && error.name !== 'AbortError') {
        reported.replaceChildren(empty('Could not load billed usage', 'Refresh to try reading saved bills again.'));
      }
      throw error;
    }
  };
  await Promise.all([history(), renderList('usage', signal, current, intervalResults)]);
}

function initialFilters(type) {
  return { account: '', service: '', from: dateOffset(type === 'bills' ? -365 : type === 'collections' ? -30 : -7), to: dateOffset(type === 'collections' ? 30 : 0) };
}
function listStateFor(type) {
  if (!listState.has(type)) listState.set(type, { filters: initialFilters(type), items: [], next: null });
  return listState.get(type);
}
function selectField(title, name, options, value = '', required = false) {
  const field = node('div', undefined, 'form-field');
  const caption = node('label', title);
  const select = node('select');
  select.id = `utility-${name}`;
  caption.htmlFor = select.id;
  select.name = name;
  select.required = required;
  for (const [id, text] of options) {
    const option = node('option', text);
    option.value = id;
    select.append(option);
  }
  select.value = value;
  field.append(caption, select);
  return { field, select };
}
function dateField(title, name, value, prefix = 'utility') {
  const field = node('label', title, 'form-field');
  const input = node('input');
  input.id = `${prefix}-${name}`;
  field.htmlFor = input.id;
  input.type = 'date'; input.name = name; input.value = value; input.required = true;
  field.append(input);
  return { field, input };
}
function setDateValidity(from, to) {
  to.setCustomValidity(from.value && to.value && from.value > to.value ? 'End date must be on or after start date.' : '');
}

const phoneFilters = window.matchMedia('(max-width: 600px)');

function filterForm(type, state, signal, onSubmit) {
  const form = node('form', undefined, 'toolbar');
  form.id = `filters-${type}`;
  form.setAttribute('aria-label', `Filter ${type}`);
  const matchingAccounts = accountsFor(type);
  const vendors = type === 'bills' ? importedVendors(matchingAccounts) : new Map();
  let selected = state.filters.import_provider ? importProviderPrefix + state.filters.import_provider : state.filters.account;
  const options = [
    ['', 'All accounts'],
    ...matchingAccounts.filter((item) => type !== 'bills' || item.source.kind === 'live').map((item) => [item.id, accountName(item.id)]),
    ...Array.from(vendors.keys(), (id) => [importProviderPrefix + id, providerName(id)]),
  ];
  if (!options.some(([id]) => id === selected)) {
    selected = '';
    state.filters.account = '';
    delete state.filters.import_provider;
  }
  const account = selectField(vendors.size ? 'Account or vendor' : 'Account', 'account', options, selected);
  form.append(account.field);
  let service = null;
  if (type !== 'bills') {
    const options = serviceOptions(state.filters.account, type);
    if (!options.some(([id]) => id === state.filters.service)) state.filters.service = '';
    service = selectField('Service', 'service', options, state.filters.service);
    form.append(service.field);
  }
  const from = dateField('From', 'from', state.filters.from);
  const to = dateField('To', 'to', state.filters.to);
  const apply = node('button', 'Apply filters');
  apply.type = 'submit';
  form.append(from.field, to.field, apply);
  const disclosure = node('button', undefined, 'filter-disclosure quiet');
  disclosure.type = 'button';
  disclosure.setAttribute('aria-controls', form.id);
  const selection = [account.select.selectedOptions[0].textContent];
  if (service) selection.push(service.select.selectedOptions[0].textContent);
  selection.push(`${calendarDate(from.input.value)} – ${calendarDate(to.input.value)}`);
  disclosure.append(node('strong', 'Filters'), node('span', selection.join(' · '), 'muted'));
  function layout() {
    const ownsFocus = disclosure === document.activeElement;
    if (phoneFilters.matches && form.contains(document.activeElement)) state.filtersOpen = true;
    const expanded = !phoneFilters.matches || Boolean(state.filtersOpen);
    disclosure.hidden = !phoneFilters.matches;
    disclosure.setAttribute('aria-expanded', String(expanded));
    form.hidden = !expanded;
    if (ownsFocus && disclosure.hidden) account.select.focus({ preventScroll: true });
  }
  disclosure.addEventListener('click', () => {
    state.filtersOpen = !state.filtersOpen;
    layout();
  });
  phoneFilters.addEventListener('change', layout, { signal });
  layout();
  from.input.addEventListener('input', () => setDateValidity(from.input, to.input));
  to.input.addEventListener('input', () => setDateValidity(from.input, to.input));
  account.select.addEventListener('change', () => {
    if (!service) return;
    const previous = service.select.value;
    service.select.replaceChildren(...serviceOptions(account.select.value, type).map(([id, text]) => {
      const option = node('option', text); option.value = id; return option;
    }));
    service.select.value = serviceOptions(account.select.value, type).some(([id]) => id === previous) ? previous : '';
  });
  form.addEventListener('submit', (event) => {
    event.preventDefault();
    setDateValidity(from.input, to.input);
    if (!form.reportValidity()) return;
    const selected = account.select.value;
    const vendor = type === 'bills' && selected.startsWith(importProviderPrefix);
    state.filters = {
      account: vendor ? '' : selected,
      ...(vendor ? { import_provider: selected.slice(importProviderPrefix.length) } : {}),
      service: service?.select.value ?? '', from: from.input.value, to: to.input.value,
    };
    state.filtersOpen = false;
    onSubmit();
  });
  const filter = document.createDocumentFragment();
  filter.append(disclosure, form);
  return filter;
}
function serviceOptions(account, capability) {
  return [['', 'All services'], ...accountsFor(capability).filter((item) => !account || item.id === account)
    .flatMap((item) => item.services.map((service) => [service.id, `${label(service.kind)} · ${accountName(item.id)}`]))];
}

async function renderList(type, signal, current, target = content) {
  const state = listStateFor(type);
  const filter = filterForm(type, state, signal, async () => {
    await renderView();
    if (view === type && document.activeElement === document.body) {
      const target = phoneFilters.matches ? '.filter-disclosure' : '.toolbar button[type="submit"]';
      content.querySelector(target)?.focus({ preventScroll: true });
    }
  });
  const results = node('section');
  results.setAttribute('aria-label', `${label(type)} results`);
  results.append(node('p', 'Loading saved records…', 'muted'));
  target.replaceChildren(filter, results);
  if (type === 'usage' && summary.usage_intervals) results.before(dailyChart(signal, state.filters));
  async function page(append) {
    const query = new URLSearchParams({ limit: '25' });
    for (const [key, value] of Object.entries(state.filters)) if (value) query.set(key, value);
    if (append && state.next) query.set('page', state.next);
    const response = requirePage(await api(`v1/${type}?${query}`, { signal }));
    if (current !== generation) return;
    state.items = append ? [...state.items, ...response.items] : response.items;
    state.next = response.next_page;
    draw();
  }
  function draw() {
    results.replaceChildren();
    if (!state.items.length) results.append(empty(`No ${type === 'usage' ? 'meter intervals' : type} reported`, 'No saved records match these filters.'));
    else results.append(recordTable(type, state.items));
    const meta = node('div', undefined, 'list-meta');
    const amount = node('p', `${count(state.items.length)} ${state.items.length === 1 ? 'record' : 'records'} shown${state.next ? ' · more available' : ' · end of saved results'}`);
    amount.setAttribute('role', 'status');
    amount.tabIndex = -1;
    meta.append(amount);
    if (state.next) {
      const more = node('button', 'Load more', 'quiet');
      more.type = 'button';
      more.addEventListener('click', async () => {
        more.disabled = true; more.textContent = 'Loading…';
        retry.hidden = true; showNotice('');
        try {
          await page(true);
          if (current === generation) (results.querySelector('.list-meta button') ?? results.querySelector('.list-meta [role="status"]'))?.focus();
        } catch (error) {
          if (current === generation) {
            showError(error); more.disabled = false; more.textContent = 'Load more';
          }
        }
      });
      meta.append(more);
    }
    results.append(meta);
  }
  try { await page(false); }
  catch (error) {
    if (current === generation && error.name !== 'AbortError') {
      results.replaceChildren(empty(`Could not load ${type}`, 'Try again to read saved records. No provider changes were made.'));
    }
    throw error;
  }
}

function recordTable(type, items) {
  const headers = type === 'bills' ? ['Issued', 'Account', 'Due', { text: 'Statement', numeric: true }, 'Source']
    : type === 'collections' ? ['Scheduled', 'Service', 'Status', 'ETA / completion', 'Exception']
    : ['Interval start', 'Interval end', 'Service', { text: 'Quantity', numeric: true }, 'Unit'];
  const { wrapper, body } = table(headers, `${label(type)} matching the selected filters`, `data-table responsive-table ${type === 'bills' ? 'bills-table' : type === 'collections' ? 'collections-table' : 'intervals-table'}`);
  for (const item of items) {
    const row = node('tr');
    if (type === 'bills') {
      const issued = cell(undefined, false, 'Issued');
      const open = node('button', calendarDate(item.issued_on), 'record-button');
      open.type = 'button';
      const name = accountName(item.account_id);
      open.setAttribute('aria-label', `View ${name} bill issued ${calendarDate(item.issued_on)}`);
      open.addEventListener('click', () => openBill(item.id));
      issued.append(open);
      const source = cell();
      if (accounts.find((account) => account.id === item.account_id)?.source.kind === 'manual_import') {
        const documents = node('button', 'Original documents', 'record-button');
        documents.type = 'button';
        documents.setAttribute('aria-label', `View original documents for ${accountName(item.account_id)} bill issued ${calendarDate(item.issued_on)}`);
        documents.addEventListener('click', () => openBill(item.id, { showDocuments: true }));
        source.append(documents);
      } else {
        const provider = providerName(item.provider);
        source.append(node('span', provider === accountName(item.account_id) ? 'Provider API' : `Synced from ${provider}`));
      }
      const amount = cell(money(item.total), true, 'Statement');
      if (item.new_charges && accounts.find(account => account.id === item.account_id)?.source.kind === 'manual_import')
        amount.append(node('small', 'New charges'));
      row.append(issued, accountCell(item.account_id), cell(calendarDate(item.due_on), false, 'Due'), amount, source);
    } else if (type === 'collections') {
      const service = cell(serviceName(item.service_id), false, 'Service');
      service.append(node('small', accountName(item.account_id)));
      const status = cell(undefined, false, 'Status'); status.append(badge(item.status));
      const execution = cell(item.completed_at ? `Completed ${timestamp(item.completed_at)}` : item.eta ? `ETA ${timestamp(item.eta)}` : 'Not reported', false, 'ETA / completion');
      const exception = cell(item.exception ?? 'None reported', false, 'Exception');
      exception.classList.add('exception-text');
      if (!item.exception) exception.classList.add('no-exception');
      row.append(cell(calendarDate(item.scheduled_date), false, 'Scheduled'), service, status, execution, exception);
    } else {
      const service = cell(serviceName(item.service_id), false, 'Service');
      service.append(node('small', accountName(item.account_id)));
      row.append(cell(timestamp(item.start), false, 'Interval start'), cell(timestamp(item.end), false, 'Interval end'), service, cell(item.quantity, true, 'Quantity'), cell(item.unit, false, 'Unit'));
    }
    body.append(row);
  }
  return wrapper;
}

async function showBill(id, { showDocuments = false } = {}) {
  detailController?.abort();
  detailController = new AbortController();
  const controller = detailController;
  const body = byId('bill-detail-content');
  body.replaceChildren(node('p', 'Loading bill…', 'muted'));
  if (!detail.open) detail.showModal();
  try {
    const path = `v1/bills/${encodeURIComponent(id)}`;
    const options = { signal: controller.signal };
    const [bill, imported] = await Promise.all([
      api(path, options),
      api(`${path}/details`, options).catch((error) => {
        if (error instanceof ApiError && error.status === 404) return null;
        throw error;
      }),
    ]);
    if (controller.signal.aborted || !detail.open) return;
    if (imported) {
      body.replaceChildren(importedBill(bill, imported, controller.signal));
      if (showDocuments) body.querySelector('.billing-originals a')?.focus();
      return;
    }
    const heading = node('p');
    heading.append(accountBadge(bill.account_id));
    const total = node('p', money(bill.total), 'detail-total kit-reading');
    heading.append(node('span', 'Statement total', 'muted'));
    const fields = detailFields([
      ['Issued', calendarDate(bill.issued_on)], ['Due', calendarDate(bill.due_on)],
      ['Billing period', bill.period_from && bill.period_to ? `${calendarDate(bill.period_from)} – ${calendarDate(bill.period_to)}` : 'Date unavailable'],
      ...(bill.electricity ? [
        ['Billed electricity', (bill.electricity.consumption_wh / 1000).toLocaleString() + ' kWh'],
        ['Electricity charges', money(bill.electricity.charges)],
        ['Rate plan', bill.electricity.tariff ?? 'Not reported'],
      ] : []),
      [bill.provider === 'bayou' ? 'Previous-cycle balance' : 'Outstanding balance', money(bill.outstanding_balance)], ['Provider status', bill.source_status ?? 'Not reported'],
      ['Provider', label(bill.provider)], ['Observed', timestamp(bill.observed_at)],
    ]);
    const balanceMeaning = bill.provider === 'bayou' ? 'Bill totals cover the entire selected utility account, including meters not selected for usage. Bayou reports outstanding balance from the previous billing cycle.' : 'Outstanding balance is the source-reported value on this bill.';
    body.replaceChildren(heading, total, fields, node('p', `${balanceMeaning} It is not a live account balance or confirmation of settlement. Provider status describes the provider record, not whether a payment settled. No payment actions are available in Utilities.`, 'detail-note'));
  } catch (error) {
    if (error.name === 'AbortError') return;
    if (error instanceof ApiError && [401, 404, 410].includes(error.status)) {
      await navigation.go({ view }, { replace: true });
      showError(error);
      return;
    }
    const message = node('p');
    message.className = 'notice error';
    message.setAttribute('role', 'alert');
    message.textContent = error instanceof ApiError ? error.message : 'This bill could not be loaded.';
    body.replaceChildren(message);
  }
}

function billingPeriod(period) {
  if (!period) return null;
  const end = new Date(`${period.end_exclusive}T00:00:00Z`);
  end.setUTCDate(end.getUTCDate() - 1);
  return `${calendarDate(period.start)} – ${calendarDate(end.toISOString().slice(0, 10))}`;
}

function quantity(value) {
  return value ? `${value.value} ${billingUnits[value.unit] ?? label(value.unit)}` : null;
}

function detailFields(entries) {
  const fields = node('dl', undefined, 'kit-detail-list');
  for (const [name, value] of entries) {
    if (value != null) fields.append(node('dt', name), node('dd', value));
  }
  return fields;
}

function documentLinks(sources, signal) {
  const list = node('ul', undefined, 'billing-documents');
  for (const source of sources) {
    if (!/^[a-f0-9]{64}$/.test(source.sha256)) continue;
    const name = sourceNames[source.role] ?? 'Source document';
    const item = node('li');
    const link = node('a', `Download ${name.toLowerCase()}`);
    link.href = `v1/documents/${source.sha256}`;
    link.download = '';
    const preview = node('button', 'Preview', 'text-action');
    preview.type = 'button';
    preview.setAttribute('aria-label', `Preview ${name.toLowerCase()}`);
    preview.setAttribute('aria-expanded', 'false');
    const output = node('div', undefined, 'document-preview');
    output.hidden = true;
    output.setAttribute('role', 'status');
    preview.addEventListener('click', async () => {
      output.hidden = !output.hidden;
      preview.setAttribute('aria-expanded', String(!output.hidden));
      preview.textContent = output.hidden ? 'Preview' : 'Hide preview';
      if (output.hidden || output.childElementCount) return;
      output.textContent = 'Loading original…';
      preview.disabled = true;
      try {
        const response = await fetch(link.href, { credentials: 'same-origin', signal, redirect: 'error', cache: 'no-store' });
        if (!response.ok) throw new ApiError(response.status);
        const data = await response.blob();
        signal.throwIfAborted();
        // Sources download as binary attachments. Only the server's PDF
        // filename plus App Kit's signature check can create a PDF viewer.
        if (response.headers.get('Content-Disposition') === `attachment; filename="source-${source.sha256}.pdf"`) {
          const pdf = createPdfDocument(signal, () => Promise.resolve(data.slice(0, data.size, 'application/pdf')));
          const open = node('a', 'Open original PDF in a new tab');
          open.href = await pdf.url();
          open.target = '_blank';
          open.rel = 'noopener noreferrer';
          output.replaceChildren(open);
          const frame = pdf.frame(document, name);
          if (frame) output.append(frame);
        } else {
          const limit = 8192;
          const text = await data.slice(0, limit).text();
          signal.throwIfAborted();
          if (!text || text.includes('\0')) throw new Error();
          output.replaceChildren(node('pre', text));
          if (data.size > limit) output.append(node('span', 'Download to see the full original.'));
        }
      } catch (error) {
        if (!signal.aborted) output.textContent = error instanceof ApiError ? error.message : 'Preview unavailable. Download the original instead.';
      } finally {
        preview.disabled = false;
      }
    });
    item.append(link, preview);
    if (source.pages.length) {
      item.append(node('span', `${source.pages.length === 1 ? 'Page' : 'Pages'} ${source.pages.join(', ')}`));
    }
    item.append(output);
    list.append(item);
  }
  return list;
}

function billService(service) {
  const titles = { water: 'Water', internet: 'Internet', propane: 'Propane', waste: 'Waste', recycling: 'Recycling' };
  const facts = {
    water: [
      ['Billed use', quantity(service.billed_volume)], ['Current budget', quantity(service.current_budget)],
      ['Next estimated budget', quantity(service.next_estimated_budget)], ['Meter size', service.meter_size],
      ['Reference evapotranspiration', service.eto_inches == null ? null : `${service.eto_inches} in`],
    ],
    internet: [
      ['Plan', service.plan], ['Service period', billingPeriod(service.period)],
      ['Allowance', quantity(service.allowance)], ['Overage', quantity(service.overage)],
    ],
    propane: [
      ['Delivery date', service.delivery_on ? calendarDate(service.delivery_on) : null],
      ['Delivered volume', quantity(service.delivered_volume)],
    ],
    waste: [
      ['Container size', service.container_size], ['Pickup frequency', service.pickup_frequency],
      ['Service period', billingPeriod(service.period)],
    ],
  };
  const fields = detailFields(facts[service.kind === 'recycling' ? 'waste' : service.kind] ?? []);
  const servicePanel = panel(titles[service.kind] ?? 'Service');
  if (fields.childElementCount) servicePanel.append(fields);
  if (service.meter_reads?.length) {
    const { wrapper, body } = table(['Reading date', { text: 'Meter reading', numeric: true }, 'Quality'], 'Water meter readings');
    for (const read of service.meter_reads) {
      const row = node('tr');
      row.append(cell(calendarDate(read.on)), cell(read.register, true), cell(label(read.quality)));
      body.append(row);
    }
    servicePanel.append(wrapper);
  }
  return servicePanel.childElementCount > 1 ? servicePanel : null;
}

function importedBill(bill, { currency, bill: { record }, related }, signal) {
  const amount = (minor_units) => minor_units == null ? null : money({ currency, minor_units });
  const selectedServices = record.scope === 'selected_services';
  const sheet = node('article', undefined, 'imported-bill');
  const account = node('h3', undefined, 'billing-account');
  account.append(accountBadge(bill.account_id));
  sheet.append(account);
  const totals = node('dl', undefined, 'billing-totals');
  for (const [title, value] of [
    ['Amount due', record.totals.amount_due_minor],
    [selectedServices ? 'New charges for selected services' : 'New charges', record.totals.new_charges_minor],
  ]) {
    if (value == null) continue;
    const metric = node('div');
    metric.append(node('dt', title), node('dd', amount(value)));
    totals.append(metric);
  }
  sheet.append(totals);
  if (selectedServices) {
    sheet.append(node('p', 'This bill omits account-wide totals and payments.', 'muted'));
  }
  sheet.append(detailFields([
    ['Issued', calendarDate(record.issued_on)], ['Due', calendarDate(record.due_on)],
    ['Billing period', billingPeriod(record.period)], ['Previous balance', amount(record.totals.previous_balance_minor)],
    ['Payments received', amount(record.totals.payments_received_minor)], ['Adjustments', amount(record.totals.adjustments_minor)],
    ['Provider status', bill.source_status],
  ]));

  if (record.charges.length) {
    const section = panel('Charges');
    const { wrapper, body } = table([
      'Description', { text: 'Quantity', numeric: true }, { text: 'Rate', numeric: true }, { text: 'Amount', numeric: true },
    ], 'Bill charges', 'billing-charges');
    for (const line of record.charges) {
      const row = node('tr');
      const description = cell(line.label);
      if (line.period) description.append(node('small', billingPeriod(line.period)));
      const rate = line.rate ? `${currency} ${line.rate.amount} / ${billingUnits[line.rate.per] ?? label(line.rate.per)}` : '—';
      row.append(description, cell(quantity(line.quantity) ?? '—', true), cell(rate, true), cell(amount(line.amount_minor), true));
      body.append(row);
    }
    section.append(wrapper);
    sheet.append(section);
  }
  for (const service of record.services) {
    const section = billService(service);
    if (section) sheet.append(section);
  }

  for (const [kind, title] of [['payment', 'Related payments'], ['propane_delivery', 'Related deliveries']]) {
    const items = related.map((item) => item.record).filter((item) => item.kind === kind);
    if (!items.length) continue;
    const section = panel(title);
    const list = node('ul', undefined, 'record-list billing-related');
    for (const item of items) {
      const isPayment = kind === 'payment';
      const row = node('li');
      const description = node('div');
      description.append(node('strong', calendarDate(isPayment ? item.paid_on : item.delivered_on)));
      if (isPayment) description.append(node('p', label(item.status)));
      description.append(documentLinks(item.sources, signal));
      row.append(description, node('strong', isPayment ? amount(item.amount_minor) : quantity(item.volume), 'amount'));
      list.append(row);
    }
    section.append(list);
    sheet.append(section);
  }

  const originals = documentLinks(record.sources, signal);
  if (originals.childElementCount) {
    const section = panel('Original documents');
    section.classList.add('billing-originals');
    section.append(originals);
    sheet.append(section);
  }
  return sheet;
}

function updateAccountNotes(container) {
  const warnings = new Map(accountWarnings().map((item) => [item.accountId, item.description]));
  for (const note of container.querySelectorAll('[data-warning-account]')) {
    const description = warnings.get(note.dataset.warningAccount) ?? '';
    if (description !== note.textContent) note.textContent = description;
  }
}

function renderSettings() {
  const fragment = document.createDocumentFragment();
  fragment.append(connectionManager.section());
  const providerGrid = node('section', undefined, 'provider-grid');
  providerGrid.setAttribute('aria-label', 'Utility providers');
  for (const provider of providers) {
    const card = node('article', undefined, 'panel');
    const heading = node('div', undefined, 'section-heading');
    heading.append(node('h2', provider.name));
    if (provider.id === 'waste_management' || provider.id === 'bayou') {
      heading.append(badge(provider.configured ? 'complete' : 'not_configured', provider.configured ? provider.id === 'bayou' ? 'API key configured' : 'Credentials configured' : 'Not configured'));
      const description = provider.id === 'bayou'
        ? provider.configured
          ? 'The API key is configured. Connect your utility above, sign in through Bayou, and choose its accounts and meters. A key alone does not connect a utility account.'
          : 'Add a Bayou API key in the app configuration. Then connect your utility above to choose the accounts and meters to use.'
        : provider.configured
          ? 'Credentials are present. A successful sync is still required to verify account access and data coverage.'
          : 'A WM-issued token and ClientId are required. Residential eligibility and API pricing must be confirmed with WM.';
      card.append(heading, node('p', description));
    } else {
      heading.append(createStatusBadge('Document imports'));
      card.append(heading);
    }
    const capabilities = node('div', undefined, 'capabilities');
    capabilities.setAttribute('aria-label', 'Supported data');
    for (const capability of provider.capabilities) capabilities.append(createStatusBadge(label(capability)));
    card.append(capabilities);
    providerGrid.append(card);
  }
  if (!providers.length) providerGrid.append(empty('No providers available', 'Check the app configuration.'));
  const bindings = panel('Utility accounts');
  bindings.classList.add('settings-section');
  if (!accounts.length) bindings.append(node('p', 'Connect a utility and choose its meters before syncing. Waste Management accounts use explicit bindings in the app configuration.', 'panel-empty'));
  else {
    const grid = node('div', undefined, 'panel-body');
    grid.classList.add('account-grid');
    const apiSources = { bayou: 'Bayou', waste_management: 'API' };
    const companies = new Map();
    for (const account of accounts) {
      const key = companyKey(account);
      if (!companies.has(key)) companies.set(key, { company: companyName(account), sources: new Set(), connections: new Set(), localAccounts: [], liveAccounts: [], services: [] });
      const company = companies.get(key);
      company.sources.add(account.source.kind === 'manual_import' ? 'Manual import' : apiSources[account.source.provider]);
      company.services.push(...account.services);
      if (account.source.kind === 'live') company.liveAccounts.push(account.id);
      if (account.connection_id) company.connections.add(account.connection_id);
      else if (account.source.kind === 'live') company.localAccounts.push(account.id);
    }
    for (const account of companies.values()) {
      const card = node('article');
      card.append(node('h3', account.company));
      const categories = node('div', undefined, 'capabilities');
      categories.setAttribute('role', 'group');
      categories.setAttribute('aria-label', 'Data source and service categories');
      for (const source of account.sources) {
        if (source !== account.company) categories.append(createStatusBadge(source));
      }
      for (const kind of new Set(account.services.map((service) => service.kind))) {
        categories.append(createStatusBadge(label(kind)));
      }
      card.append(categories);
      for (const id of account.liveAccounts) {
        const note = node('p', undefined, 'account-warning');
        note.dataset.warningAccount = id;
        card.append(note);
      }
      if (!account.services.length) card.append(node('p', 'No services connected.'));
      for (const [index, id] of [...account.connections].entries()) {
        const details = node('button', account.connections.size > 1 ? `Connection ${index + 1} settings` : 'Connection settings', 'text-action');
        details.type = 'button';
        details.addEventListener('click', () => connectionManager.open(id));
        card.append(details);
      }
      if (account.localAccounts.length) {
        const settings = node('button', 'Connection settings', 'text-action');
        settings.type = 'button';
        settings.addEventListener('click', () => connectionManager.openBound({ name: account.company, accountIds: account.localAccounts }));
        card.append(settings);
      }
      grid.append(card);
    }
    updateAccountNotes(grid);
    bindings.append(grid);
  }
  const diagnostics = node('details', undefined, 'panel settings-section diagnostics');
  diagnostics.append(node('summary', 'Diagnostics'), providerGrid, coveragePanel(summary.coverage));
  fragment.append(bindings, diagnostics);
  content.replaceChildren(fragment);
}

function renderSyncStatus(status, accountId) {
  const job = syncJobs.find((item) => item.account_id === accountId);
  if (!job) {
    status.replaceChildren(node('p', 'No sync recorded.', 'muted'));
  } else {
    if (job.state === 'running') {
      status.replaceChildren(node('p', 'Syncing…', 'sync-running'));
      return;
    }
    const result = node('div', undefined, 'sync-result');
    const heading = node('div', undefined, 'sync-result-heading');
    const state = job.state === 'complete' ? 'Complete' : job.state === 'partial' ? 'Coverage gaps' : label(job.state);
    heading.append(node('strong', 'Latest sync'), badge(job.state, state));
    result.append(heading,
      node('p', `${count(job.observations)} ${job.observations === 1 ? 'observation' : 'observations'} processed.`, 'muted'),
      node('p', timestamp(job.finished_at ?? job.started_at), 'muted'));
    if (job.error) result.append(node('p', reasonLabels[job.error] ?? 'Check provider coverage and configuration.'));
    if (job.state === 'partial') {
      const gaps = (summary?.coverage ?? []).filter((item) => item.account_id === accountId
        && ['partial', 'unavailable', 'not_configured'].includes(item.state));
      if (gaps.length && gaps.every((gap) => gap.state === 'not_configured')) {
        result.append(node('p', 'Add provider credentials in the app configuration, then sync again.'));
      } else {
        if (gaps.length) {
          const reasons = node('ul', undefined, 'sync-coverage');
          for (const gap of gaps) reasons.append(node('li', `${label(gap.capability)} · ${reasonLabels[gap.reason] ?? 'The provider did not return complete data.'}`));
          result.append(reasons);
        } else result.append(node('p', 'Some provider data was unavailable for this sync.'));
        result.append(node('p', 'Check your utility’s website for data the API does not provide.', 'muted'));
      }
    }
    status.replaceChildren(result);
  }
}

function renderConnectionDetails({ accountIds, connectionId, available, connectionState }) {
  const element = node('div', undefined, 'connection-details');
  const bound = accountIds.map((id) => accounts.find((account) => account.id === id))
    .filter((account) => account?.source.kind === 'live' && account.connection_id === connectionId);
  if (!bound.length) {
    element.append(node('p', 'No live accounts are connected.', 'muted'));
    return { element, dispose() {} };
  }
  element.append(node('p', 'Sync a date range or all available history.', 'muted'));
  const forms = [];
  for (const [index, account] of bound.entries()) {
    const section = node('section', undefined, 'connection-account');
    section.setAttribute('aria-label', bound.length > 1 ? `Account ${index + 1}` : 'Account sync');
    const heading = node('div', undefined, 'connection-account-heading');
    heading.append(node('h3', bound.length > 1 ? `Account ${index + 1}` : 'Sync'));
    const services = node('div', undefined, 'capabilities');
    services.setAttribute('aria-label', 'Selected services');
    for (const kind of new Set(account.services.map((service) => service.kind))) services.append(createStatusBadge(label(kind)));
    heading.append(services);
    const form = syncForm(account, available, connectionState);
    forms.push(form);
    section.append(heading, form.element);
    element.append(section);
  }
  const update = (error) => { for (const form of forms) form.update(error); };
  updateSyncView = update;
  update();
  return {
    element,
    dispose() {
      if (updateSyncView === update) updateSyncView = null;
      for (const form of forms) form.dispose();
    },
  };
}

function syncForm(account, available, connectionState) {
  const wrapper = node('div', undefined, 'connection-sync');
  const form = node('form', undefined, 'sync-form');
  form.setAttribute('aria-label', 'Sync account');
  const prefix = `sync-${crypto.randomUUID()}`;
  const [defaultFrom, defaultTo] = defaultSyncDates();
  const from = dateField('From', 'from', defaultFrom, prefix);
  const to = dateField('To', 'to', defaultTo, prefix);
  const submit = node('button', 'Sync account');
  submit.type = 'submit';
  const all = node('button', 'Sync all available history', 'quiet');
  all.type = 'button';
  form.append(from.field, to.field, submit);
  const availability = node('p', '', 'sync-availability');
  availability.id = `${prefix}-availability`;
  availability.setAttribute('role', 'status');
  availability.setAttribute('aria-live', 'polite');
  submit.setAttribute('aria-describedby', availability.id);
  all.setAttribute('aria-describedby', availability.id);
  const status = node('div', undefined, 'sync-status');
  status.setAttribute('role', 'status');
  const failure = node('p', '', 'notice error');
  failure.setAttribute('role', 'alert');
  let active = true;
  let showingSessionFailure = false;
  function providerConfigured() {
    const binding = accounts.find((item) => item.id === account.id && item.source.kind === 'live');
    return !!binding && providers.some((provider) => provider.id === binding.provider && provider.configured);
  }
  function canSync() {
    return !sessionExpired && available && providerConfigured();
  }
  function updateAvailability() {
    const starting = startingSyncAccounts.has(account.id);
    const running = syncJobs.some((job) => job.account_id === account.id && job.state === 'running');
    submit.disabled = starting || running || !canSync();
    all.disabled = submit.disabled;
    from.input.disabled = submit.disabled;
    to.input.disabled = submit.disabled;
    availability.classList.toggle('sync-unavailable', !canSync());
    availability.textContent = sessionExpired ? '' : running ? '' : starting ? 'Starting sync…'
      : !providerConfigured() ? 'Provider credentials are not configured.'
      : !available ? (['awaiting_authorization', 'needs_authentication', 'authenticating'].includes(connectionState)
        ? 'Sign in again before syncing.' : 'Check connection status before syncing.') : 'Updates daily.';
  }
  from.input.addEventListener('input', () => setDateValidity(from.input, to.input));
  to.input.addEventListener('input', () => setDateValidity(from.input, to.input));
  form.addEventListener('submit', (event) => {
    event.preventDefault();
    setDateValidity(from.input, to.input);
    if (form.reportValidity()) startSync({ from: from.input.value, to: to.input.value });
  });
  all.addEventListener('click', () => startSync({ range: 'all' }));
  async function startSync(range) {
    if (submit.disabled || !canSync()) return;
    startingSyncAccounts.add(account.id);
    failure.textContent = '';
    updateSyncView?.();
    showNotice(''); retry.hidden = true;
    try {
      const job = await api('v1/sync', { body: { account: account.id, ...range } });
      syncJobs = [...syncJobs.filter((item) => item.account_id !== job.account_id), job];
      updateFreshness();
      updateSyncView?.();
      pollSync();
    } catch (error) {
      if (active && error.name !== 'AbortError') {
        failure.textContent = error instanceof ApiError ? error.message : 'Sync could not be started. Check its status before trying again.';
        showError(error, account.id);
      }
    } finally {
      startingSyncAccounts.delete(account.id);
      updateSyncView?.();
    }
  }
  const history = node('div', undefined, 'history-sync');
  history.append(all);
  wrapper.append(form, history, availability, failure, status);
  return {
    element: wrapper,
    update(error) {
      if (!active) return;
      updateAvailability();
      if (sessionExpired) {
        failure.textContent = isIngress
          ? 'Your Home Assistant session has expired. Reopen Utilities from Home Assistant.'
          : 'This session has expired. ';
        if (!isIngress) {
          const signIn = node('a', 'Sign in again', 'sync-sign-in');
          signIn.href = `login#${view}`;
          failure.append(signIn);
        }
        showingSessionFailure = true;
      } else if (showingSessionFailure) {
        failure.textContent = '';
        showingSessionFailure = false;
      }
      renderSyncStatus(status, account.id);
      if (error) status.append(node('p', 'Sync status could not be checked. The last saved result is shown above.', 'muted'));
    },
    dispose() { active = false; },
  };
}
function runningSyncDescription(job) {
  return `Syncing ${accountLabel(job.account_id)}…`;
}

function pollSync() {
  clearTimeout(syncTimer);
  syncPollController?.abort();
  if (!ready || document.hidden) return;
  const delay = syncJobs.some((job) => job.state === 'running') ? 1500 : 15000;
  syncTimer = setTimeout(async () => {
    const controller = new AbortController();
    syncPollController = controller;
    try {
      const next = await api('v1/sync', { signal: controller.signal });
      if (controller.signal.aborted) return;
      const started = next.some((job) => job.state === 'running' && !syncJobs.some((prior) => prior.id === job.id && prior.state === 'running'));
      const completed = next.some((job) => job.state !== 'running' && !syncJobs.some((prior) => prior.id === job.id && prior.state === job.state));
      syncJobs = next;
      if (started || completed) updateFreshness();
      updateSyncView?.();
      if (completed) {
        const options = { signal: controller.signal };
        const [nextSummary, nextHealth] = await Promise.all([api('v1/summary', options), api('health', options)]);
        if (controller.signal.aborted) return;
        summary = nextSummary; health = nextHealth; updateFreshness();
        updateSyncView?.();
        if (view === 'settings') document.querySelector('.coverage-panel')?.replaceWith(coveragePanel(summary.coverage));
        else await renderView();
      } else if (started && view === 'overview') await renderView();
      pollSync();
    } catch (error) {
      if (controller.signal.aborted) return;
      updateSyncView?.(error);
      showError(error);
    }
  }, delay);
}

document.addEventListener('visibilitychange', pollSync);
for (const link of document.querySelectorAll('[data-view], .wordmark')) link.addEventListener('click', (event) => {
  if (!isPlainNavigationClick(event)) return;
  event.preventDefault();
  navigate(link.dataset.view ?? 'overview');
});
document.querySelector('.skip-link').addEventListener('click', (event) => {
  event.preventDefault();
  const main = byId('main');
  main.focus();
  main.scrollIntoView({ block: 'start' });
});
refresh.addEventListener('click', () => load());
retry.addEventListener('click', () => load());
function closeBill() { return navigation.backTo({ view }); }
byId('close-detail').addEventListener('click', closeBill);
dismissOnBackdrop(detail, closeBill);
detail.addEventListener('cancel', (event) => { event.preventDefault(); closeBill(); });
window.addEventListener('pagehide', () => {
  clearTimeout(syncTimer); syncPollController?.abort(); viewController?.abort(); detailController?.abort(); loadController?.abort();
});
window.addEventListener('pageshow', event => {
  if (event.persisted) void load();
});
updateRouteLinks();
navigation.start();
started = true;
load();
