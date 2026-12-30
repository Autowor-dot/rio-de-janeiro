/* ==========================================================================
   Rio de Janeiro — Data Access Module (shared server backend)
   --------------------------------------------------------------------------
   Single data-access boundary for public events, admin event management,
   ticket inventory, orders, settings and ticket verification.

   Every call talks to the same-origin ticketing API (server/app.py). Data is
   stored in ONE shared SQLite database on the server, so events, inventory
   and orders are the same for every visitor and administrator.

   No payment secrets, Snippe keys or admin passwords exist anywhere in this
   file. Admin requests rely on the HttpOnly session cookie set by the server;
   mutations send the X-Requested-With header the server requires (CSRF guard).
   ========================================================================== */
(function () {
  'use strict';

  const content = window.RIO_CONTENT || {};
  const contact = content.contact || {};
  const brand = content.brand || {};

  const OFFICIAL_DEFAULTS = Object.freeze({
    businessName: brand.name || 'Rio de Janeiro',
    listingName: brand.listingName || 'Rio De Jenairo Hotel, Bar',
    contactNumber: contact.phoneDisplay || '+255 714 948 693',
    whatsappNumber: contact.phoneDisplay || '+255 714 948 693',
    whatsappUrl: contact.whatsappBase || 'https://wa.me/255714948693',
    instagramUrl: contact.instagramUrl || 'https://www.instagram.com/riodejaneirobukoba/',
    defaultVenue: 'Hamugembe, Bukoba, Kagera, Tanzania',
    paymentInstructionPlaceholder:
      'Payment instructions will be announced. Please contact Rio de Janeiro for ticket enquiries.',
    futurePaymentMethodLabels: ['M-Pesa', 'Airtel Money', 'Mixx by Yas', 'HaloPesa'],
    officialConfirmed: false,
  });

  let config = null;
  let readyPromise = null;
  let lastSettings = Object.assign({}, OFFICIAL_DEFAULTS);

  function friendlyError(status, data) {
    if (data && data.error) return data.error;
    if (status === 401) return 'Please sign in again.';
    if (status === 403) return 'This action is not allowed.';
    if (status === 404) return 'Not found.';
    if (status >= 500) return 'Server error. Please try again.';
    return `Request failed (${status}).`;
  }

  /**
   * Shared API request helper.
   * options: { method, json, headers, admin, redirectOn401 }
   */
  async function request(path, options) {
    const opts = options || {};
    const headers = Object.assign({ Accept: 'application/json' }, opts.headers || {});
    let body;
    if (opts.json !== undefined && opts.json !== null) {
      headers['Content-Type'] = 'application/json';
      body = JSON.stringify(opts.json);
    }
    if (opts.admin) headers['X-Requested-With'] = 'rio-admin';
    let res;
    try {
      res = await fetch(path, {
        method: opts.method || 'GET',
        headers,
        body,
        credentials: 'same-origin',
        cache: 'no-store',
      });
    } catch (_) {
      const err = new Error('Could not reach the server. Check your internet connection and try again.');
      err.status = 0;
      err.code = 'network_error';
      throw err;
    }
    let data = null;
    const text = await res.text();
    if (text) {
      try { data = JSON.parse(text); } catch (_) { data = null; }
    }
    if (!res.ok) {
      const err = new Error(friendlyError(res.status, data));
      err.status = res.status;
      err.code = data && data.code ? data.code : 'error';
      err.details = data && data.details ? data.details : null;
      if (res.status === 401 && opts.admin && opts.redirectOn401 !== false) {
        window.dispatchEvent(new CustomEvent('rio:unauthorized'));
      }
      throw err;
    }
    return data;
  }

  /* ---------------------------------------------------------------- config */
  function ready() {
    if (!readyPromise) {
      readyPromise = request('/api/config')
        .then((cfg) => { config = cfg; return cfg; })
        .catch((err) => { readyPromise = null; throw err; });
    }
    return readyPromise;
  }

  function getConfigSync() {
    return config || {
      paymentsEnabled: false,
      snippeMode: 'unconfigured',
      networks: [],
      minOnlineAmountTZS: 500,
      maxTicketsPerOrder: 20,
      holdSeconds: 720,
      paymentTtlSeconds: 600,
    };
  }

  /* ---------------------------------------------------------------- helpers */
  function slugify(text) {
    return String(text || '')
      .toLowerCase()
      .normalize('NFKD')
      .replace(/[\u0300-\u036f]/g, '')
      .replace(/[^a-z0-9]+/g, '-')
      .replace(/^-+|-+$/g, '')
      .slice(0, 48) || 'event';
  }

  function todayISO() {
    const d = new Date();
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, '0');
    const day = String(d.getDate()).padStart(2, '0');
    return `${y}-${m}-${day}`;
  }

  function formatDateLabel(iso) {
    if (!iso) return '';
    const parts = String(iso).split('-').map(Number);
    if (parts.length !== 3 || parts.some(Number.isNaN)) return String(iso);
    const d = new Date(parts[0], parts[1] - 1, parts[2]);
    return d.toLocaleDateString('en-GB', { day: '2-digit', month: 'short', year: 'numeric' });
  }

  function formatTZS(value) {
    const n = Number(value);
    if (!Number.isFinite(n) || n < 0) return 'TZS —';
    return `TZS ${Math.round(n).toLocaleString('en-TZ')}`;
  }

  function formatDateTime(iso) {
    if (!iso) return '—';
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso);
    return d.toLocaleString('en-GB', { day: '2-digit', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit' });
  }

  /** Build a public event URL from the CURRENT origin and path (never hardcoded localhost). */
  function eventUrl(id) {
    const url = new URL('event.html', document.baseURI || window.location.href);
    url.search = '';
    url.hash = '';
    url.searchParams.set('id', String(id));
    return url.toString();
  }

  /** Public classification: only published events should be passed in. */
  function classifyPublished(events) {
    const today = todayISO();
    const published = (events || []).filter((e) => e && e.status === 'published');
    return {
      upcoming: published.filter((e) => !e.archiveAsPast && (!e.date || e.date >= today)),
      past: published.filter((e) => e.archiveAsPast || (e.date && e.date < today)),
    };
  }

  /* ---------------------------------------------------------- public events */
  async function listEvents() {
    const data = await request('/api/events');
    return (data && data.events) || [];
  }

  async function getEvent(id) {
    try {
      const data = await request(`/api/events/${encodeURIComponent(String(id))}`);
      return (data && data.event) || null;
    } catch (err) {
      if (err.status === 404) return null;
      throw err;
    }
  }

  /* ------------------------------------------------------------ public orders */
  async function checkout(payload, checkoutKey) {
    return request('/api/checkout', {
      method: 'POST',
      json: payload,
      headers: { 'X-Idempotency-Key': String(checkoutKey || '') },
    });
  }

  async function testCheckout(payload, checkoutKey) {
    return request('/api/test-checkout', {
      method: 'POST',
      json: payload,
      headers: { 'X-Idempotency-Key': String(checkoutKey || '') },
    });
  }

  async function getOrder(ref, token) {
    const data = await request(`/api/orders/${encodeURIComponent(ref)}?t=${encodeURIComponent(token || '')}`);
    return data.order;
  }

  async function pushOrder(ref, token) {
    const data = await request(`/api/orders/${encodeURIComponent(ref)}/push`, {
      method: 'POST',
      json: { t: token },
    });
    return data.order;
  }

  /* ----------------------------------------------------------- admin: events */
  async function listAdminEvents() {
    const data = await request('/api/admin/events', { admin: true });
    return (data && data.events) || [];
  }

  async function createEvent(input) {
    const data = await request('/api/admin/events', { method: 'POST', json: input, admin: true });
    return data.event;
  }

  async function updateEvent(id, input) {
    const data = await request(`/api/admin/events/${encodeURIComponent(id)}`, { method: 'PUT', json: input, admin: true });
    return data.event;
  }

  async function deleteEvent(id) {
    return request(`/api/admin/events/${encodeURIComponent(id)}`, { method: 'DELETE', admin: true });
  }

  async function setStatus(id, status) {
    const data = await request(`/api/admin/events/${encodeURIComponent(id)}/status`, {
      method: 'POST', json: { status }, admin: true,
    });
    return data.event;
  }

  /* ------------------------------------------------------------- admin: settings */
  function getSettingsSync() {
    return Object.assign({}, lastSettings);
  }

  async function getSettings() {
    const data = await request('/api/admin/settings', { admin: true });
    if (data && data.settings) lastSettings = Object.assign({}, OFFICIAL_DEFAULTS, data.settings);
    return Object.assign({}, lastSettings);
  }

  async function saveSettings(values, options) {
    const opts = options || {};
    const data = await request('/api/admin/settings', {
      method: 'PUT',
      json: { values, confirmOfficialOverride: Boolean(opts.confirmOfficialOverride) },
      admin: true,
    });
    lastSettings = Object.assign({}, OFFICIAL_DEFAULTS, data.settings);
    return Object.assign({}, lastSettings);
  }

  async function resetSettings() {
    const data = await request('/api/admin/settings/reset', { method: 'POST', json: {}, admin: true });
    lastSettings = Object.assign({}, OFFICIAL_DEFAULTS, data.settings);
    return Object.assign({}, lastSettings);
  }

  /* ------------------------------------------------------------- admin: inventory */
  async function listCategories(eventId) {
    const q = eventId ? `?eventId=${encodeURIComponent(eventId)}` : '';
    const data = await request(`/api/admin/categories${q}`, { admin: true });
    return (data && data.categories) || [];
  }

  async function addCategory(eventId, payload) {
    const data = await request('/api/admin/categories', { method: 'POST', json: Object.assign({ eventId }, payload), admin: true });
    return data.category;
  }

  async function updateCategory(id, payload) {
    const data = await request(`/api/admin/categories/${encodeURIComponent(id)}`, { method: 'PUT', json: payload, admin: true });
    return data.category;
  }

  async function deleteCategory(id) {
    return request(`/api/admin/categories/${encodeURIComponent(id)}`, { method: 'DELETE', admin: true });
  }

  /* ------------------------------------------------------------- admin: orders */
  async function listAdminOrders(params) {
    const p = params || {};
    const qs = new URLSearchParams();
    if (p.q) qs.set('q', p.q);
    if (p.status) qs.set('status', p.status);
    if (p.kind) qs.set('kind', p.kind);
    const suffix = qs.toString() ? `?${qs.toString()}` : '';
    const data = await request(`/api/admin/orders${suffix}`, { admin: true });
    return (data && data.orders) || [];
  }

  async function getAdminOrder(ref) {
    const data = await request(`/api/admin/orders/${encodeURIComponent(ref)}`, { admin: true });
    return data.order;
  }

  async function pushAdminOrder(ref) {
    const data = await request(`/api/admin/orders/${encodeURIComponent(ref)}/push`, { method: 'POST', json: {}, admin: true });
    return data.order;
  }

  async function createManualOrder(payload) {
    const data = await request('/api/admin/orders/manual', { method: 'POST', json: payload, admin: true });
    return data.order;
  }

  async function getAdminOverview() {
    return request('/api/admin/overview', { admin: true });
  }

  /* ------------------------------------------------------------- admin: tickets */
  async function lookupTicket(token) {
    return request(`/api/admin/tickets/lookup?token=${encodeURIComponent(token || '')}`, { admin: true });
  }

  async function checkInTicket(token) {
    return request('/api/admin/tickets/check-in', { method: 'POST', json: { token }, admin: true });
  }

  window.RIO_API = { request };

  window.RIO_STORE = {
    ready,
    getConfigSync,
    listEvents,
    getEvent,
    listAdminEvents,
    createEvent,
    updateEvent,
    deleteEvent,
    setStatus,
    getSettings,
    getSettingsSync,
    saveSettings,
    resetSettings,
    listCategories,
    addCategory,
    updateCategory,
    deleteCategory,
    checkout,
    testCheckout,
    getOrder,
    pushOrder,
    listAdminOrders,
    getAdminOrder,
    pushAdminOrder,
    createManualOrder,
    getAdminOverview,
    lookupTicket,
    checkInTicket,
    eventUrl,
    slugify,
    todayISO,
    formatDateLabel,
    formatTZS,
    formatDateTime,
    classifyPublished,
    OFFICIAL_DEFAULTS,
  };
})();
