const panel = 'utilities-mail-review';
const base = 'utilities/v1/mail-bills';
const scanRoute = /^\/(?:scan\/)?([a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})\/([A-Za-z0-9_-]{1,200})\/?$/;
const reviewRoute = /^\/review\/([a-f0-9]{64})\/?$/;
const names = {
  lvmwd: 'Las Virgenes Municipal Water District',
  superior_propane: 'Superior Propane',
  starlink: 'Starlink',
  spectrum: 'Spectrum',
  southern_california_edison: 'Southern California Edison',
  waste_management: 'Waste Management',
};
const reasons = {
  unreadable_or_ambiguous: 'Check the printed values against the original.',
  unmatched_account: 'Match the printed account number to an existing Utilities account.',
  source_conflict: 'The existing ledger disagrees with this scan. Check both before filing it.',
  provider_scope: 'The service or billing scope needs review.',
  bayou_authoritative: 'SCE bills come from Bayou. You can archive this paper copy.',
  archive_only: 'This provider’s paper bills are archived as evidence.',
};
const statuses = {
  pending: 'Needs review', imported: 'Bill imported',
  duplicate: 'Already recorded. Paper copy attached to the existing bill.', archived: 'Archived',
};

function element(tag, label) {
  const node = document.createElement(tag);
  if (label !== undefined) node.textContent = label;
  return node;
}

function action(label, handler) {
  const node = element('button', label);
  node.type = 'button';
  node.addEventListener('click', handler);
  return node;
}

function link(label, href) {
  const node = element('a', label);
  node.href = href;
  return node;
}

function field(label, name, type, value, required = false) {
  const wrapper = element('label');
  const input = element('input');
  Object.assign(input, { name, type, value: value ?? '', required, autocomplete: 'off' });
  wrapper.append(element('span', label), input);
  return wrapper;
}

function option(label, value) {
  return new Option(label, value);
}

function shiftedDay(value, days) {
  if (!value) return '';
  const date = new Date(`${value}T00:00:00Z`);
  date.setUTCDate(date.getUTCDate() + days);
  return date.toISOString().slice(0, 10);
}

function amountMinor(value) {
  if (!/^\d{1,8}(?:\.\d\d?)?$/.test(value)) throw new Error('Enter the printed amount in dollars and cents.');
  const [whole, fraction = ''] = value.split('.');
  return Number(whole) * 100 + Number(fraction.padEnd(2, '0'));
}

class UtilitiesMailReview extends HTMLElement {
  #hass;
  #navigation;
  #header = element('header');
  #main = element('main');
  #path;
  #opened;
  #controller;
  #documentController;
  #contents = element('section');
  #status = element('p');
  #retry = action('Retry', () => this.retry());
  #retryLoad;
  // Keep the queue controls while a nested review owns the visible route.
  #queueView;

  constructor() {
    super();
    const root = this.attachShadow({ mode: 'open' });
    const css = element('link');
    css.rel = 'stylesheet';
    css.href = new URL('./mail-review.css', import.meta.url).href;
    this.#header.append(element('h1', 'Paper bills'));
    this.#status.setAttribute('role', 'status');
    this.#status.setAttribute('aria-live', 'polite');
    this.#retry.hidden = true;
    this.#main.append(this.#header, this.#status, this.#retry, this.#contents);
    root.append(css, this.#main);
  }

  set navigation(value) {
    this.#navigation = value;
    this.toggleAttribute('embedded', Boolean(value));
    if (value) this.#main.setAttribute('role', 'presentation');
    else this.#main.removeAttribute('role');
  }

  #link(label, path) {
    const node = link(label, this.#navigation?.url(path) ?? `/${panel}${path}`);
    if (this.#navigation) node.addEventListener('click', event => {
      if (!this.#navigation.isPlainClick(event)) return;
      event.preventDefault();
      this.#navigation.go(path);
    });
    return node;
  }

  set hass(value) { this.#hass = value; this.#start(); }
  set route(value) { this.#path = value?.path ?? ''; this.#start(); }
  connectedCallback() { this.#start(); }
  disconnectedCallback() {
    this.#controller?.abort();
    this.#opened = undefined;
    this.#queueView = undefined;
    this.#setRetry();
  }

  retry() {
    const retry = this.#retryLoad;
    if (!retry) return;
    const focus = this.shadowRoot.activeElement === this.#retry;
    this.#setRetry();
    retry(focus);
  }

  #setRetry(retry) {
    this.#retryLoad = retry;
    this.#retry.hidden = !retry;
  }

  #loadError(error, signal, retry, focus) {
    if (signal.aborted) return;
    this.#error(error, signal);
    this.#setRetry(retry);
    if (focus) this.#retry.focus();
  }

  #start(focus = false) {
    if (!this.isConnected || !this.#hass || this.#path === undefined || this.#opened === this.#path) return;
    const previous = this.#opened;
    const path = this.#path;
    this.#opened = path;
    this.#controller?.abort();
    this.#controller = new AbortController();
    this.#setRetry();
    this.#contents.replaceChildren();
    this.#status.textContent = 'Loading paper bills…';
    const signal = this.#controller.signal;
    this.#header.querySelector('a')?.remove();
    if (this.#path && this.#path !== '/') this.#header.append(this.#link('Review queue', ''));
    this.#open(path, signal, previous).catch(error => {
      this.#loadError(error, signal, focusRetry => {
        this.#opened = undefined;
        this.#start(focusRetry);
      }, focus);
    });
  }

  #error(error, signal) {
    if (!signal.aborted) this.#status.textContent = error.message;
  }

  async #request(path, signal, { body, pdf = false } = {}) {
    const response = await this.#hass.fetchWithAuth(`/api/${path}`, {
      method: body ? 'POST' : 'GET', signal, redirect: 'error', cache: 'no-store',
      body: body ? JSON.stringify(body) : undefined,
      headers: body ? { 'Content-Type': 'application/json' } : undefined,
    });
    signal.throwIfAborted();
    if (!response.ok) {
      if ((response.status === 400 || response.status === 409) && path.startsWith(base)) {
        const issue = await response.json().catch(() => null);
        if (typeof issue?.message === 'string' && issue.message.length <= 400
            && /^(scan_|bill_|invalid_(bill_|due_|printed_)|linked_account_|wrong_bill_|missing_(issuer|issue_|bill_))/.test(issue.error_code)) {
          throw new Error(issue.message);
        }
      }
      const messages = {
        400: 'Check the printed facts and the paper account number.',
        403: 'An active Home Assistant administrator is required.',
        404: 'This scan or review is unavailable.',
        409: 'The source or saved account changed. Reopen the review to check the current evidence.',
      };
      throw new Error(messages[response.status] ?? 'Utilities could not confirm this request. Reopen the review to check its current state.');
    }
    const value = pdf ? await response.blob() : await response.json();
    signal.throwIfAborted();
    return value;
  }

  async #open(path, signal, previous) {
    if (!this.#navigation && location.pathname.split('/')[1] === panel) {
      const kit = await import('./kit.js').catch(() => null);
      signal.throwIfAborted();
      const host = kit?.homeAssistantReviewHost?.();
      const scan = scanRoute.exec(path);
      const publicPath = scan ? `/scan/${scan[1]}/${scan[2]}` : path.replace(/\/$/, '');
      const url = host?.panelUrl('utilities', `/paper-bills${publicPath}`);
      if (url && host.navigate(url, { replace: true })) return;
    }
    const selected = reviewRoute.exec(path);
    if (selected) {
      await this.#show(await this.#request(`${base}/reviews/${selected[1]}`, signal), signal);
      return;
    }
    const scan = scanRoute.exec(path);
    if (scan) {
      const [, instance_id, item_id] = scan;
      const mailPath = `ha_mail/v1/instances/${instance_id}/items/${item_id}`;
      const item = await this.#request(mailPath, signal);
      if (item.id !== item_id || item.scan_status !== 'completed' || !item.has_pdf) {
        throw new Error('Mail has no completed PDF for this item.');
      }
      const card = element('article');
      const choices = element('div');
      choices.className = 'actions';
      choices.append(this.#originalAction(card, choices, `${mailPath}/revisions/${item.revision}/pdf`, signal));
      const open = action('Add to review queue', async () => {
        open.disabled = true;
        try {
          const intake = await this.#request(`${base}/scan`, signal, { body: { instance_id, item_id, revision: item.revision } });
          if (!/^[a-f0-9]{64}$/.test(intake.review_id)) throw new Error('The scan review was not saved.');
          this.#queueView = undefined;
          const saved = `/review/${intake.review_id}`;
          if (this.#navigation) this.#navigation.go(saved);
          else location.assign(`/${panel}${saved}`);
        } catch (error) { this.#error(error, signal); open.disabled = false; }
      });
      choices.append(open);
      const title = element('h2', item.sender || 'Original Mail scan');
      title.tabIndex = -1;
      card.append(title, choices);
      this.#contents.append(card);
      this.#status.textContent = '';
      title.focus();
      return;
    }
    if (path && path !== '/') throw new Error('Choose a paper bill from the review queue or Mail.');
    if (!this.#queueView) {
      const filter = element('select');
      filter.setAttribute('aria-label', 'Paper bill status');
      for (const [value, label] of Object.entries(statuses)) filter.append(option(label, value));
      filter.addEventListener('change', () => void this.#loadQueue());
      this.#queueView = { filter, rows: element('div'), ready: false, status: '' };
    }
    const queue = this.#queueView;
    this.#contents.append(queue.filter, queue.rows);
    if (!queue.ready) await this.#loadQueue();
    else this.#status.textContent = queue.status;
    if (!signal.aborted && previous && queue.ready) {
      const key = reviewRoute.exec(previous)?.[1];
      const opener = key ? queue.rows.querySelector(`[data-review-id="${key}"]`) : null;
      (opener ?? queue.filter).focus();
    }
  }

  async #loadQueue(page, button, focus = false) {
    const queue = this.#queueView;
    const { filter, rows } = queue;
    queue.pending?.abort();
    queue.pending = new AbortController();
    const signal = AbortSignal.any([this.#controller.signal, queue.pending.signal]);
    this.#setRetry();
    if (!page) {
      queue.ready = false;
      rows.replaceChildren();
      this.#status.textContent = 'Loading paper bills…';
    }
    const query = new URLSearchParams({ status: filter.value });
    if (page) query.set('page', page);
    if (button) button.disabled = true;
    let result;
    try {
      result = await this.#request(`${base}?${query}`, signal);
    } catch (error) {
      if (button) button.disabled = false;
      if (signal.aborted) return;
      if (button) {
        this.#error(error, signal);
        if (focus && !this.shadowRoot.activeElement) button.focus();
      } else {
        this.#loadError(error, signal, focusRetry => void this.#loadQueue(undefined, undefined, focusRetry), focus);
      }
      return;
    }
    button?.remove();
    let first;
    for (const row of result.items) {
      const card = element('article');
      const issuer = names[row.draft.issuer] ?? 'Unidentified sender';
      const review = this.#link(issuer, `/review/${encodeURIComponent(row.id)}`);
      review.dataset.reviewId = row.id;
      first ??= review;
      card.className = 'queue-entry';
      card.append(review);
      if (Number.isSafeInteger(row.draft.amount_due_minor)) {
        const amount = (row.draft.amount_due_minor / 100).toLocaleString(undefined, { style: 'currency', currency: 'USD' });
        card.append(element('strong', amount));
      }
      if (row.draft.issued_on) card.append(element('p', `Issued ${row.draft.issued_on}`));
      if (row.problem?.message || row.reason) card.append(element('p', row.problem?.message ?? reasons[row.reason]));
      rows.append(card);
    }
    const next = result.next_page;
    if (next) {
      const more = action('Load more', () => {
        void this.#loadQueue(next, more, this.shadowRoot.activeElement === more);
      });
      rows.append(more);
    }
    const added = result.items.length;
    queue.ready = true;
    queue.status = page ? `${added} more paper bill${added === 1 ? '' : 's'} loaded.`
      : added ? '' : 'No paper bills in this view.';
    this.#status.textContent = queue.status;
    if (focus && !this.shadowRoot.activeElement) (first ?? filter).focus();
  }

  #originalAction(card, choices, path, owner) {
    this.#documentController?.abort();
    this.#documentController = new AbortController();
    const signal = AbortSignal.any([owner, this.#documentController.signal]);
    const source = action('View original PDF', async () => {
      source.disabled = true;
      try {
        const { createPdfDocument } = await import('./kit.js');
        const document = createPdfDocument(signal, owner => this.#request(path, owner, { pdf: true }));
        const url = await document.url();
        if (signal.aborted || !card.isConnected) return;
        const preview = document.frame(this.ownerDocument, 'Original paper bill');
        if (preview) card.insertBefore(preview, choices.nextSibling);
        const download = link('Open original PDF in a new tab', url);
        download.target = '_blank'; download.rel = 'noopener noreferrer';
        source.replaceWith(download);
        download.focus();
      } catch (error) { this.#error(error, signal); source.disabled = false; }
    });
    return source;
  }

  async #show(row, signal) {
    this.#contents.replaceChildren();
    this.#status.textContent = statuses[row.status];
    const card = element('article');
    const issuer = names[row.draft.issuer] ?? 'Unidentified sender';
    const title = element('h2', issuer);
    title.tabIndex = -1;
    const choices = element('div');
    choices.className = 'actions';
    choices.append(this.#originalAction(card, choices, `${base}/reviews/${row.id}/document`, signal));
    card.append(title, choices);
    if (row.problem?.message || row.reason) card.append(element('p', row.problem?.message ?? reasons[row.reason]));
    if (row.bill_id) card.append(element('p', 'The original PDF was added to the matching bill’s source documents.'));
    this.#contents.append(card);
    title.focus();
    if (row.status !== 'pending') return;
    const archive = action('Archive without importing', async () => {
      if (!window.confirm('Archive this paper copy without changing the utility ledger?')) return;
      await this.#decide(row.id, { action: 'archive' }, archive, signal);
    });
    choices.append(archive);
    if (['southern_california_edison', 'waste_management'].includes(row.draft.issuer)) return;
    const origins = await this.#request(`${base}/origins`, signal);
    card.append(this.#form(row, origins, signal));
  }

  #form(row, origins, signal) {
    const draft = row.draft;
    const form = element('form');
    const provider = element('select'); provider.name = 'issuer'; provider.required = true;
    provider.append(option('Choose provider', ''));
    for (const name of new Set(origins.map(origin => origin.provider))) {
      if (['lvmwd', 'superior_propane', 'spectrum', 'starlink'].includes(name)) provider.append(option(names[name], name));
    }
    provider.value = draft.issuer ?? '';
    if (draft.issuer) provider.disabled = true;
    const origin = element('select'); origin.name = 'origin'; origin.required = true;
    function updateAccounts() {
      origin.replaceChildren(option('Choose existing account', ''));
      for (const entry of origins.filter(item => item.provider === provider.value)) {
        origin.append(option(entry.id === entry.account_id ? entry.id : `${entry.account_id} · ${entry.id}`, entry.id));
      }
    }
    provider.addEventListener('change', updateAccounts);
    updateAccounts();
    const providerLabel = element('label'); providerLabel.append('Provider', provider);
    const originLabel = element('label'); originLabel.append('Existing account', origin);
    const remember = element('label');
    remember.className = 'confirm';
    const checkbox = element('input'); checkbox.type = 'checkbox';
    remember.append(checkbox, 'Save this exact printed account match for future paper bills');
    const submit = element('button', draft.issuer === 'starlink' ? 'Match an existing bill' : 'Match and import');
    submit.type = 'submit';
    form.append(
      element('h3', 'Match the printed account'),
      providerLabel, originLabel, field('Printed account number', 'printed', 'text', '', true),
      element('h3', 'Check against the original'),
      field('Invoice or statement number', 'reference', 'text', draft.reference),
      field('Issued on', 'issued', 'date', draft.issued_on, true),
      field('Due on', 'due', 'date', draft.due_on),
      field('Billing period starts', 'start', 'date', draft.period?.start),
      field('Billing period ends', 'end', 'date', shiftedDay(draft.period?.end_exclusive, -1)),
      field('Amount due (USD)', 'amount', 'text', draft.amount_due_minor == null ? '' : (draft.amount_due_minor / 100).toFixed(2), true),
      remember, submit,
    );
    form.addEventListener('submit', async event => {
      event.preventDefault();
      try {
        const values = new FormData(form);
        const get = name => String(values.get(name) ?? '').trim();
        if (Boolean(get('start')) !== Boolean(get('end'))) throw new Error('Enter both printed billing period dates.');
        if (!window.confirm('Confirm the printed account, dates and amount match the original PDF.')) return;
        await this.#decide(row.id, {
          action: 'import',
          origin_id: origin.value,
          printed_account: get('printed'),
          remember_account: checkbox.checked,
          draft: {
            issuer: provider.value, reference: get('reference') || null, issued_on: get('issued'),
            due_on: get('due') || null, amount_due_minor: amountMinor(get('amount')),
            period: get('start') ? { start: get('start'), end_exclusive: shiftedDay(get('end'), 1) } : null,
          },
        }, submit, signal);
      } catch (error) { this.#error(error, signal); }
    });
    return form;
  }

  async #decide(id, body, control, signal) {
    control.disabled = true;
    try {
      const row = await this.#request(`${base}/reviews/${id}/review`, signal, { body });
      this.#queueView = undefined;
      await this.#show(row, signal);
    } catch (error) {
      this.#error(error, signal);
      control.disabled = false;
    }
  }
}

customElements.define(panel, UtilitiesMailReview);
