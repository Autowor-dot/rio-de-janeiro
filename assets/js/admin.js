/* ==========================================================================
   Rio de Janeiro — Event Management, Ticketing & Orders Dashboard
   --------------------------------------------------------------------------
   Uses RIO_AUTH (server-verified session cookie) and RIO_STORE (calls the
   same-origin ticketing API backed by the shared SQLite database).

   Included sections:
     overview  — verified revenue, inventory, orders and system status
     events    — create / edit / publish / unpublish / delete events
     create    — event form with ticket categories
     tickets   — live inventory: price, total, sold, reserved, remaining
     orders    — all orders with search, filters and individual ticket view
     manual    — complimentary or payment-required admin orders
     links     — unique public event URLs and QR codes
     settings  — official business info and server payment status
   ========================================================================== */
(async function () {
  'use strict';

  if (!window.RIO_AUTH || !window.RIO_STORE) return;
  const authUser = await window.RIO_AUTH.requireAuth('admin-dashboard.html');
  if (!authUser || !authUser.authenticated) return;

  window.addEventListener('rio:unauthorized', () => {
    window.location.replace('admin-login.html?next=admin-dashboard.html');
  });

  const store = window.RIO_STORE;
  const qrLib = window.RIO_QR;
  const content = window.RIO_CONTENT || {};
  const contact = content.contact || {};

  const $ = (s, root = document) => root.querySelector(s);
  const $$ = (s, root = document) => Array.from(root.querySelectorAll(s));

  const VIEW_TITLES = {
    overview: ['Overview', 'Ticketing and events at a glance'],
    events: ['Manage Events', 'Search, publish and maintain your events'],
    create: ['Create Event', 'Build an event with ticket categories and public details'],
    tickets: ['Ticket Categories', 'Prices, quantities, sales and reservations'],
    orders: ['Orders', 'Online and admin-created orders with verified payment status'],
    manual: ['Manual Order', 'Place complimentary or payment-required orders for customers'],
    links: ['Event Links & QR Codes', 'Unique public URLs and downloadable QR codes'],
    settings: ['Settings', 'Business defaults and server payment status'],
  };

  const ORDER_STATUSES = ['pending', 'processing', 'completed', 'failed', 'cancelled', 'expired', 'reversed'];

  let events = [];
  let settings = store.getSettingsSync();
  let overview = null;
  let currentView = 'overview';
  let eventFilter = 'all';
  let searchQuery = '';
  let editingId = null;
  let posterDataUrl = '';
  let selectedQrId = null;
  let confirmResolver = null;
  let toastTimer = null;

  // inventory state
  let invEventId = null;
  let invCategories = [];
  let invRequestSeq = 0;

  // orders state
  let ordersList = [];
  let ordersLoadedOnce = false;
  let orderQuery = '';
  let orderStatus = 'all';
  let orderKind = 'all';
  let orderSearchTimer = null;
  let openOrder = null;

  // manual order state
  let moMode = 'complimentary';
  let savingEvent = false;
  // order-detail live refresh (pending / processing orders only)
  let orderPollTimer = null;

  function escapeHTML(str) {
    return String(str ?? '').replace(/[&<>"']/g, (ch) => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
    }[ch]));
  }

  function notify(message, isError) {
    const toast = $('#adm-toast');
    if (!toast) return;
    toast.textContent = message;
    toast.classList.toggle('adm-toast--error', Boolean(isError));
    toast.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { toast.hidden = true; }, 4600);
  }

  function confirmAction(title, message) {
    const modal = $('#confirm-modal');
    $('#confirm-title').textContent = title;
    $('#confirm-message').textContent = message;
    modal.hidden = false;
    $('#confirm-ok').focus();
    return new Promise((resolve) => { confirmResolver = resolve; });
  }

  function closeConfirm(result) {
    $('#confirm-modal').hidden = true;
    if (confirmResolver) {
      confirmResolver(result);
      confirmResolver = null;
    }
  }

  function statusInfo(e) {
    if (e.status !== 'published') return { key: 'draft', label: 'Draft', className: 'badge--draft' };
    const isPast = Boolean(e.archiveAsPast) || (e.date && e.date < store.todayISO());
    return isPast
      ? { key: 'past', label: 'Past · Published', className: 'badge--past' }
      : { key: 'upcoming', label: 'Upcoming · Published', className: 'badge--upcoming' };
  }

  function orderStatusInfo(status) {
    const map = {
      pending: ['Pending', 'ostatus--pending'],
      processing: ['Processing', 'ostatus--processing'],
      completed: ['Completed', 'ostatus--completed'],
      failed: ['Failed', 'ostatus--failed'],
      cancelled: ['Cancelled', 'ostatus--cancelled'],
      expired: ['Expired', 'ostatus--expired'],
      reversed: ['Reversed', 'ostatus--reversed'],
    };
    const [label, cls] = map[status] || [String(status || 'Unknown'), 'ostatus--unknown'];
    return `<span class="ostatus ${cls}"><i></i>${escapeHTML(label)}</span>`;
  }

  function posterFor(e) {
    return e.poster || 'assets/images/hero.webp';
  }

  function timeRange(e) {
    return [e.startTime, e.endTime].filter(Boolean).join(' – ') || '—';
  }

  function eventDateLabel(e) {
    return store.formatDateLabel(e.date) || 'Date not set';
  }

  function toggleSidebar(force) {
    const shell = $('#admin-shell');
    const btn = $('#admin-sidebar-toggle');
    const open = force === undefined ? !shell.classList.contains('is-sidebar-open') : force;
    shell.classList.toggle('is-sidebar-open', open);
    btn.setAttribute('aria-expanded', String(open));
  }

  /* ------------------------------------------------------------------------
     View routing (hash-based so refresh keeps the active section)
     ------------------------------------------------------------------------ */
  function go(view) {
    if (!VIEW_TITLES[view]) view = 'overview';
    if (location.hash.replace('#', '') === view) switchView(view);
    else location.hash = view;
  }

  function switchView(view) {
    currentView = VIEW_TITLES[view] ? view : 'overview';
    $$('.admin-view').forEach((section) => { section.hidden = section.id !== `view-${currentView}`; });
    $$('.sidebar-link[data-view]').forEach((link) => {
      const active = link.dataset.view === currentView;
      link.classList.toggle('is-active', active);
      if (active) link.setAttribute('aria-current', 'page');
      else link.removeAttribute('aria-current');
    });
    const [title, sub] = VIEW_TITLES[currentView];
    $('#topbar-title').textContent = title;
    document.title = `${title} | Rio de Janeiro Event Management`;
    const eyebrow = $('.topbar-eyebrow');
    if (sub && eyebrow) eyebrow.textContent = sub;
    toggleSidebar(false);
    window.scrollTo({ top: 0, behavior: 'instant' });

    if (currentView === 'links') renderQrPanel();
    if (currentView === 'tickets') loadInventory();
    if (currentView === 'orders') loadOrders();
    if (currentView === 'manual') renderManualForm();
    if (currentView === 'overview') renderOverview();
  }

  /* ------------------------------------------------------------------------
     Data refresh
     ------------------------------------------------------------------------ */
  async function refresh() {
    events = await store.listAdminEvents();
    settings = await store.getSettings();
    try { overview = await store.getAdminOverview(); } catch (_) { overview = null; }
    renderSystemStatus();
    renderOverview();
    renderEventsTable();
    renderLinks();
    renderSettings();
    if (currentView === 'tickets') await loadInventory();
    if (currentView === 'orders') await loadOrders();
    if (currentView === 'manual') renderManualForm();
  }

  async function refreshEventsOnly() {
    events = await store.listAdminEvents();
    renderOverview();
    renderEventsTable();
    renderLinks();
  }

  function overviewStats() {
    return (overview && overview.stats) || {
      eventsTotal: events.length, eventsPublished: events.filter((e) => e.status === 'published').length,
      categoriesTotal: 0, inventoryTotal: 0, ticketsSold: 0, ticketsReserved: 0, ticketsRemaining: 0,
      verifiedRevenueTZS: 0, paidOrders: 0, pendingOrders: 0, complimentaryOrders: 0,
      ticketsIssued: 0, complimentaryTickets: 0, ticketsCheckedIn: 0, ordersTotal: 0,
      testOrders: 0, testRevenueTZS: 0, testTicketsIssued: 0, testTicketsCheckedIn: 0,
    };
  }

  function renderSystemStatus() {
    const s = overviewStats();
    const enabled = Boolean(overview && overview.paymentsEnabled);
    const mode = (overview && overview.snippeMode) || 'unconfigured';
    const webhookOk = Boolean(overview && overview.webhookConfigured);
    const webhookUrl = (overview && overview.webhookUrl) || '';
    const baseUrl = (overview && overview.publicBaseUrl) || '';
    const holdSeconds = (overview && overview.holdSeconds) || store.getConfigSync().holdSeconds || 720;

    // sidebar badge
    const badgeLabel = $('#system-badge-label');
    const footNote = $('#system-foot-note');
    if (badgeLabel) {
      badgeLabel.textContent = enabled
        ? (mode === 'live' ? 'Payments Live · Snippe' : 'Payments Sandbox · Snippe')
        : 'Payments Simulated (Pre-Snippe)';
    }
    if (footNote) {
      footNote.textContent = enabled
        ? (mode === 'live'
          ? 'Shared server database. Live Snippe payments are switched on.'
          : 'Shared server database. Snippe sandbox mode — no real money is collected.')
        : 'Shared server database. Simulated payments are on until Snippe is connected; complimentary tickets and check-in work normally.';
    }

    let notice;
    if (enabled && webhookOk) {
      notice = `<div class="admin-notice admin-notice--gold"><strong>Online payments are ENABLED via Snippe (${escapeHTML(mode)} mode).</strong> Payments are verified server-side and tickets are issued only after verified completion.${mode !== 'live' ? ' This is sandbox mode — no real money is collected.' : ''} Webhook endpoint: <code>${escapeHTML(webhookUrl)}</code></div>`;
    } else if (enabled && !webhookOk) {
      notice = `<div class="admin-notice"><strong>Online payments are enabled (${escapeHTML(mode)} mode), but the webhook signing secret is not configured.</strong> Payments can only be confirmed by server-side status checks; set <code>SNIPPE_WEBHOOK_SECRET</code> and register the webhook to receive instant confirmations.</div>`;
    } else {
      notice = `<div class="admin-notice"><strong>Payments are simulated on this server until Snippe is connected.</strong> Purchases complete instantly and update sold, remaining and simulated revenue. Verified Revenue only counts Snippe-verified payments. Payment-required manual orders are refused; complimentary manual orders, orders, inventory and check-in work normally.</div>`;
    }
    const wrap = $('#overview-system');
    if (wrap) wrap.innerHTML = notice;

    const sys = $('#settings-system');
    if (sys) {
      const row = (label, value) => `<div><dt>${label}</dt><dd>${value}</dd></div>`;
      sys.innerHTML = `<dl class="sys-dl">
        ${row('Online payments (Snippe)', enabled ? `<span class="sys-ok">Enabled</span>` : `<span class="sys-off">Not configured</span>`)}
        ${row('Snippe mode', `<strong>${escapeHTML(mode)}</strong>${mode === 'sandbox' ? ' — test keys, no real money collected' : mode === 'live' ? ' — live keys, real payments' : ''}`)}
        ${row('Webhook signing secret', webhookOk ? '<span class="sys-ok">Configured on server</span>' : '<span class="sys-off">Missing — set SNIPPE_WEBHOOK_SECRET</span>')}
        ${row('Webhook endpoint', webhookUrl ? `<code>${escapeHTML(webhookUrl)}</code>` : 'Not set — configure PUBLIC_BASE_URL (public HTTPS URL)')}
        ${row('Public base URL', baseUrl ? `<code>${escapeHTML(baseUrl)}</code>` : 'Not set — derived from the request while testing locally')}
        ${row('Reservation hold', `${Math.round(Number(holdSeconds) / 60)} minutes (payment request time plus a short grace period)`)}
        ${row('Automatic email / WhatsApp delivery', '<span class="sys-off">Not configured</span> — customers download tickets from the confirmation page. No email or WhatsApp message is sent automatically.')}
        ${row('Events summary', `${s.eventsTotal} total · ${s.eventsPublished} published`)}
      </dl>`;
    }
  }

  function renderOverview() {
    const s = overviewStats();
    $('#overview-stats').innerHTML = [
      ['Verified Revenue', store.formatTZS(s.verifiedRevenueTZS), 'Completed paid orders only · excl. complimentary'],
      ['Paid Orders', s.paidOrders, 'Payment verified by Snippe'],
      ['Complimentary Orders', s.complimentaryOrders, 'Admin-issued · TZS 0 charged'],
      ['Pending Payments', s.pendingOrders, 'Reserved while customers pay'],
      ['Tickets Sold', s.ticketsSold, `${s.ticketsIssued} tickets issued in total`],
      ['Tickets Reserved', s.ticketsReserved, 'Held by pending payment requests'],
      ['Tickets Remaining', s.ticketsRemaining, 'Available for sale now'],
      ['Checked In', s.ticketsCheckedIn, `of ${s.ticketsIssued} issued tickets`],
      ['Simulated Orders', s.testOrders || 0, 'Pre-Snippe · excluded from verified revenue'],
      ['Simulated Revenue', store.formatTZS(s.testRevenueTZS || 0), 'Pre-Snippe simulation · not Snippe-verified'],
      ['Simulated Tickets', s.testTicketsIssued || 0, 'Simulated tickets generated'],
      ['Simulated Tickets Checked In', s.testTicketsCheckedIn || 0, 'Simulated scans only · separate from real check-ins'],
    ].map(([label, num, note]) => `
      <div class="stat-tile">
        <div class="stat-label">${label}</div>
        <div class="stat-num">${escapeHTML(String(num))}</div>
        <div class="stat-note">${escapeHTML(String(note))}</div>
      </div>`).join('');

    const evWrap = $('#overview-events');
    if (evWrap) {
      const evStats = (overview && overview.events) || [];
      const totals = (overview && overview.eventTotals) || null;
      if (!evStats.length) {
        evWrap.innerHTML = emptyState('No published events yet', 'Published events will appear here with their own capacity, sales and revenue figures.');
      } else {
        evWrap.innerHTML = `<div class="event-stats-grid">${evStats.map((es) => `
          <article class="event-stat-card">
            <header class="event-stat-head"><h3>${escapeHTML(es.title)}</h3><span>${escapeHTML(store.formatDateLabel(es.date) || 'Date to be announced')}</span></header>
            <div class="event-stat-main"><strong>${escapeHTML(es.sold)} / ${escapeHTML(es.capacity)}</strong><span>sold · ${escapeHTML(es.salesPerformancePct)}% of capacity</span></div>
            <div class="event-stat-bar" aria-hidden="true"><span style="width:${Math.max(0, Math.min(100, Number(es.salesPerformancePct) || 0))}%"></span></div>
            <dl class="event-stat-dl">
              <div><dt>Remaining</dt><dd>${escapeHTML(es.remaining)}</dd></div>
              <div><dt>Reserved</dt><dd>${escapeHTML(es.reserved)}</dd></div>
              <div><dt>Revenue</dt><dd>${escapeHTML(store.formatTZS(es.revenueTZS))}</dd></div>
              <div><dt>Successful payments</dt><dd>${escapeHTML(es.successfulPayments)}</dd></div>
              <div><dt>Pending</dt><dd>${escapeHTML(es.pendingPayments)}</dd></div>
              <div><dt>Failed / cancelled</dt><dd>${escapeHTML(es.failedPayments)}</dd></div>
              <div><dt>Simulated tickets</dt><dd>${escapeHTML(es.testTicketsIssued)} <span class="kind-badge kind-badge--comp">SIMULATED</span></dd></div>
              <div><dt>Simulated revenue</dt><dd>${escapeHTML(store.formatTZS(es.simulatedRevenueTZS || 0))}</dd></div>
            </dl>
          </article>`).join('')}</div>
        ${totals ? `<p class="od-note" style="margin-top:1rem">All published events: <b>${escapeHTML(totals.sold)} sold</b> · ${escapeHTML(totals.remaining)} remaining · ${escapeHTML(totals.reserved)} reserved · revenue <b>${escapeHTML(store.formatTZS(totals.revenueTZS))}</b> · simulated revenue <b>${escapeHTML(store.formatTZS(totals.simulatedRevenueTZS || 0))}</b> (pre-Snippe; excluded from verified revenue).</p>` : ''}`;
      }
    }

    const recentWrap = $('#overview-recent');
    if (!events.length) {
      recentWrap.innerHTML = emptyState(
        'No events yet',
        'Create your first event to generate a unique public URL and QR code. Draft events remain private until you publish them.'
      ) + `<div style="text-align:center"><button type="button" class="adm-btn adm-btn--gold" data-go="create">Create Your First Event</button></div>`;
      return;
    }

    recentWrap.innerHTML = `<div class="admin-table-wrap"><table class="admin-table">
      <thead><tr><th>Event</th><th>Date &amp; Time</th><th>Status</th><th>Inventory</th><th>Actions</th></tr></thead>
      <tbody>${events.slice(0, 5).map((e) => {
        const st = statusInfo(e);
        const cats = e.tickets || [];
        const remaining = cats.reduce((n, t) => n + (t.active === false ? 0 : Number(t.remaining) || 0), 0);
        const sold = cats.reduce((n, t) => n + (Number(t.sold) || 0), 0);
        return `<tr>
          <td data-label="Event"><div class="cell-event"><img class="event-thumb" src="${escapeHTML(posterFor(e))}" alt="" loading="lazy"><div><span class="cell-title">${escapeHTML(e.title)}</span><span class="cell-sub">${escapeHTML(e.category || 'Event')} · ${escapeHTML(e.venue || '')}</span></div></div></td>
          <td data-label="Date &amp; Time">${escapeHTML(eventDateLabel(e))}<span class="cell-sub">${escapeHTML(timeRange(e))}</span></td>
          <td data-label="Status"><span class="badge ${st.className}"><i></i>${st.label}</span></td>
          <td data-label="Inventory"><span class="cell-title">${sold} sold</span><span class="cell-sub">${remaining} remaining · ${cats.length} ${cats.length === 1 ? 'category' : 'categories'}</span></td>
          <td data-label="Actions" class="cell-actions"><div class="cell-actions">
            <button type="button" class="adm-btn adm-btn--outline adm-btn--sm" data-edit="${escapeHTML(e.id)}">Edit</button>
            <button type="button" class="adm-btn adm-btn--ghost adm-btn--sm" data-qr="${escapeHTML(e.id)}">Link &amp; QR</button>
          </div></td>
        </tr>`;
      }).join('')}</tbody>
    </table></div>`;
  }

  function emptyState(title, text) {
    return `<div class="admin-empty">
      <svg class="admin-empty-mark" viewBox="0 0 96 96" fill="none" aria-hidden="true">
        <path d="M48 6 90 30v36L48 90 6 66V30L48 6Z" stroke="currentColor" stroke-width="1"/>
        <path d="M48 18 78 35v26L48 78 18 61V35L48 18Z" stroke="currentColor" stroke-width=".6" opacity=".55"/>
        <path d="M32 56V40l16-9 16 9v16l-16 9-16-9Z" stroke="currentColor" stroke-width="1.2"/>
      </svg>
      <h3>${escapeHTML(title)}</h3>
      <p>${escapeHTML(text)}</p>
    </div>`;
  }

  /* ------------------------------------------------------------------------
     Manage events table
     ------------------------------------------------------------------------ */
  function filteredEvents() {
    const q = searchQuery.trim().toLowerCase();
    return events.filter((e) => {
      const st = statusInfo(e);
      if (eventFilter === 'draft' && e.status !== 'draft') return false;
      if (eventFilter === 'published' && e.status !== 'published') return false;
      if (eventFilter === 'upcoming' && (e.status !== 'published' || st.key !== 'upcoming')) return false;
      if (eventFilter === 'past' && (e.status !== 'published' || st.key !== 'past')) return false;
      if (!q) return true;
      return [e.title, e.venue, e.category, e.description, e.id]
        .some((v) => String(v || '').toLowerCase().includes(q));
    });
  }

  function renderEventsTable() {
    const wrap = $('#events-table-wrap');
    const list = filteredEvents();
    if (!list.length) {
      wrap.innerHTML = events.length
        ? emptyState('No matching events', 'Try a different search term or filter to see your events.')
        : emptyState('No events to manage', 'Create an event, assign ticket categories and publish it when ready.');
      return;
    }

    wrap.innerHTML = `<div class="admin-table-wrap"><table class="admin-table">
      <thead><tr><th>Event</th><th>Date &amp; Time</th><th>Status</th><th>Ticket Categories</th><th>Actions</th></tr></thead>
      <tbody>${list.map((e) => {
        const st = statusInfo(e);
        const cats = e.tickets || [];
        const activeCats = cats.filter((t) => t.active !== false);
        const totalQty = activeCats.reduce((s, t) => s + (Number(t.quantity) || 0), 0);
        const sold = cats.reduce((s, t) => s + (Number(t.sold) || 0), 0);
        return `<tr>
          <td data-label="Event"><div class="cell-event">
            <img class="event-thumb" src="${escapeHTML(posterFor(e))}" alt="" loading="lazy">
            <div><span class="cell-title">${escapeHTML(e.title)}</span><span class="cell-sub">${escapeHTML(e.category || 'Event')} · /event.html?id=${escapeHTML(e.id)}</span></div>
          </div></td>
          <td data-label="Date &amp; Time">${escapeHTML(store.formatDateLabel(e.date) || '—')}<span class="cell-sub">${escapeHTML(timeRange(e))}</span></td>
          <td data-label="Status"><span class="badge ${st.className}"><i></i>${st.label}</span></td>
          <td data-label="Ticket Categories">${activeCats.length} active ${activeCats.length === 1 ? 'category' : 'categories'}<span class="cell-sub">${totalQty} total qty · ${sold} sold</span></td>
          <td data-label="Actions" class="cell-actions"><div class="cell-actions">
            <button type="button" class="adm-btn adm-btn--outline adm-btn--sm" data-edit="${escapeHTML(e.id)}">Edit</button>
            <button type="button" class="adm-btn adm-btn--ghost adm-btn--sm" data-preview="${escapeHTML(e.id)}">Preview</button>
            <button type="button" class="adm-btn adm-btn--ghost adm-btn--sm" data-toggle-status="${escapeHTML(e.id)}">${e.status === 'published' ? 'Unpublish' : 'Publish'}</button>
            <button type="button" class="adm-btn adm-btn--ghost adm-btn--sm" data-qr="${escapeHTML(e.id)}">Link / QR</button>
            <button type="button" class="adm-btn adm-btn--danger adm-btn--sm" data-delete="${escapeHTML(e.id)}">Delete</button>
          </div></td>
        </tr>`;
      }).join('')}</tbody>
    </table></div>`;
  }

  /* ------------------------------------------------------------------------
     Ticket categories / live inventory manager
     ------------------------------------------------------------------------ */
  function inventoryEvent() {
    return events.find((e) => e.id === invEventId) || null;
  }

  async function loadInventory() {
    const seq = ++invRequestSeq;
    const wrap = $('#tickets-overview');
    const select = $('#inv-event-select');
    if (!events.length) {
      invCategories = [];
      if (select) select.innerHTML = '';
      $('#inv-summary').innerHTML = '';
      wrap.innerHTML = emptyState('No events yet', 'Create an event to add ticket categories such as Normal, VIP or VVIP with your own TZS prices and quantities.') +
        `<div style="text-align:center"><button type="button" class="adm-btn adm-btn--gold" data-go="create">Create Event</button></div>`;
      return;
    }
    if (!invEventId || !events.some((e) => e.id === invEventId)) {
      invEventId = events[0].id;
    }
    if (select) {
      select.innerHTML = events.map((e) => `<option value="${escapeHTML(e.id)}"${e.id === invEventId ? ' selected' : ''}>${escapeHTML(e.title)}${e.status === 'draft' ? ' (Draft)' : ''}</option>`).join('');
    }
    if (!invCategories.length) wrap.innerHTML = '<div class="admin-loading"><span class="confirm-spinner" aria-hidden="true"></span> Loading inventory…</div>';
    let cats;
    try {
      cats = await store.listCategories(invEventId);
    } catch (err) {
      if (seq !== invRequestSeq) return;
      wrap.innerHTML = `<div class="admin-notice">Could not load inventory: ${escapeHTML(err.message || 'Server error')}</div>`;
      return;
    }
    if (seq !== invRequestSeq) return;
    invCategories = cats;
    renderInventory();
  }

  function renderInventory() {
    const wrap = $('#tickets-overview');
    const ev = inventoryEvent();
    const cats = invCategories;
    const totals = cats.reduce((acc, c) => {
      acc.qty += Number(c.quantity) || 0;
      acc.sold += Number(c.sold) || 0;
      acc.reserved += Number(c.reserved) || 0;
      acc.revenue += Number(c.revenueTZS) || 0;
      return acc;
    }, { qty: 0, sold: 0, reserved: 0, revenue: 0 });
    const remaining = Math.max(0, totals.qty - totals.sold - totals.reserved);
    $('#inv-summary').innerHTML = ev ? `
      <span><b>${escapeHTML(ev.title)}</b></span>
      <span>Total <b>${totals.qty}</b></span>
      <span>Sold <b>${totals.sold}</b></span>
      <span>Reserved <b>${totals.reserved}</b></span>
      <span>Remaining <b>${remaining}</b></span>
      <span>Sold value <b>${escapeHTML(store.formatTZS(totals.revenue))}</b></span>` : '';

    if (!cats.length) {
      wrap.innerHTML = emptyState('No ticket categories for this event', 'Use “+ Add Category” to create a category with its price and total available quantity.');
      return;
    }

    wrap.innerHTML = `<div class="admin-notice">
      <strong>Inventory rules enforced by the server:</strong> sold increases only when a payment is verified (or a complimentary order is issued); reserved is held while a customer pays and released automatically if the payment fails, is cancelled or expires. Total available can never be set below <b>sold + reserved</b>. Categories with any sales, reservations or order history cannot be removed — hide them instead.
    </div>
    <div class="admin-table-wrap"><table class="admin-table inv-table">
      <thead><tr><th>Category</th><th>Price (TZS)</th><th>Total Available</th><th>Sold</th><th>Reserved</th><th>Remaining</th><th>Sold Value</th><th>Status</th><th>Actions</th></tr></thead>
      <tbody>${cats.map((c) => {
        const floor = (Number(c.sold) || 0) + (Number(c.reserved) || 0);
        const hidden = c.active === false;
        const oversold = (Number(c.sold) || 0) > (Number(c.quantity) || 0);
        const badges = [];
        if (hidden) badges.push('<span class="badge badge--draft"><i></i>Hidden</span>');
        else badges.push('<span class="badge badge--published"><i></i>On Sale</span>');
        if (c.salesClosed) badges.push('<span class="badge badge--past"><i></i>Sales Closed</span>');
        if (oversold) badges.push('<span class="badge badge--danger"><i></i>Oversold Exception</span>');
        return `<tr data-inv-row="${escapeHTML(c.id)}" class="${hidden ? 'is-hidden-cat' : ''}">
          <td data-label="Category"><span class="cell-title">${escapeHTML(c.name)}</span><span class="cell-sub">${escapeHTML(c.description || 'No description')}${c.salesCloseDate ? ` · closes ${escapeHTML(store.formatDateLabel(c.salesCloseDate))}` : ''}</span></td>
          <td data-label="Price (TZS)"><input class="inv-input" type="number" min="0" step="1" inputmode="numeric" data-inv-price="${escapeHTML(c.id)}" value="${Number(c.priceTZS) || 0}" aria-label="Price in TZS for ${escapeHTML(c.name)}"></td>
          <td data-label="Total Available"><input class="inv-input" type="number" min="${floor}" step="1" inputmode="numeric" data-inv-qty="${escapeHTML(c.id)}" value="${Number(c.quantity) || 0}" aria-label="Total available for ${escapeHTML(c.name)}"><span class="cell-sub">min ${floor} (sold + reserved)</span></td>
          <td data-label="Sold"><span class="cell-title">${Number(c.sold) || 0}</span></td>
          <td data-label="Reserved"><span class="cell-title">${Number(c.reserved) || 0}</span></td>
          <td data-label="Remaining"><span class="cell-title">${Number(c.remaining) || 0}</span></td>
          <td data-label="Sold Value">${escapeHTML(store.formatTZS(c.revenueTZS))}</td>
          <td data-label="Status"><div class="inv-badges">${badges.join('')}</div></td>
          <td data-label="Actions" class="cell-actions"><div class="cell-actions">
            <button type="button" class="adm-btn adm-btn--gold adm-btn--sm" data-inv-save="${escapeHTML(c.id)}">Save</button>
            <button type="button" class="adm-btn adm-btn--outline adm-btn--sm" data-inv-edit="${escapeHTML(c.id)}">Edit</button>
            <button type="button" class="adm-btn adm-btn--ghost adm-btn--sm" data-inv-toggle="${escapeHTML(c.id)}">${hidden ? 'Show' : 'Hide'}</button>
            <button type="button" class="adm-btn adm-btn--danger adm-btn--sm" data-inv-remove="${escapeHTML(c.id)}">Remove</button>
          </div></td>
        </tr>`;
      }).join('')}</tbody>
    </table></div>`;
  }

  function findInvCategory(id) {
    return invCategories.find((c) => c.id === id) || null;
  }

  async function saveInventoryRow(id) {
    const row = document.querySelector(`[data-inv-row="${CSS.escape(id)}"]`);
    const cat = findInvCategory(id);
    if (!row || !cat) return;
    const priceRaw = $('[data-inv-price]', row).value.trim();
    const qtyRaw = $('[data-inv-qty]', row).value.trim();
    const price = priceRaw === '' ? NaN : Number(priceRaw);
    const qty = qtyRaw === '' ? NaN : Number(qtyRaw);
    if (!Number.isInteger(price) || price < 0) { notify('Enter a valid price in TZS (0 or more, whole shillings).', true); return; }
    if (!Number.isInteger(qty) || qty < 0) { notify('Enter a valid total available quantity (0 or more).', true); return; }
    const btn = $(`[data-inv-save="${CSS.escape(id)}"]`, row);
    if (btn) { btn.disabled = true; btn.textContent = 'Saving…'; }
    try {
      await store.updateCategory(id, { priceTZS: price, quantity: qty });
      notify(`“${cat.name}” updated: ${store.formatTZS(price)} · ${qty} total available.`);
      await refreshEventsOnly();
      await loadInventory();
    } catch (err) {
      notify(err.message || 'Could not update inventory.', true);
      await refreshEventsOnly();
      await loadInventory();
    }
  }

  async function toggleInventoryCategory(id) {
    const cat = findInvCategory(id);
    if (!cat) return;
    const hide = cat.active !== false;
    try {
      await store.updateCategory(id, { active: !hide });
      notify(hide ? `“${cat.name}” hidden from public sale. Existing orders and tickets are unaffected.` : `“${cat.name}” is now visible for sale.`);
      await refreshEventsOnly();
      await loadInventory();
    } catch (err) {
      notify(err.message || 'Could not update category visibility.', true);
    }
  }

  async function removeInventoryCategory(id) {
    const cat = findInvCategory(id);
    if (!cat) return;
    const ok = await confirmAction('Remove ticket category?', `Remove “${cat.name}” from this event? This is only allowed when it has no sales, reservations or order history. This cannot be undone.`);
    if (!ok) return;
    try {
      await store.deleteCategory(id);
      notify(`“${cat.name}” removed.`);
      await refreshEventsOnly();
      await loadInventory();
    } catch (err) {
      notify(err.message || 'This category cannot be removed.', true);
    }
  }

  function openCategoryModal(cat) {
    const modal = $('#category-modal');
    const form = $('#category-form');
    const ev = inventoryEvent();
    if (!ev) { notify('Create an event before adding ticket categories.', true); return; }
    form.dataset.categoryId = cat ? cat.id : '';
    $('#category-modal-title').textContent = cat ? 'Edit Ticket Category' : 'Add Ticket Category';
    $('#category-modal-event').textContent = `${ev.title}${cat ? ' · changing total cannot go below sold + reserved' : ''}`;
    $('#cat-name').value = cat ? cat.name : '';
    $('#cat-desc').value = cat ? (cat.description || '') : '';
    $('#cat-price').value = cat ? Number(cat.priceTZS) : '';
    $('#cat-qty').value = cat ? Number(cat.quantity) : '';
    $('#cat-close').value = cat ? (cat.salesCloseDate || '') : '';
    $('#cat-active').checked = cat ? cat.active !== false : true;
    $('#cat-active-field').hidden = !cat;
    const floor = cat ? (Number(cat.sold) || 0) + (Number(cat.reserved) || 0) : 0;
    $('#cat-qty').min = String(floor);
    $('#cat-qty-hint').textContent = cat
      ? `Minimum ${floor} (sold ${Number(cat.sold) || 0} + reserved ${Number(cat.reserved) || 0}).`
      : 'Total tickets available for sale in this category.';
    $('#category-error').classList.remove('is-visible');
    $('#category-error').innerHTML = '';
    modal.hidden = false;
    setTimeout(() => $('#cat-name').focus(), 30);
  }

  function closeCategoryModal() {
    $('#category-modal').hidden = true;
  }

  async function submitCategoryForm(e) {
    e.preventDefault();
    const form = $('#category-form');
    const errBox = $('#category-error');
    errBox.classList.remove('is-visible');
    errBox.innerHTML = '';
    const id = form.dataset.categoryId || '';
    const name = $('#cat-name').value.trim();
    const description = $('#cat-desc').value.trim();
    const priceRaw = $('#cat-price').value.trim();
    const qtyRaw = $('#cat-qty').value.trim();
    const salesCloseDate = $('#cat-close').value.trim();
    const price = priceRaw === '' ? NaN : Number(priceRaw);
    const qty = qtyRaw === '' ? NaN : Number(qtyRaw);
    const errors = [];
    if (!name) errors.push('Category name is required.');
    if (!Number.isInteger(price) || price < 0) errors.push('Enter a valid price in TZS (0 or more, whole shillings).');
    if (!Number.isInteger(qty) || qty < 0) errors.push('Enter a valid total available quantity (0 or more).');
    if (errors.length) {
      errBox.innerHTML = `<ul>${errors.map((m) => `<li>${escapeHTML(m)}</li>`).join('')}</ul>`;
      errBox.classList.add('is-visible');
      return;
    }
    const payload = { name, description, priceTZS: price, quantity: qty, salesCloseDate };
    const saveBtn = $('#cat-save');
    saveBtn.disabled = true;
    saveBtn.textContent = 'Saving…';
    try {
      if (id) {
        payload.active = $('#cat-active').checked;
        await store.updateCategory(id, payload);
        notify(`“${name}” updated.`);
      } else {
        await store.addCategory(invEventId, payload);
        notify(`“${name}” added to ${inventoryEvent() ? inventoryEvent().title : 'the event'}.`);
      }
      closeCategoryModal();
      await refreshEventsOnly();
      await loadInventory();
    } catch (err) {
      errBox.innerHTML = `<strong>Could not save category:</strong> ${escapeHTML(err.message || 'Server error')}`;
      errBox.classList.add('is-visible');
    } finally {
      saveBtn.disabled = false;
      saveBtn.textContent = 'Save Category';
    }
  }

  /* ------------------------------------------------------------------------
     Orders
     ------------------------------------------------------------------------ */
  async function loadOrders() {
    const wrap = $('#orders-table-wrap');
    if (!ordersLoadedOnce && wrap) {
      wrap.innerHTML = '<div class="admin-loading"><span class="confirm-spinner" aria-hidden="true"></span> Loading orders…</div>';
    }
    try {
      ordersList = await store.listAdminOrders({
        q: orderQuery.trim(),
        status: orderStatus === 'all' ? '' : orderStatus,
        kind: orderKind === 'all' ? '' : orderKind,
      });
      ordersLoadedOnce = true;
      renderOrdersTable();
    } catch (err) {
      if (wrap) wrap.innerHTML = `<div class="admin-notice">Could not load orders: ${escapeHTML(err.message || 'Server error')}</div>`;
    }
  }

  function orderItemsText(o) {
    const items = o.items || [];
    if (!items.length) return '—';
    return items.map((it) => `${it.qty} × ${it.categoryName}`).join('<br>');
  }

  function orderTicketCount(o) {
    return (o.items || []).reduce((n, it) => n + (Number(it.qty) || 0), 0);
  }

  function renderOrdersTable() {
    const wrap = $('#orders-table-wrap');
    if (!wrap) return;
    if (!ordersList.length) {
      const filtered = orderQuery.trim() || orderStatus !== 'all' || orderKind !== 'all';
      wrap.innerHTML = filtered
        ? emptyState('No matching orders', 'Try a different search term, status or order type filter.')
        : emptyState('No orders yet', 'Orders appear here as soon as a customer starts an online checkout or you create a manual order.');
      return;
    }
    wrap.innerHTML = `<div class="admin-notice"><strong>${ordersList.length} ${ordersList.length === 1 ? 'order' : 'orders'} shown.</strong> Only completed payments verified by Snippe (or complimentary orders issued by staff) have valid tickets. Pending orders hold their tickets only until the payment request expires.</div>
    <div class="admin-table-wrap"><table class="admin-table orders-table">
      <thead><tr><th>Order</th><th>Event</th><th>Customer</th><th>Categories &amp; Qty</th><th>Total</th><th>Payment</th><th>Status</th><th>Order Date</th><th>Actions</th></tr></thead>
      <tbody>${ordersList.map((o) => {
        const kindBadge = o.isTest
          ? '<span class="kind-badge kind-badge--comp">Simulated</span>'
          : (o.kind === 'complimentary'
            ? '<span class="kind-badge kind-badge--comp">Complimentary</span>'
            : '<span class="kind-badge">Paid</span>');
        const sourceBadge = o.source === 'admin' ? '<span class="kind-badge kind-badge--admin">Admin</span>' : '';
        const payRef = o.paymentReference ? `<code class="inv-ref">${escapeHTML(o.paymentReference)}</code>` : '—';
        return `<tr data-order-ref="${escapeHTML(o.ref)}">
          <td data-label="Order"><span class="cell-title">${escapeHTML(o.ref)}</span><span class="cell-sub">${kindBadge} ${sourceBadge}</span></td>
          <td data-label="Event"><span class="cell-title">${escapeHTML(o.eventTitle || '—')}</span><span class="cell-sub">${escapeHTML(store.formatDateLabel(o.eventDate))}</span></td>
          <td data-label="Customer"><span class="cell-title">${escapeHTML(o.customerName)}</span><span class="cell-sub">${escapeHTML(o.customerPhone)}${o.customerEmail ? `<br>${escapeHTML(o.customerEmail)}` : ''}</span></td>
          <td data-label="Categories &amp; Qty"><span class="order-items-cell">${orderItemsText(o)}</span><span class="cell-sub">${orderTicketCount(o)} ${orderTicketCount(o) === 1 ? 'ticket' : 'tickets'}</span></td>
          <td data-label="Total"><span class="cell-title">${escapeHTML(store.formatTZS(o.totalTZS))}</span>${o.kind === 'complimentary' ? `<span class="cell-sub">Value ${escapeHTML(store.formatTZS(o.valueTZS))}</span>` : ''}</td>
          <td data-label="Payment"><span class="cell-sub">${o.payment ? escapeHTML(o.payment.providerLabel || 'Snippe') : (o.kind === 'complimentary' ? 'No payment' : '—')}</span>${payRef}</td>
          <td data-label="Status">${orderStatusInfo(o.status)}</td>
          <td data-label="Order Date">${escapeHTML(store.formatDateTime(o.createdAt))}</td>
          <td data-label="Actions" class="cell-actions"><div class="cell-actions">
            <button type="button" class="adm-btn adm-btn--outline adm-btn--sm" data-view-order="${escapeHTML(o.ref)}">View Order</button>
          </div></td>
        </tr>`;
      }).join('')}</tbody>
    </table></div>`;
  }

  function stopOrderPoll() {
    if (orderPollTimer) { clearTimeout(orderPollTimer); orderPollTimer = null; }
  }

  /**
   * While an order modal is open on a pending/processing order, re-check it
   * every few seconds so that a verified webhook (Completed) or an expired
   * hold is reflected without the admin having to close and reopen the modal.
   * Read-only: nothing is issued or confirmed by the browser — the server
   * still decides the status.
   */
  function scheduleOrderPoll(ref) {
    stopOrderPoll();
    orderPollTimer = setTimeout(async () => {
      orderPollTimer = null;
      if ($('#order-modal').hidden || !openOrder || openOrder.ref !== ref) return;
      try {
        const fresh = await store.getAdminOrder(ref);
        if ($('#order-modal').hidden || !openOrder || openOrder.ref !== ref) return;
        const changed = fresh.status !== openOrder.status
          || fresh.updatedAt !== openOrder.updatedAt
          || (fresh.tickets || []).length !== (openOrder.tickets || []).length
          || ((fresh.payment && fresh.payment.status) || '') !== ((openOrder.payment && openOrder.payment.status) || '');
        openOrder = fresh;
        if (changed) {
          renderOrderDetail(fresh);
          loadOrders().catch(() => {});
        } else if (fresh.status === 'pending' || fresh.status === 'processing') {
          scheduleOrderPoll(ref);
        }
      } catch (_) {
        // Network hiccup — keep polling while the modal stays open on this order.
        if (!$('#order-modal').hidden && openOrder && openOrder.ref === ref) scheduleOrderPoll(ref);
      }
    }, 3000);
  }

  function openOrderModalLoading() {
    stopOrderPoll();
    const modal = $('#order-modal');
    modal.hidden = false;
    $('#order-detail').innerHTML = '<div class="admin-loading"><span class="confirm-spinner" aria-hidden="true"></span> Loading order…</div>';
  }

  function closeOrderModal() {
    stopOrderPoll();
    $('#order-modal').hidden = true;
    openOrder = null;
  }

  async function viewOrder(ref) {
    openOrderModalLoading();
    try {
      const o = await store.getAdminOrder(ref);
      if ($('#order-modal').hidden) return;
      openOrder = o;
      renderOrderDetail(o);
    } catch (err) {
      $('#order-detail').innerHTML = `<div class="admin-notice">Could not load order ${escapeHTML(ref)}: ${escapeHTML(err.message || 'Server error')}</div>`;
    }
  }

  function renderOrderDetail(o) {
    const wrap = $('#order-detail');
    if (!wrap) return;
    const isComp = o.kind === 'complimentary';
    const pendingish = o.status === 'pending' || o.status === 'processing';
    const tickets = o.tickets || [];
    const pay = o.payment;
    const notifs = o.notifications || [];

    wrap.innerHTML = `
      <div class="od-head">
        <div>
          <div class="od-ref">${escapeHTML(o.ref)}</div>
          <div class="od-badges">
            ${orderStatusInfo(o.status)}
            ${isComp ? '<span class="kind-badge kind-badge--comp">Complimentary</span>' : '<span class="kind-badge">Paid order</span>'}
            ${o.isTest ? '<span class="kind-badge kind-badge--comp">SIMULATED (PRE-SNIPPE)</span>' : ''}
            <span class="kind-badge ${o.source === 'admin' ? 'kind-badge--admin' : ''}">${o.source === 'admin' ? 'Created by admin' : 'Online checkout'}</span>
          </div>
        </div>
        <div class="od-actions">
          ${pendingish && pay ? '<button type="button" class="adm-btn adm-btn--gold adm-btn--sm" id="od-push">Resend USSD Prompt</button>' : ''}
          <button type="button" class="adm-btn adm-btn--outline adm-btn--sm" id="od-copy-link">Copy Customer Link</button>
          <a class="adm-btn adm-btn--outline adm-btn--sm" href="${escapeHTML(o.confirmationUrl)}" target="_blank" rel="noopener noreferrer">Open Customer View</a>
        </div>
      </div>
      ${o.failureReason ? `<div class="admin-notice"><strong>${escapeHTML(o.failureCode || 'Payment issue')}:</strong> ${escapeHTML(o.failureReason)}</div>` : ''}
      ${o.stockException ? `<div class="admin-notice od-exception"><strong>Stock exception:</strong> ${escapeHTML(o.stockException)}</div>` : ''}

      <div class="od-grid">
        <section class="od-block">
          <h4>Customer</h4>
          <dl class="od-dl">
            <div><dt>Name</dt><dd>${escapeHTML(o.customerName)}</dd></div>
            <div><dt>Phone / WhatsApp</dt><dd>${escapeHTML(o.customerPhone || '—')}</dd></div>
            <div><dt>Email</dt><dd>${escapeHTML(o.customerEmail || '—')}</dd></div>
            <div><dt>Order date</dt><dd>${escapeHTML(store.formatDateTime(o.createdAt))}</dd></div>
            <div><dt>Last updated</dt><dd>${escapeHTML(store.formatDateTime(o.updatedAt))}</dd></div>
          </dl>
        </section>
        <section class="od-block">
          <h4>Event</h4>
          <dl class="od-dl">
            <div><dt>Event</dt><dd>${escapeHTML(o.eventTitle)}</dd></div>
            <div><dt>Date &amp; time</dt><dd>${escapeHTML(store.formatDateLabel(o.eventDate) || '—')}${o.eventStartTime ? ` · ${escapeHTML(o.eventStartTime)}` : ''}</dd></div>
            <div><dt>Venue</dt><dd>${escapeHTML(o.eventVenue || '—')}</dd></div>
            <div><dt>Event ID</dt><dd><code>${escapeHTML(o.eventId)}</code></dd></div>
          </dl>
        </section>
      </div>

      <section class="od-block">
        <h4>Items &amp; Total</h4>
        <div class="admin-table-wrap"><table class="admin-table od-items-table">
          <thead><tr><th>Category</th><th>Qty</th><th>Unit Price</th><th>Line Total</th></tr></thead>
          <tbody>${(o.items || []).map((it) => `<tr>
            <td data-label="Category">${escapeHTML(it.categoryName)}</td>
            <td data-label="Qty">${it.qty}</td>
            <td data-label="Unit Price">${escapeHTML(store.formatTZS(it.unitPriceTZS))}</td>
            <td data-label="Line Total">${escapeHTML(store.formatTZS(it.lineTotalTZS))}</td>
          </tr>`).join('')}</tbody>
        </table></div>
        <div class="od-total-row">
          <span>${isComp ? 'Amount charged (complimentary)' : 'Total'}</span>
          <strong>${escapeHTML(store.formatTZS(o.totalTZS))}</strong>
        </div>
        ${isComp ? `<p class="od-note">Complimentary order — ticket value ${escapeHTML(store.formatTZS(o.valueTZS))} is recorded for reference only and is <b>not</b> included in verified revenue.</p>` : ''}
        ${o.isTest ? `<p class="od-note"><b>Simulated order (pre-Snippe).</b> Counted in sold/remaining for presentation; excluded from verified revenue. Its tickets are checked in separately from genuine tickets.</p>` : ''}
      </section>

      <section class="od-block">
        <h4>Payment</h4>
        ${pay ? `<dl class="od-dl od-dl--cols">
          <div><dt>Provider</dt><dd>${o.isTest ? `${escapeHTML(pay.providerLabel || 'Simulated Payment')} · ${escapeHTML(pay.methodLabel || 'Simulated payment')}` : `${escapeHTML(pay.providerLabel || 'Snippe')} · mobile money`}</dd></div>
          ${o.isTest ? '<div><dt>Order type</dt><dd><b>SIMULATED (PRE-SNIPPE)</b></dd></div>' : ''}
          <div><dt>Payment status</dt><dd>${orderStatusInfo(pay.status)}</dd></div>
          <div><dt>Payment reference</dt><dd><code class="inv-ref">${escapeHTML(pay.reference)}</code></dd></div>
          <div><dt>Amount</dt><dd>${escapeHTML(store.formatTZS(pay.amountTZS))} ${escapeHTML(pay.currency || 'TZS')}</dd></div>
          <div><dt>Paying phone</dt><dd>${escapeHTML(pay.phone || '—')}</dd></div>
          <div><dt>Network (customer hint)</dt><dd>${escapeHTML(pay.networkHint || 'Suggested automatically')}</dd></div>
          <div><dt>Mode</dt><dd>${pay.livemode === true ? 'Live' : pay.livemode === false ? 'Sandbox / test' : 'Unknown'}</dd></div>
          <div><dt>Payment expires</dt><dd>${escapeHTML(store.formatDateTime(pay.expiresAt))}</dd></div>
          <div><dt>Completed</dt><dd>${escapeHTML(store.formatDateTime(pay.completedAt))}</dd></div>
          ${pay.failureCode ? `<div><dt>Failure code</dt><dd><code>${escapeHTML(pay.failureCode)}</code></dd></div>` : ''}
          ${pay.failureReason ? `<div><dt>Failure reason</dt><dd>${escapeHTML(pay.failureReason)}</dd></div>` : ''}
        </dl>` : `<p class="od-note">${isComp ? 'No payment was taken — complimentary order.' : (o.paymentReference ? `Payment reference: <code class="inv-ref">${escapeHTML(o.paymentReference)}</code>` : 'No payment record exists for this order.')}</p>`}
        ${o.holdExpiresAt && pendingish ? `<p class="od-note">Reserved tickets are held until <b>${escapeHTML(store.formatDateTime(o.holdExpiresAt))}</b> (UTC display). If the customer does not approve the prompt, the hold is released automatically and the order becomes expired.</p>` : ''}
      </section>

      <section class="od-block">
        <h4>Tickets ${tickets.length ? `(${tickets.length})` : ''}</h4>
        ${tickets.length ? `<div class="od-tickets">${tickets.map((t) => `
          <article class="od-ticket">
            <div class="od-ticket-qr"><canvas data-order-qr="${escapeHTML(t.verifyUrl)}" role="img" aria-label="QR code for ticket ${escapeHTML(t.id)}"></canvas></div>
            <div class="od-ticket-info">
              <strong>${escapeHTML(t.id)}</strong>
              <span>${escapeHTML(t.categoryName)} ${t.complimentary ? '<em class="kind-badge kind-badge--comp">Complimentary</em>' : ''}${t.isTest ? '<em class="kind-badge kind-badge--comp">SIMULATED</em>' : ''}</span>
              <span>${escapeHTML(t.customerName)}</span>
              <span class="od-ticket-status">${t.status === 'valid' ? '<b class="sys-ok">Valid</b>' : t.status === 'used' ? `Used${t.usedAt ? ` · ${escapeHTML(store.formatDateTime(t.usedAt))}` : ''}${t.usedBy ? ` · by ${escapeHTML(t.usedBy)}` : ''}` : `<b class="sys-off">${escapeHTML(String(t.status).toUpperCase())}</b>`}</span>
              <span class="od-ticket-actions">
                <button type="button" class="adm-btn adm-btn--outline adm-btn--sm" data-od-qr="${escapeHTML(t.id)}">Save QR (PNG)</button>
                <a class="adm-btn adm-btn--ghost adm-btn--sm" href="${escapeHTML(t.verifyUrl)}" target="_blank" rel="noopener noreferrer">Open Check-In</a>
              </span>
            </div>
          </article>`).join('')}</div>` : `<p class="od-note">${pendingish ? 'No tickets yet — tickets are issued automatically once Snippe verifies the payment.' : 'No tickets have been issued for this order.'}</p>`}
      </section>

      <section class="od-block">
        <h4>Delivery &amp; Notifications</h4>
        ${notifs.length ? `<ul class="od-notifs">${notifs.map((n) => `<li><b>${escapeHTML(String(n.channel).toUpperCase())}</b> → ${escapeHTML(n.recipient || '—')}: <code>${escapeHTML(n.status)}</code>${n.detail ? ` — ${escapeHTML(n.detail)}` : ''}</li>`).join('')}</ul>` : '<p class="od-note">No delivery attempts recorded.</p>'}
        <p class="od-note"><strong>Email and WhatsApp delivery services are not configured.</strong> Entries marked <code>not_configured</code> mean nothing was sent — tickets must be downloaded from the customer confirmation page (use “Copy Customer Link” above).</p>
      </section>`;

    // Render QR codes for issued tickets.
    wrap.querySelectorAll('canvas[data-order-qr]').forEach((canvas) => {
      try { qrLib.draw(canvas, canvas.dataset.orderQr, 220); } catch (err) {
        const parent = canvas.parentElement;
        if (parent) parent.innerHTML = `<span class="ticket-qr-error">QR error: ${escapeHTML(err.message)}</span>`;
      }
    });

    $('#od-copy-link')?.addEventListener('click', async () => {
      const ok = await copyText(o.confirmationUrl);
      notify(ok ? 'Customer order link copied. Keep it private — it can be used to view or download the tickets.' : 'Could not copy automatically.', !ok);
    });
    $('#od-push')?.addEventListener('click', async () => {
      const btn = $('#od-push');
      if (btn) { btn.disabled = true; btn.textContent = 'Sending…'; }
      try {
        const updated = await store.pushAdminOrder(o.ref);
        notify('USSD prompt re-sent to the customer. The order stays pending until Snippe verifies the payment.');
        openOrder = updated;
        renderOrderDetail(updated);
        await loadOrders();
      } catch (err) {
        notify(err.message || 'Could not resend the prompt.', true);
        try {
          const fresh = await store.getAdminOrder(o.ref);
          openOrder = fresh;
          renderOrderDetail(fresh);
          await loadOrders();
        } catch (_) { /* keep current detail */ }
      }
    });
    wrap.querySelectorAll('[data-od-qr]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const t = tickets.find((x) => x.id === btn.dataset.odQr);
        if (!t) return;
        try {
          qrLib.download(t.verifyUrl, `rio-ticket-${String(t.id).replace(/[^A-Za-z0-9._-]+/g, '-')}.png`);
        } catch (err) { notify(`Could not save QR: ${err.message}`, true); }
      });
    });

    // Keep the modal in sync while the payment is still waiting for verification.
    if (pendingish) scheduleOrderPoll(o.ref);
    else stopOrderPoll();
  }

  /* ------------------------------------------------------------------------
     Manual order (complimentary / payment-required)
     ------------------------------------------------------------------------ */
  function captureManual() {
    const wrap = $('#mo-form-fields');
    const data = { eventId: null, name: '', phone: '', email: '', network: '', mode: moMode, qtys: {} };
    if (!wrap) return data;
    const sel = $('#mo-event', wrap);
    if (sel) data.eventId = sel.value || null;
    data.name = ($('#mo-name', wrap) || {}).value || '';
    data.phone = ($('#mo-phone', wrap) || {}).value || '';
    data.email = ($('#mo-email', wrap) || {}).value || '';
    data.network = ($('#mo-network', wrap) || {}).value || '';
    const checked = wrap.querySelector('input[name="mo-mode"]:checked');
    if (checked) data.mode = checked.value;
    wrap.querySelectorAll('[data-mo-cat]').forEach((inp) => { data.qtys[inp.dataset.moCat] = inp.value; });
    return data;
  }

  function manualMode() {
    const checked = document.querySelector('input[name="mo-mode"]:checked');
    return checked ? checked.value : moMode;
  }

  function renderManualForm(prefill) {
    const wrap = $('#mo-form-fields');
    if (!wrap) return;
    const pre = prefill || {};
    const cfg = store.getConfigSync();
    if (pre.mode === 'complimentary' || pre.mode === 'payment_required') moMode = pre.mode;

    if (!events.length) {
      wrap.innerHTML = `<div class="admin-panel"><div class="panel-body">${emptyState('No events yet', 'Create an event with ticket categories before placing a manual order.')}<div style="text-align:center"><button type="button" class="adm-btn adm-btn--gold" data-go="create">Create Event</button></div></div></div>`;
      return;
    }
    const selectedId = (pre.eventId && events.some((e) => e.id === pre.eventId)) ? pre.eventId : events[0].id;
    const ev = events.find((e) => e.id === selectedId) || events[0];
    const cats = (ev.tickets || []).filter((t) => t.active !== false);
    const networks = cfg.networks || [];
    const mode = moMode;

    wrap.innerHTML = `
      <div class="form-section">
        <div class="form-section-head">
          <h3>01 · Event &amp; Customer</h3>
          <span>Required fields marked *</span>
        </div>
        <div class="form-section-body form-grid">
          <div class="form-field form-col-full">
            <label class="field-label" for="mo-event">Event <span class="req">*</span></label>
            <select class="field-select" id="mo-event">
              ${events.map((e) => `<option value="${escapeHTML(e.id)}"${e.id === selectedId ? ' selected' : ''}>${escapeHTML(e.title)} — ${escapeHTML(eventDateLabel(e))}${e.status === 'draft' ? ' (Draft)' : ''}${e.archiveAsPast ? ' (Archived)' : ''}</option>`).join('')}
            </select>
            <span class="field-hint">Manual orders can be placed for any event, including drafts and past events. Only visible (not hidden) categories are listed; stock limits still apply per category.</span>
          </div>
          <div class="form-field">
            <label class="field-label" for="mo-name">Customer Full Name <span class="req">*</span></label>
            <input class="field-input" id="mo-name" type="text" autocomplete="off" maxlength="120" placeholder="e.g. Amina Juma" value="${escapeHTML(pre.name || '')}">
          </div>
          <div class="form-field">
            <label class="field-label" for="mo-phone">WhatsApp / Mobile Number <span class="req">*</span></label>
            <input class="field-input" id="mo-phone" type="tel" inputmode="tel" autocomplete="off" maxlength="24" placeholder="e.g. 0712 345 678" value="${escapeHTML(pre.phone || '')}">
          </div>
          <div class="form-field">
            <label class="field-label" for="mo-email">Email Address <span class="req" id="mo-email-req"${mode === 'payment_required' ? '' : ' hidden'}>*</span></label>
            <input class="field-input" id="mo-email" type="email" inputmode="email" autocomplete="off" maxlength="160" placeholder="customer@example.com" value="${escapeHTML(pre.email || '')}">
            <span class="field-hint" id="mo-email-hint">${mode === 'payment_required' ? 'Required for mobile-money payments (sent to Snippe as the customer email).' : 'Optional for complimentary tickets.'}</span>
          </div>
          <div class="form-field" id="mo-network-row"${mode === 'payment_required' ? '' : ' hidden'}>
            <label class="field-label" for="mo-network">Mobile-Money Network (guide only)</label>
            <select class="field-select" id="mo-network">
              <option value="">Suggest from phone number</option>
              ${networks.map((n) => `<option value="${escapeHTML(n.id)}"${pre.network === n.id ? ' selected' : ''}>${escapeHTML(n.name)}</option>`).join('')}
            </select>
            <span class="field-hint">Snippe routes the USSD prompt automatically using the phone number; the network is never sent as a request field.</span>
          </div>
        </div>
      </div>

      <div class="form-section">
        <div class="form-section-head">
          <h3>02 · Order Type</h3>
          <span>Complimentary and paid orders are recorded separately</span>
        </div>
        <div class="form-section-body">
          <div class="mo-mode-grid" role="radiogroup" aria-label="Order type">
            <label class="mo-mode-card${mode === 'complimentary' ? ' is-selected' : ''}">
              <input type="radio" name="mo-mode" value="complimentary"${mode === 'complimentary' ? ' checked' : ''}>
              <span>
                <b>Complimentary / Admin-Issued</b>
                <small>Free tickets issued immediately with unique QR codes, clearly marked Complimentary. No payment is taken, no revenue is recorded, and sold counts still increase.</small>
              </span>
            </label>
            <label class="mo-mode-card${mode === 'payment_required' ? ' is-selected' : ''}">
              <input type="radio" name="mo-mode" value="payment_required"${mode === 'payment_required' ? ' checked' : ''}>
              <span>
                <b>Payment Required</b>
                <small>Creates a Snippe mobile-money request for the customer's phone. The order stays <b>Pending</b> — tickets are issued only after Snippe verifies the payment. ${cfg.paymentsEnabled ? '' : 'Online payments are not configured on this server, so this option will be refused.'}</small>
              </span>
            </label>
          </div>
          <p class="mo-mode-note" id="mo-mode-note"></p>
        </div>
      </div>

      <div class="form-section">
        <div class="form-section-head">
          <h3>03 · Ticket Categories &amp; Quantities</h3>
          <span>Live remaining quantities</span>
        </div>
        <div class="form-section-body">
          <div class="form-errors" id="mo-error" role="alert"></div>
          ${cats.length ? `<div class="mo-cat-list">${cats.map((t) => {
            const remaining = Math.max(0, Number(t.remaining) || 0);
            const pref = pre.qtys && pre.qtys[t.id] !== undefined ? Math.max(0, Math.min(remaining, parseInt(pre.qtys[t.id], 10) || 0)) : 0;
            return `<div class="mo-cat-row${remaining <= 0 ? ' is-sold-out' : ''}" data-mo-row="${escapeHTML(t.id)}">
              <div class="mo-cat-info">
                <strong>${escapeHTML(t.name)}</strong>
                <span>${escapeHTML(store.formatTZS(t.priceTZS))} each${t.description ? ` · ${escapeHTML(t.description)}` : ''}</span>
                <small>${remaining <= 0 ? 'Sold out' : `${remaining} remaining of ${Number(t.quantity) || 0}`}</small>
              </div>
              <div class="mo-cat-qty">
                <label class="field-label" for="mo-qty-${escapeHTML(t.id)}">Qty</label>
                <div class="qty-field">
                  <button type="button" class="qty-step" data-mo-step="-1" data-mo-step-for="${escapeHTML(t.id)}" aria-label="Decrease ${escapeHTML(t.name)} quantity"${remaining <= 0 ? ' disabled' : ''}>−</button>
                  <input class="field-input" id="mo-qty-${escapeHTML(t.id)}" type="number" min="0" max="${remaining}" step="1" inputmode="numeric" value="${pref}" data-mo-cat="${escapeHTML(t.id)}" data-mo-price="${Number(t.priceTZS) || 0}" data-mo-remaining="${remaining}"${remaining <= 0 ? ' disabled' : ''} aria-label="Quantity for ${escapeHTML(t.name)}">
                  <button type="button" class="qty-step" data-mo-step="1" data-mo-step-for="${escapeHTML(t.id)}" aria-label="Increase ${escapeHTML(t.name)} quantity"${remaining <= 0 ? ' disabled' : ''}>+</button>
                </div>
              </div>
            </div>`;
          }).join('')}</div>` : `<div class="admin-notice">This event has no visible ticket categories. Add or show categories in <b>Ticket Categories</b> before placing an order.</div>`}
          <div class="mo-total-row">
            <div><span class="pay-label" id="mo-total-caption">Order value</span><strong id="mo-total">TZS 0</strong></div>
            <div class="mo-total-meta" id="mo-total-meta"></div>
          </div>
        </div>
      </div>

      <div class="form-actions">
        <button type="submit" class="adm-btn adm-btn--gold" id="mo-submit">Create Complimentary Order</button>
        <button type="button" class="adm-btn adm-btn--outline" id="mo-clear-btn">Clear Form</button>
        <span class="spacer"></span>
        <span class="field-hint" style="align-self:center">Stock is reserved atomically on the server — a manual order can never exceed remaining tickets.</span>
      </div>`;

    updateManualModeUI();
    updateManualTotals();
  }

  function updateManualModeUI() {
    const wrap = $('#mo-form-fields');
    if (!wrap) return;
    const mode = manualMode();
    moMode = mode;
    const cfg = store.getConfigSync();
    wrap.querySelectorAll('.mo-mode-card').forEach((card) => {
      const radio = card.querySelector('input[name="mo-mode"]');
      card.classList.toggle('is-selected', Boolean(radio && radio.checked));
    });
    const netRow = $('#mo-network-row', wrap);
    if (netRow) netRow.hidden = mode !== 'payment_required';
    const req = $('#mo-email-req', wrap);
    if (req) req.hidden = mode !== 'payment_required';
    const emailHint = $('#mo-email-hint', wrap);
    if (emailHint) emailHint.textContent = mode === 'payment_required' ? 'Required for mobile-money payments (sent to Snippe as the customer email).' : 'Optional for complimentary tickets.';
    const note = $('#mo-mode-note', wrap);
    if (note) {
      note.className = `mo-mode-note ${mode === 'complimentary' ? 'is-comp' : 'is-paid'}`;
      note.innerHTML = mode === 'complimentary'
        ? '<strong>Complimentary order:</strong> tickets are issued immediately with unique ticket IDs and QR codes marked <b>Complimentary</b>. They are recorded separately from paid orders, charged TZS 0, and never counted as revenue.'
        : `<strong>Payment-required order:</strong> the customer receives a Snippe mobile-money prompt on their phone. The order stays <b>Pending</b> and holds its tickets only until the payment request expires. Creating the order never marks it paid — tickets are issued only after Snippe verifies the payment.${cfg.paymentsEnabled ? '' : ' <b>Online payments are not configured on this server, so this will be refused.</b>'}`;
    }
    const submit = $('#mo-submit', wrap);
    if (submit) submit.textContent = mode === 'payment_required' ? 'Create Payment-Required Order' : 'Create Complimentary Order';
    const cap = $('#mo-total-caption', wrap);
    if (cap) cap.textContent = mode === 'payment_required' ? 'Amount to pay by mobile money' : 'Order value (complimentary — TZS 0 charged)';
  }

  function readManualItems() {
    const wrap = $('#mo-form-fields');
    if (!wrap) return [];
    return $$('[data-mo-cat]', wrap).map((inp) => ({
      categoryId: inp.dataset.moCat,
      qty: Math.max(0, parseInt(inp.value, 10) || 0),
      price: Number(inp.dataset.moPrice) || 0,
      remaining: Number(inp.dataset.moRemaining) || 0,
      max: Number(inp.max) || 0,
    }));
  }

  function updateManualTotals() {
    const wrap = $('#mo-form-fields');
    if (!wrap) return;
    const rows = readManualItems();
    const total = rows.reduce((sum, r) => sum + r.qty * r.price, 0);
    const count = rows.reduce((sum, r) => sum + r.qty, 0);
    const totalEl = $('#mo-total', wrap);
    if (totalEl) totalEl.textContent = store.formatTZS(total);
    const meta = $('#mo-total-meta', wrap);
    if (meta) {
      const lines = rows.filter((r) => r.qty > 0).map((r) => {
        const t = (inventoryEventTickets() || []).find((x) => x.id === r.categoryId);
        return `${r.qty} × ${t ? t.name : 'Ticket'}`;
      });
      meta.innerHTML = count
        ? `<span>${count} ${count === 1 ? 'ticket' : 'tickets'}</span>${lines.length ? `<span>${escapeHTML(lines.join(' · '))}</span>` : ''}`
        : '<span>No tickets selected yet.</span>';
    }
  }

  function inventoryEventTickets() {
    const wrap = $('#mo-form-fields');
    const sel = wrap ? $('#mo-event', wrap) : null;
    const ev = events.find((e) => e.id === (sel ? sel.value : ''));
    return ev ? (ev.tickets || []) : [];
  }

  function setManualError(messages) {
    const box = $('#mo-error');
    if (!box) return;
    if (!messages || !messages.length) {
      box.classList.remove('is-visible');
      box.innerHTML = '';
      return;
    }
    box.innerHTML = `<strong>Please fix the following:</strong><ul>${messages.map((m) => `<li>${escapeHTML(m)}</li>`).join('')}</ul>`;
    box.classList.add('is-visible');
    box.scrollIntoView({ behavior: 'smooth', block: 'center' });
  }

  function validEmail(v) {
    return /^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$/.test(v);
  }

  async function submitManualOrder(e) {
    e.preventDefault();
    const wrap = $('#mo-form-fields');
    if (!wrap) return;
    setManualError([]);
    const sel = $('#mo-event', wrap);
    const eventId = sel ? sel.value : '';
    const mode = manualMode();
    const name = ($('#mo-name', wrap)?.value || '').trim();
    const phone = ($('#mo-phone', wrap)?.value || '').trim();
    const email = ($('#mo-email', wrap)?.value || '').trim();
    const network = mode === 'payment_required' ? ($('#mo-network', wrap)?.value || '') : '';
    const rows = readManualItems();
    const items = rows.filter((r) => r.qty > 0).map((r) => ({ categoryId: r.categoryId, qty: r.qty }));
    const total = rows.reduce((sum, r) => sum + r.qty * r.price, 0);
    const count = rows.reduce((sum, r) => sum + r.qty, 0);

    const errors = [];
    if (!eventId) errors.push('Choose an event.');
    const nameClean = name.replace(/\s+/g, ' ');
    if (!nameClean || nameClean.split(' ').length < 2 || nameClean.length < 3) errors.push('Enter the customer’s full name (first and last name).');
    const digits = phone.replace(/[\s\-().]/g, '').replace(/^\+/, '');
    if (!/^(?:0[67]\d{8}|[67]\d{8}|255[67]\d{8}|00?255[67]\d{8})$/.test(digits)) errors.push('Enter a valid Tanzanian mobile number, e.g. 0712 345 678 or +255 712 345 678.');
    if (email && !validEmail(email)) errors.push('Enter a valid email address, or leave it empty.');
    if (mode === 'payment_required' && !email) errors.push('Email is required for payment-required orders.');
    if (!items.length) errors.push('Choose at least one ticket quantity.');
    for (const r of rows) {
      if (r.qty > r.remaining) {
        const t = rows.find((x) => x.categoryId === r.categoryId);
        errors.push(`Only ${r.remaining} ticket(s) of “${t ? ((inventoryEventTickets().find((x) => x.id === r.categoryId) || {}).name || 'this category') : 'this category'}” are available.`);
      }
    }
    if (mode === 'payment_required' && items.length && total < Number(store.getConfigSync().minOnlineAmountTZS || 500)) {
      errors.push(`Mobile-money payment requires a total of at least ${store.formatTZS(Number(store.getConfigSync().minOnlineAmountTZS || 500))}. Use a complimentary order for free tickets.`);
    }
    if (mode === 'payment_required' && !store.getConfigSync().paymentsEnabled) {
      errors.push('Online payments are not configured on this server. Use a complimentary order instead.');
    }
    if (errors.length) { setManualError(errors); return; }

    const btn = $('#mo-submit', wrap);
    if (btn) { btn.disabled = true; btn.textContent = mode === 'payment_required' ? 'Creating Payment Request…' : 'Creating Order…'; }
    try {
      const order = await store.createManualOrder({
        eventId, mode, network,
        customer: { fullName: nameClean, phone, email },
        items,
      });
      renderManualResult(order);
      await refreshEventsOnly();
      // Reset the form for the next customer while keeping the selected event.
      renderManualForm({ eventId, mode, qtys: {} });
      notify(mode === 'complimentary'
        ? `Complimentary order ${order.ref} created — ${order.tickets.length} ${order.tickets.length === 1 ? 'ticket' : 'tickets'} issued.`
        : order.status === 'completed'
          ? `Order ${order.ref} completed after verified payment.`
          : order.status === 'failed'
            ? `Order ${order.ref} could not start the payment: ${order.failureReason || order.failureCode}`
            : `Order ${order.ref} created — waiting for the customer to approve the mobile-money prompt.`);
    } catch (err) {
      setManualError([err.message || 'Could not create the order.']);
      if (err.code === 'insufficient_stock' || err.code === 'category_unavailable') {
        const pre = captureManual();
        await refreshEventsOnly();
        renderManualForm(pre);
      }
    } finally {
      const b = $('#mo-submit');
      if (b) { b.disabled = false; b.textContent = manualMode() === 'payment_required' ? 'Create Payment-Required Order' : 'Create Complimentary Order'; }
    }
  }

  function renderManualResult(o) {
    const slot = $('#mo-result');
    if (!slot) return;
    const isComp = o.kind === 'complimentary';
    const pending = o.status === 'pending' || o.status === 'processing';
    const failed = o.status === 'failed';
    const tone = failed ? 'is-error' : (pending ? 'is-pending' : 'is-success');
    let headline;
    let lead;
    if (failed) {
      headline = `Order ${o.ref} — payment could not be started`;
      lead = `${o.failureReason || 'The payment provider rejected the request.'} No tickets were issued and any held stock was released.`;
    } else if (isComp) {
      headline = `Complimentary order ${o.ref} created`;
      lead = `${o.tickets.length} complimentary ${o.tickets.length === 1 ? 'ticket' : 'tickets'} issued immediately with unique QR codes. TZS 0 charged · not counted as revenue.`;
    } else if (pending) {
      headline = `Payment-required order ${o.ref} created — Pending`;
      lead = `A Snippe mobile-money prompt was sent to ${o.paymentPhone || o.customerPhone}. The order is NOT paid yet: tickets will be issued only after Snippe verifies the payment. Reserved tickets are released automatically if it expires unpaid.`;
    } else {
      headline = `Order ${o.ref} — ${o.status}`;
      lead = `Payment verified by Snippe. ${o.tickets.length} ${o.tickets.length === 1 ? 'ticket' : 'tickets'} issued.`;
    }
    slot.innerHTML = `
      <div class="confirm-banner ${tone} mo-result-banner" role="status">
        <div class="mo-result-main">
          <div class="mo-result-head"><strong>${escapeHTML(headline)}</strong> ${orderStatusInfo(o.status)} ${isComp ? '<span class="kind-badge kind-badge--comp">Complimentary</span>' : ''}</div>
          <p>${escapeHTML(lead)}</p>
          ${o.failureCode ? `<p class="mo-result-sub">Reference: <code>${escapeHTML(o.failureCode)}</code></p>` : ''}
          <p class="mo-result-sub">${escapeHTML(o.customerName)} · ${escapeHTML(o.customerPhone)}${o.customerEmail ? ` · ${escapeHTML(o.customerEmail)}` : ''} · ${escapeHTML(o.eventTitle)} · ${o.tickets.length} ${o.tickets.length === 1 ? 'ticket' : 'tickets'} · ${escapeHTML(store.formatTZS(o.totalTZS))}</p>
          <div class="confirm-actions mo-result-actions">
            <button type="button" class="adm-btn adm-btn--gold adm-btn--sm" data-view-order="${escapeHTML(o.ref)}">View Order Details</button>
            <a class="adm-btn adm-btn--outline adm-btn--sm" href="${escapeHTML(o.confirmationUrl)}" target="_blank" rel="noopener noreferrer">Open Customer Ticket Page</a>
            <button type="button" class="adm-btn adm-btn--ghost adm-btn--sm" id="mo-result-dismiss">Place Another Order</button>
          </div>
        </div>
      </div>`;
    $('#mo-result-dismiss')?.addEventListener('click', () => {
      slot.innerHTML = '';
      $('#mo-name')?.focus();
    });
  }

  /* ------------------------------------------------------------------------
     Event form — ticket builder & poster upload
     ------------------------------------------------------------------------ */
  function addTicketRow(ticket) {
    const list = $('#ticket-list');
    $('.empty-tickets', list)?.remove();
    const t = ticket || { name: '', description: '', priceTZS: '', quantity: '', salesCloseDate: '' };
    const n = $$('.ticket-row', list).length + 1;
    const row = document.createElement('div');
    row.className = 'ticket-row';
    if (t.id && /^cat_[a-f0-9]{16}$/.test(t.id)) row.dataset.categoryId = t.id;
    row.innerHTML = `
      <div class="ticket-row-head">
        <span class="ticket-row-num">Ticket Category ${n}</span>
        <button type="button" class="adm-btn adm-btn--danger adm-btn--sm remove-ticket-btn">Remove</button>
      </div>
      <div class="ticket-fields">
        <div class="form-field tf-name">
          <label class="field-label">Ticket Name *</label>
          <input class="field-input ticket-name" maxlength="60" placeholder="Normal, VIP, VVIP…" value="${escapeHTML(t.name)}">
        </div>
        <div class="form-field tf-desc">
          <label class="field-label">Description</label>
          <input class="field-input ticket-desc" maxlength="200" placeholder="What this category includes" value="${escapeHTML(t.description)}">
        </div>
        <div class="form-field tf-price">
          <label class="field-label">Price (TZS) *</label>
          <input class="field-input ticket-price" type="number" min="0" step="1" placeholder="0" value="${escapeHTML(t.priceTZS)}">
        </div>
        <div class="form-field tf-qty">
          <label class="field-label">Total Available *</label>
          <input class="field-input ticket-qty" type="number" min="0" step="1" placeholder="0" value="${escapeHTML(t.quantity)}">
        </div>
        <div class="form-field tf-close">
          <label class="field-label">Ticket Sale Closing Date (optional)</label>
          <input class="field-input ticket-close" type="date" value="${escapeHTML(t.salesCloseDate)}">
        </div>
      </div>`;
    list.appendChild(row);
    row.querySelector('.remove-ticket-btn').addEventListener('click', () => {
      row.remove();
      if (!$$('.ticket-row', list).length) {
        list.innerHTML = '<div class="empty-tickets">No ticket categories yet. Use “+ Add Category” to add one.</div>';
      }
    });
  }

  function collectTickets() {
    return $$('.ticket-row').map((row) => {
      const out = {
        name: $('.ticket-name', row).value.trim(),
        description: $('.ticket-desc', row).value.trim(),
        priceTZS: $('.ticket-price', row).value.trim(),
        quantity: $('.ticket-qty', row).value.trim(),
        salesCloseDate: $('.ticket-close', row).value.trim(),
      };
      if (row.dataset.categoryId) out.id = row.dataset.categoryId;
      return out;
    });
  }

  function setPoster(dataUrl) {
    posterDataUrl = dataUrl || '';
    const wrap = $('#poster-preview-wrap');
    if (posterDataUrl) {
      $('#ev-poster-preview').src = posterDataUrl;
      wrap.hidden = false;
    } else {
      $('#ev-poster-preview').removeAttribute('src');
      wrap.hidden = true;
    }
  }

  function handlePosterFile(file) {
    if (!file) return;
    if (!/^image\/(jpeg|png|webp)$/.test(file.type)) {
      showFieldError('poster', 'Please choose a JPG, PNG or WebP image.');
      return;
    }
    if (file.size > 8 * 1024 * 1024) {
      showFieldError('poster', 'Image is larger than 8 MB. Please choose a smaller file.');
      return;
    }
    clearFormErrors();
    const reader = new FileReader();
    reader.onerror = () => showFieldError('poster', 'Could not read the selected image.');
    reader.onload = () => {
      const img = new Image();
      img.onerror = () => showFieldError('poster', 'Could not decode the selected image.');
      img.onload = () => {
        const maxW = 1200, maxH = 1500;
        let w = img.naturalWidth, h = img.naturalHeight;
        const scale = Math.min(1, maxW / w, maxH / h);
        w = Math.max(1, Math.round(w * scale));
        h = Math.max(1, Math.round(h * scale));
        const canvas = document.createElement('canvas');
        canvas.width = w; canvas.height = h;
        canvas.getContext('2d').drawImage(img, 0, 0, w, h);
        let dataUrl;
        try { dataUrl = canvas.toDataURL('image/webp', 0.82); }
        catch (_) { dataUrl = canvas.toDataURL('image/jpeg', 0.82); }
        setPoster(dataUrl);
        notify('Poster ready. It will be stored with the event on the ticketing server.');
      };
      img.src = reader.result;
    };
    reader.readAsDataURL(file);
  }

  function resetForm(keepEditing) {
    $('#event-form').reset();
    if (!keepEditing) {
      editingId = null;
      $('#create-heading').textContent = 'Create Event';
      $('#create-sub').textContent = 'Add event details, ticket categories and optional manual payment information.';
      $('#cancel-edit-btn').hidden = true;
      $('#ev-slug-hint').textContent = 'A unique URL-safe event ID is generated automatically from the title.';
      $('#save-draft-btn').textContent = 'Save as Draft';
    }
    setPoster('');
    $('#ev-venue').value = settings.defaultVenue || store.OFFICIAL_DEFAULTS.defaultVenue;
    $('#ev-status').value = 'draft';
    $('#ticket-list').innerHTML = '';
    // Editable example categories — never hardcoded prices.
    ['Normal', 'VIP', 'VVIP'].forEach((name) => addTicketRow({ name }));
    clearFormErrors();
  }

  function startEdit(id) {
    const e = events.find((item) => item.id === id);
    if (!e) return;
    editingId = e.id;
    $('#create-heading').textContent = 'Edit Event';
    $('#create-sub').textContent = `Editing “${e.title}” · ID: ${e.id}`;
    $('#cancel-edit-btn').hidden = false;
    $('#ev-slug-hint').textContent = `Public URL: ${store.eventUrl(e.id)}`;
    $('#ev-title').value = e.title || '';
    $('#ev-description').value = e.description || '';
    $('#ev-poster-alt').value = e.posterAlt || '';
    $('#ev-date').value = e.date || '';
    $('#ev-start').value = e.startTime || '';
    $('#ev-end').value = e.endTime || '';
    $('#ev-venue').value = e.venue || settings.defaultVenue;
    $('#ev-category').value = e.category || 'Other';
    $('#ev-status').value = e.status || 'draft';
    // In edit mode the neutral button saves whatever "Save As" is selected, so a live event is
    // never silently unpublished. "Save & Publish" still forces published.
    $('#save-draft-btn').textContent = 'Save Changes';
    $('#ev-archive').checked = Boolean(e.archiveAsPast);
    $('#pay-enabled').checked = Boolean(e.payment && e.payment.enabled);
    $('#pay-instructions').value = (e.payment && e.payment.instructions) || '';
    $('#pay-recipient').value = (e.payment && e.payment.recipientName) || '';
    $('#pay-phone').value = (e.payment && e.payment.phoneNumber) || '';
    $('#pay-method').value = (e.payment && e.payment.methodLabel) || '';
    setPoster(e.poster || '');
    $('#ticket-list').innerHTML = '';
    // Only visible categories are loaded into the form; hidden categories stay hidden
    // (unless re-shown) and are managed from Ticket Categories & Inventory.
    const visible = (e.tickets || []).filter((t) => t.active !== false);
    if (visible.length) visible.forEach((t) => addTicketRow(t));
    else $('#ticket-list').innerHTML = '<div class="empty-tickets">No ticket categories yet. Use “+ Add Category” to add one.</div>';
    const hiddenCount = (e.tickets || []).length - visible.length;
    if (hiddenCount > 0) {
      const note = document.createElement('div');
      note.className = 'admin-notice';
      note.style.marginTop = '.85rem';
      note.innerHTML = `<strong>${hiddenCount} hidden ${hiddenCount === 1 ? 'category is' : 'categories are'} not shown here.</strong> They stay hidden from public sale and keep their sales history. Manage or re-show them in <b>Ticket Categories &amp; Inventory</b> after saving.`;
      $('#ticket-list').after(note);
    }
    clearFormErrors();
    go('create');
    window.scrollTo({ top: 0, behavior: 'instant' });
  }

  function showFieldError(key, message) {
    const hint = $(`[data-error-for="${key}"]`);
    if (hint) {
      hint.textContent = message;
      hint.classList.add('is-visible');
    }
    const map = {
      title: '#ev-title', description: '#ev-description', poster: '#ev-poster',
      date: '#ev-date', startTime: '#ev-start', venue: '#ev-venue',
    };
    if (map[key]) $(map[key])?.classList.add('is-invalid');
  }

  function clearFormErrors() {
    $('#form-errors').classList.remove('is-visible');
    $('#form-errors').innerHTML = '';
    $$('.field-error').forEach((e) => { e.textContent = ''; e.classList.remove('is-visible'); });
    $$('.is-invalid').forEach((e) => e.classList.remove('is-invalid'));
    $$('#ticket-list + .admin-notice').forEach((n) => n.remove());
  }

  function collectEvent(statusOverride) {
    const tickets = collectTickets().map((t) => {
      const out = {
        name: t.name,
        description: t.description,
        priceTZS: t.priceTZS === '' ? 0 : Number(t.priceTZS),
        quantity: t.quantity === '' ? 0 : Math.floor(Number(t.quantity)),
        salesCloseDate: t.salesCloseDate,
      };
      if (t.id) out.id = t.id;
      return out;
    });
    const payEnabled = $('#pay-enabled').checked;
    return {
      title: $('#ev-title').value.trim(),
      description: $('#ev-description').value.trim(),
      poster: posterDataUrl,
      posterAlt: $('#ev-poster-alt').value.trim(),
      date: $('#ev-date').value.trim(),
      startTime: $('#ev-start').value.trim(),
      endTime: $('#ev-end').value.trim(),
      venue: $('#ev-venue').value.trim(),
      category: $('#ev-category').value,
      status: statusOverride || $('#ev-status').value,
      archiveAsPast: $('#ev-archive').checked,
      tickets,
      payment: {
        enabled: payEnabled,
        instructions: $('#pay-instructions').value.trim(),
        recipientName: $('#pay-recipient').value.trim(),
        phoneNumber: $('#pay-phone').value.trim(),
        methodLabel: $('#pay-method').value.trim(),
      },
    };
  }

  function validateEvent(data) {
    const errors = [];
    if (!data.title) errors.push(['title', 'Event title is required.']);
    if (!data.description) errors.push(['description', 'Event description is required.']);
    if (!data.date) errors.push(['date', 'Event date is required.']);
    if (!data.startTime) errors.push(['startTime', 'Starting time is required.']);
    if (!data.venue) errors.push(['venue', 'Venue is required.']);
    if (!data.tickets.length) errors.push(['tickets', 'Add at least one ticket category.']);
    data.tickets.forEach((t, i) => {
      if (!t.name) errors.push(['tickets', `Ticket category ${i + 1}: name is required.`]);
      if (!Number.isFinite(t.priceTZS) || t.priceTZS < 0 || !Number.isInteger(t.priceTZS)) errors.push(['tickets', `Ticket category ${i + 1}: enter a valid TZS price (0 or more, whole shillings).`]);
      if (!Number.isFinite(t.quantity) || t.quantity < 0) errors.push(['tickets', `Ticket category ${i + 1}: enter a valid available quantity (0 or more).`]);
    });
    if (data.payment.enabled) {
      if (!data.payment.instructions) errors.push(['tickets', 'Payment notes are required when manual payment notes are enabled.']);
      if (!data.payment.recipientName) errors.push(['tickets', 'Payment recipient name is required when manual payment notes are enabled.']);
      if (!data.payment.phoneNumber) errors.push(['tickets', 'Payment phone number is required when manual payment notes are enabled.']);
      if (!data.payment.methodLabel) errors.push(['tickets', 'Payment method label is required when manual payment notes are enabled.']);
    }
    return errors;
  }

  async function saveEvent(statusOverride) {
    clearFormErrors();
    const data = collectEvent(statusOverride);
    const errors = validateEvent(data);
    if (errors.length) {
      const box = $('#form-errors');
      box.innerHTML = `<strong>Please fix the following before saving:</strong><ul>${errors.map(([, m]) => `<li>${escapeHTML(m)}</li>`).join('')}</ul>`;
      box.classList.add('is-visible');
      errors.forEach(([key]) => {
        if (key !== 'tickets') showFieldError(key, '');
      });
      box.scrollIntoView({ behavior: 'smooth', block: 'center' });
      return;
    }
    $('#ev-status').value = data.status;
    if (savingEvent) return;
    savingEvent = true;
    const saveBtns = [$('#save-draft-btn'), $('#save-publish-btn')].filter(Boolean);
    const saveOrigTexts = saveBtns.map((b) => b.textContent);
    saveBtns.forEach((b) => { b.disabled = true; });
    const pubBtn = $('#save-publish-btn');
    if (pubBtn) pubBtn.textContent = data.status === 'published' ? 'Publishing…' : 'Saving…';
    let saveSucceeded = false;

    try {
      const wasEditing = editingId;
      const saved = wasEditing
        ? await store.updateEvent(editingId, data)
        : await store.createEvent(data);
      editingId = null;
      await refresh();
      selectedQrId = saved.id;
      resetForm(false);
      go('links');
      notify(wasEditing
        ? 'Event updated. Inventory, public listing and QR code refreshed.'
        : 'Event created. Its unique public URL and QR code are ready below.');
      saveSucceeded = true;
    } catch (err) {
      notify(`Could not save event: ${err.message || 'Server error'}`, true);
    } finally {
      savingEvent = false;
      saveBtns.forEach((b, i) => { b.disabled = false; if (!saveSucceeded) b.textContent = saveOrigTexts[i]; });
    }
  }

  /* ------------------------------------------------------------------------
     Event Links & QR Codes
     ------------------------------------------------------------------------ */
  async function copyText(text) {
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
        return true;
      }
    } catch (_) { /* fallback below */ }
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    let ok = false;
    try { ok = document.execCommand('copy'); } catch (_) { ok = false; }
    ta.remove();
    return ok;
  }

  function renderLinks() {
    const list = $('#links-list');
    if (!list) return;
    if (!events.length) {
      selectedQrId = null;
      list.innerHTML = emptyState('No events yet', 'Create and publish an event to generate its public URL and QR code.');
      renderQrPanel();
      return;
    }
    if (!events.some((e) => e.id === selectedQrId)) {
      // Default to a published event so a QR code is visible straight away; fall back to the first event.
      selectedQrId = (events.find((e) => e.status === 'published') || events[0]).id;
    }
    list.innerHTML = events.map((e) => {
      const st = statusInfo(e);
      return `<button type="button" class="link-event-item${e.id === selectedQrId ? ' is-selected' : ''}" data-select-qr="${escapeHTML(e.id)}" aria-pressed="${e.id === selectedQrId}">
        <div>
          <b>${escapeHTML(e.title)}</b>
          <small>${escapeHTML(eventDateLabel(e))} · ${escapeHTML(e.category || 'Event')}</small>
        </div>
        <span class="badge ${st.className}"><i></i>${st.label}</span>
      </button>`;
    }).join('');
    renderQrPanel();
  }

  function renderQrPanel() {
    const panel = $('#qr-panel');
    if (!panel) return;
    const e = events.find((item) => item.id === selectedQrId);
    if (!e) {
      panel.innerHTML = emptyState('No QR code to display', 'Select or publish an event to generate its scannable QR code.');
      return;
    }
    const url = store.eventUrl(e.id);
    const live = e.status === 'published';
    const st = statusInfo(e);

    panel.innerHTML = `
      <div class="qr-card-head">
        <img src="assets/images/logo.png" alt="Rio de Janeiro" width="452" height="463">
        <div>
          <h3>${escapeHTML(e.title)}</h3>
          <p><span class="badge ${st.className}"><i></i>${st.label}</span></p>
        </div>
      </div>
      ${live ? `
        <div class="qr-display">
          <canvas class="qr-canvas" id="qr-canvas" role="img" aria-label="QR code linking to ${escapeHTML(url)}"></canvas>
          <div class="qr-logo-side">
            <img src="assets/images/logo.png" alt="Rio de Janeiro official logo" width="452" height="463">
            <strong>Rio de Janeiro</strong>
            <span>Hamugembe · Bukoba</span>
          </div>
        </div>
        <div class="qr-disclaimer"><strong>Event page link:</strong> this QR code opens the event’s unique public page where guests see live availability and can buy tickets. It is NOT a purchased ticket or proof of payment — purchased tickets have their own QR codes.</div>
        <div class="qr-actions">
          <button type="button" class="adm-btn adm-btn--gold adm-btn--sm" id="qr-download">Download QR (PNG)</button>
          <button type="button" class="adm-btn adm-btn--outline adm-btn--sm" id="qr-print">Print QR</button>
          <button type="button" class="adm-btn adm-btn--outline adm-btn--sm" id="qr-copy">Copy URL</button>
          <button type="button" class="adm-btn adm-btn--outline adm-btn--sm" id="qr-open">Open Event</button>
          <button type="button" class="adm-btn adm-btn--ghost adm-btn--sm" id="qr-share">Share</button>
        </div>
      ` : `
        <div class="admin-notice">
          <strong>Draft event — not live publicly.</strong> Publish this event to activate its public URL and QR code.
          <div style="margin-top:.85rem"><button type="button" class="adm-btn adm-btn--gold adm-btn--sm" id="qr-publish">Publish Event</button></div>
        </div>
      `}
      <div class="qr-url-block">
        <label class="field-label" for="qr-url">Unique Public Event URL</label>
        <div class="url-row">
          <code class="url-code" id="qr-url">${escapeHTML(url)}</code>
          <button type="button" class="adm-btn adm-btn--outline adm-btn--sm" id="qr-copy-inline">Copy</button>
        </div>
        <span class="field-hint">${live ? 'Share this link or its QR code with guests.' : 'Draft links return a not-found page until published.'}</span>
      </div>`;

    if (live) {
      try {
        qrLib.draw($('#qr-canvas'), url, 280);
      } catch (err) {
        panel.querySelector('.qr-display').innerHTML = `<p style="color:#e892a4">QR generation failed: ${escapeHTML(err.message)}</p>`;
      }
      $('#qr-download')?.addEventListener('click', () => {
        try {
          qrLib.download(url, `rio-de-janeiro-${e.id}-qr.png`);
          notify('QR code PNG downloaded.');
        } catch (err) { notify(`Download failed: ${err.message}`, true); }
      });
      $('#qr-print')?.addEventListener('click', () => {
        $('#print-qr-img').src = qrLib.toDataURL(url, 900);
        $('#print-event-title').textContent = e.title;
        $('#print-event-meta').textContent = `${store.formatDateLabel(e.date)} · ${timeRange(e)} · ${e.venue}`;
        $('#print-event-url').textContent = url;
        window.print();
      });
      $('#qr-open')?.addEventListener('click', () => window.open(url, '_blank', 'noopener,noreferrer'));
      $('#qr-share')?.addEventListener('click', async () => {
        if (navigator.share) {
          try { await navigator.share({ title: `${e.title} | Rio de Janeiro`, url }); return; }
          catch (err) { if (err.name === 'AbortError') return; }
        }
        const copied = await copyText(url);
        notify(copied ? 'Event link copied for sharing.' : 'Could not copy link automatically.', !copied);
      });
    } else {
      $('#qr-publish')?.addEventListener('click', async () => {
        const btn = $('#qr-publish');
        if (!btn || btn.disabled) return;
        const origText = btn.textContent;
        btn.disabled = true;
        btn.textContent = 'Publishing…';
        try {
          await store.setStatus(e.id, 'published');
          await refresh();
          notify('Event published. Its public URL and QR code are now active.');
        } catch (err) { notify(err.message || 'Could not publish event.', true); }
        finally {
          if (btn.isConnected) { btn.disabled = false; btn.textContent = origText; }
        }
      });
    }

    const copy = async () => notify((await copyText(url)) ? 'Event URL copied to clipboard.' : 'Could not copy automatically.', false);
    $('#qr-copy')?.addEventListener('click', copy);
    $('#qr-copy-inline')?.addEventListener('click', copy);
  }

  /* ------------------------------------------------------------------------
     Settings
     ------------------------------------------------------------------------ */
  function renderSettings() {
    const map = {
      '#set-business-name': 'businessName',
      '#set-listing-name': 'listingName',
      '#set-contact-number': 'contactNumber',
      '#set-whatsapp-number': 'whatsappNumber',
      '#set-whatsapp-url': 'whatsappUrl',
      '#set-instagram': 'instagramUrl',
      '#set-default-venue': 'defaultVenue',
      '#set-payment-placeholder': 'paymentInstructionPlaceholder',
    };
    Object.keys(map).forEach((sel) => { const el = $(sel); if (el) el.value = settings[map[sel]] || ''; });
    const unlocked = $('#set-confirm-official').checked;
    $$('.set-official').forEach((input) => { input.readOnly = !unlocked; });
  }

  /* ------------------------------------------------------------------------
     Event delegation & initialisation
     ------------------------------------------------------------------------ */
  document.addEventListener('click', async (e) => {
    const goBtn = e.target.closest('[data-go]');
    if (goBtn) { go(goBtn.dataset.go); return; }

    const editBtn = e.target.closest('[data-edit]');
    if (editBtn) { startEdit(editBtn.dataset.edit); return; }

    const qrBtn = e.target.closest('[data-qr]');
    if (qrBtn) {
      selectedQrId = qrBtn.dataset.qr;
      go('links');
      renderLinks();
      return;
    }

    const selectQr = e.target.closest('[data-select-qr]');
    if (selectQr) {
      selectedQrId = selectQr.dataset.selectQr;
      renderLinks();
      return;
    }

    const previewBtn = e.target.closest('[data-preview]');
    if (previewBtn) {
      const ev = events.find((item) => item.id === previewBtn.dataset.preview);
      if (ev && ev.status === 'published') window.open(store.eventUrl(ev.id), '_blank', 'noopener,noreferrer');
      else notify('Publish this event before previewing its public page.', true);
      return;
    }

    const toggleBtn = e.target.closest('[data-toggle-status]');
    if (toggleBtn) {
      const ev = events.find((item) => item.id === toggleBtn.dataset.toggleStatus);
      if (!ev) return;
      const next = ev.status === 'published' ? 'draft' : 'published';
      if (next === 'published') {
        const ok = await confirmAction('Publish event?', `“${ev.title}” will appear on the public Events page with its unique URL and QR code.`);
        if (!ok) return;
      }
      const origToggleText = toggleBtn.textContent;
      toggleBtn.disabled = true;
      toggleBtn.textContent = next === 'published' ? 'Publishing…' : 'Unpublishing…';
      try {
        await store.setStatus(ev.id, next);
        await refresh();
        notify(next === 'published' ? 'Event published and live on the public Events page.' : 'Event unpublished. It is now private.');
      } catch (err) {
        notify(err.message || 'Could not update event status.', true);
      } finally {
        if (toggleBtn.isConnected) { toggleBtn.disabled = false; toggleBtn.textContent = origToggleText; }
      }
      return;
    }

    const deleteBtn = e.target.closest('[data-delete]');
    if (deleteBtn) {
      const ev = events.find((item) => item.id === deleteBtn.dataset.delete);
      if (!ev) return;
      const ok = await confirmAction('Delete event?', `Permanently delete “${ev.title}”? Events with existing orders or tickets cannot be deleted — unpublish them instead. This cannot be undone.`);
      if (!ok) return;
      try {
        await store.deleteEvent(ev.id);
        await refresh();
        notify('Event deleted. Public listings updated.');
      } catch (err) {
        notify(err.message || 'This event cannot be deleted.', true);
      }
      return;
    }

    // inventory actions
    const invSave = e.target.closest('[data-inv-save]');
    if (invSave) { saveInventoryRow(invSave.dataset.invSave); return; }
    const invEdit = e.target.closest('[data-inv-edit]');
    if (invEdit) { const c = findInvCategory(invEdit.dataset.invEdit); if (c) openCategoryModal(c); return; }
    const invToggle = e.target.closest('[data-inv-toggle]');
    if (invToggle) { toggleInventoryCategory(invToggle.dataset.invToggle); return; }
    const invRemove = e.target.closest('[data-inv-remove]');
    if (invRemove) { removeInventoryCategory(invRemove.dataset.invRemove); return; }

    // order actions
    const viewOrderBtn = e.target.closest('[data-view-order]');
    if (viewOrderBtn) { viewOrder(viewOrderBtn.dataset.viewOrder); return; }

    // manual order quantity steppers
    const moStep = e.target.closest('[data-mo-step]');
    if (moStep) {
      const id = moStep.dataset.moStepFor;
      const inp = document.querySelector(`[data-mo-cat="${CSS.escape(id)}"]`);
      if (inp && !inp.disabled) {
        const max = Number(inp.max) || 0;
        const next = Math.max(0, Math.min(max, (parseInt(inp.value, 10) || 0) + Number(moStep.dataset.moStep)));
        inp.value = String(next);
        updateManualTotals();
      }
      return;
    }
  });

  $('#logout-btn')?.addEventListener('click', async () => {
    await window.RIO_AUTH.logout();
    window.location.replace('admin-login.html');
  });

  $('#admin-sidebar-toggle')?.addEventListener('click', () => toggleSidebar());
  $('#admin-sidebar-scrim')?.addEventListener('click', () => toggleSidebar(false));
  $$('.sidebar-link[data-view]').forEach((link) =>
    link.addEventListener('click', () => go(link.dataset.view))
  );
  $$('.filter-pill[data-event-filter]').forEach((pill) => pill.addEventListener('click', () => {
    eventFilter = pill.dataset.eventFilter;
    $$('.filter-pill[data-event-filter]').forEach((p) => {
      const active = p === pill;
      p.classList.toggle('is-active', active);
      if (active) p.setAttribute('aria-pressed', 'true');
      else p.removeAttribute('aria-pressed');
    });
    renderEventsTable();
  }));
  $('#event-search')?.addEventListener('input', (e) => {
    searchQuery = e.target.value;
    renderEventsTable();
  });

  // order filters & search
  $$('.filter-pill[data-order-status]').forEach((pill) => pill.addEventListener('click', () => {
    orderStatus = pill.dataset.orderStatus;
    $$('.filter-pill[data-order-status]').forEach((p) => {
      const active = p === pill;
      p.classList.toggle('is-active', active);
      if (active) p.setAttribute('aria-pressed', 'true');
      else p.removeAttribute('aria-pressed');
    });
    loadOrders();
  }));
  $$('.filter-pill[data-order-kind]').forEach((pill) => pill.addEventListener('click', () => {
    orderKind = pill.dataset.orderKind;
    $$('.filter-pill[data-order-kind]').forEach((p) => {
      const active = p === pill;
      p.classList.toggle('is-active', active);
      if (active) p.setAttribute('aria-pressed', 'true');
      else p.removeAttribute('aria-pressed');
    });
    loadOrders();
  }));
  $('#order-search')?.addEventListener('input', (e) => {
    orderQuery = e.target.value;
    clearTimeout(orderSearchTimer);
    orderSearchTimer = setTimeout(loadOrders, 260);
  });
  $('#orders-refresh-btn')?.addEventListener('click', async () => {
    await loadOrders();
    notify('Orders refreshed from the server.');
  });

  // inventory event selector
  $('#inv-event-select')?.addEventListener('change', (e) => {
    invEventId = e.target.value;
    invCategories = [];
    loadInventory();
  });
  $('#add-category-open')?.addEventListener('click', () => openCategoryModal(null));
  $('#category-form')?.addEventListener('submit', submitCategoryForm);
  $$('[data-category-close]').forEach((el) => el.addEventListener('click', closeCategoryModal));
  $$('[data-order-close]').forEach((el) => el.addEventListener('click', closeOrderModal));

  // manual order form events
  $('#manual-order-form')?.addEventListener('submit', submitManualOrder);
  $('#mo-form-fields')?.addEventListener('input', (e) => {
    const t = e.target;
    if (t.matches && t.matches('[data-mo-cat]')) {
      const max = Number(t.max) || 0;
      let v = parseInt(t.value, 10);
      if (!Number.isFinite(v) || v < 0) v = 0;
      if (v > max) v = max;
      if (String(v) !== t.value) t.value = String(v);
      updateManualTotals();
    }
  });
  $('#mo-form-fields')?.addEventListener('change', (e) => {
    const t = e.target;
    if (t.id === 'mo-event') {
      const pre = captureManual();
      pre.eventId = t.value;
      renderManualForm(pre);
    } else if (t.matches && t.matches('input[name="mo-mode"]')) {
      updateManualModeUI();
    }
  });
  $('#mo-form-fields')?.addEventListener('click', (e) => {
    if (e.target.closest('#mo-clear-btn')) {
      const pre = captureManual();
      setManualError([]);
      renderManualForm({ eventId: pre.eventId, mode: pre.mode, qtys: {} });
      $('#mo-name')?.focus();
    }
  });

  // event form controls
  $('#add-ticket-btn')?.addEventListener('click', () => addTicketRow());
  $('#ev-poster')?.addEventListener('change', (e) => handlePosterFile(e.target.files?.[0]));
  $('#remove-poster-btn')?.addEventListener('click', () => {
    $('#ev-poster').value = '';
    setPoster('');
  });
  $('#save-draft-btn')?.addEventListener('click', () => saveEvent(editingId ? undefined : 'draft'));
  $('#save-publish-btn')?.addEventListener('click', () => saveEvent('published'));
  $('#reset-form-btn')?.addEventListener('click', () => {
    if (editingId) startEdit(editingId);
    else resetForm(false);
  });
  $('#cancel-edit-btn')?.addEventListener('click', () => {
    resetForm(false);
    go('events');
  });

  // settings
  $('#set-confirm-official')?.addEventListener('change', renderSettings);
  $('#settings-form')?.addEventListener('submit', async (e) => {
    e.preventDefault();
    const proposed = {
      businessName: $('#set-business-name').value.trim(),
      listingName: $('#set-listing-name').value.trim(),
      contactNumber: $('#set-contact-number').value.trim(),
      whatsappNumber: $('#set-whatsapp-number').value.trim(),
      whatsappUrl: $('#set-whatsapp-url').value.trim(),
      instagramUrl: $('#set-instagram').value.trim(),
      defaultVenue: $('#set-default-venue').value.trim(),
      paymentInstructionPlaceholder: $('#set-payment-placeholder').value.trim(),
    };
    const unconfirmedChange = !$('#set-confirm-official').checked &&
      Object.keys(store.OFFICIAL_DEFAULTS).some((k) =>
        store.OFFICIAL_DEFAULTS[k] !== proposed[k] && typeof store.OFFICIAL_DEFAULTS[k] === 'string'
      );
    try {
      await store.saveSettings(proposed, { confirmOfficialOverride: $('#set-confirm-official').checked });
      settings = await store.getSettings();
      renderSettings();
      $('#settings-feedback').textContent = unconfirmedChange
        ? 'Placeholder saved. Official business details were kept unchanged — tick the confirmation box to override them.'
        : 'Settings saved.';
      notify(unconfirmedChange
        ? 'Official business details require confirmation before they can be changed.'
        : 'Settings saved on the server.', unconfirmedChange);
    } catch (err) {
      notify(`Could not save settings: ${err.message}`, true);
    }
  });
  $('#reset-settings-btn')?.addEventListener('click', async () => {
    try {
      settings = await store.resetSettings();
      $('#set-confirm-official').checked = false;
      renderSettings();
      $('#settings-feedback').textContent = 'Confirmed defaults restored.';
      notify('Official defaults restored.');
    } catch (err) { notify(err.message || 'Could not reset settings.', true); }
  });

  $('#confirm-ok')?.addEventListener('click', () => closeConfirm(true));
  $$('[data-confirm-cancel]').forEach((el) => el.addEventListener('click', () => closeConfirm(false)));
  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape') return;
    if (!$('#confirm-modal').hidden) closeConfirm(false);
    else if (!$('#category-modal').hidden) closeCategoryModal();
    else if (!$('#order-modal').hidden) closeOrderModal();
  });

  window.addEventListener('hashchange', () => switchView(location.hash.replace('#', '')));

  // Refresh visible live data when returning to the tab.
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState !== 'visible') return;
    if (currentView === 'orders') loadOrders();
    else if (currentView === 'overview') refresh();
    else if (currentView === 'tickets') loadInventory();
  });

  (async () => {
    try {
      await store.ready();
      resetForm(false);
      await refresh();
      switchView(location.hash.replace('#', '') || 'overview');
    } catch (err) {
      notify(`Ticketing server unavailable: ${err.message || 'request failed'}`, true);
    }
  })();
})();
