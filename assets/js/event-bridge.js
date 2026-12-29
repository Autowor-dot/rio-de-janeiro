/* ==========================================================================
   Rio de Janeiro — Public Events Bridge
   --------------------------------------------------------------------------
   Builds the single "Upcoming" (and "Past") feed shown on index.html and
   events.html from three sources:

     1. Manual events pasted by hand into events.html  (window.RIO_MANUAL_EVENTS)
     2. Published events created in the admin dashboard (window.RIO_STORE,
        served from the shared ticketing database)
     3. Curated static events in RIO_CONTENT.events

   Upcoming events from all three sources are merged chronologically by date
   (earliest first). Draft and unpublished admin events are never shown.
   Loaded after main.js, rio-store.js and manual-events.js on index.html and
   events.html only. If the ticketing server or the manual feed is unavailable
   the remaining sources still render.
   ========================================================================== */
(function () {
  'use strict';

  const store = window.RIO_STORE;
  const hooks = window.RIO_PUBLIC;
  if (!hooks) return;

  const content = window.RIO_CONTENT || {};
  const staticEvents = content.events || {};
  const staticUpcoming = Array.isArray(staticEvents.upcoming) ? staticEvents.upcoming : [];
  const staticPast = Array.isArray(staticEvents.past) ? staticEvents.past : [];
  const hasFeatured = Boolean(document.getElementById('featured-events-grid'));
  const hasUpcoming = Boolean(document.getElementById('upcoming-events-grid'));
  const hasPast = Boolean(document.getElementById('past-events-grid'));
  if (!hasFeatured && !hasUpcoming && !hasPast) return;

  // Provided by assets/js/manual-events.js (never rejects; resolves [] on failure).
  const manualFeed = window.RIO_MANUAL_EVENTS;
  const manualReady = manualFeed && manualFeed.ready ? manualFeed.ready : Promise.resolve([]);

  let lastSignature = '';

  function byDateAsc(a, b) {
    const da = String(a.date || '9999-12-31');
    const db = String(b.date || '9999-12-31');
    if (da < db) return -1;
    if (da > db) return 1;
    return 0;
  }

  function timeRange(ev) {
    return [ev.startTime, ev.endTime].filter(Boolean).join(' – ');
  }

  function toUpcoming(ev) {
    return {
      id: ev.id,
      title: ev.title,
      date: ev.date,
      dateLabel: store.formatDateLabel(ev.date),
      time: timeRange(ev),
      category: ev.category || 'Event',
      poster: ev.poster || 'assets/images/hero.webp',
      posterAlt: ev.posterAlt || ev.title,
      description: ev.description,
      url: store.eventUrl(ev.id),
    };
  }

  function toPast(ev) {
    return {
      id: ev.id,
      title: ev.title,
      date: ev.date,
      dateLabel: store.formatDateLabel(ev.date),
      category: ev.category || 'Event',
      poster: ev.poster || 'assets/images/hero.webp',
      posterAlt: ev.posterAlt || ev.title,
      description: ev.description,
      url: store.eventUrl(ev.id),
    };
  }

  /** Published admin events, sorted for display. Server failures resolve to empty lists. */
  async function loadPublishedEvents() {
    if (!store) return { upcoming: [], past: [] };
    try {
      await store.ready();
      const all = await store.listEvents();
      const published = store.classifyPublished(all);
      return {
        upcoming: published.upcoming
          .slice()
          .sort((a, b) => String(a.date || '9999-12-31').localeCompare(String(b.date || '9999-12-31'))),
        past: published.past
          .slice()
          .sort((a, b) => String(b.date || '').localeCompare(String(a.date || ''))),
      };
    } catch (_) {
      /* Ticketing API unreachable: manual + static events still render. */
      return { upcoming: [], past: [] };
    }
  }

  async function sync() {
    const [manualList, published] = await Promise.all([manualReady, loadPublishedEvents()]);
    const manualUpcoming = Array.isArray(manualList) ? manualList : [];
    const adminUpcoming = published.upcoming.map(toUpcoming);
    const adminPast = published.past.map(toPast);

    // One chronological Upcoming list. Array.prototype.sort is stable, so events
    // with the same date keep their source order (manual → admin → static).
    const upcoming = [...manualUpcoming, ...adminUpcoming, ...staticUpcoming].sort(byDateAsc);
    const past = [...adminPast, ...staticPast];

    const signature = JSON.stringify([
      manualUpcoming.map((e) => [e.title, e.date, e.ticketUrl, e.poster]),
      published.upcoming.map((e) => [e.id, e.updatedAt]),
      published.past.map((e) => [e.id, e.updatedAt]),
    ]);
    if (signature === lastSignature) return;
    lastSignature = signature;

    if (hasFeatured || hasUpcoming) hooks.renderUpcoming(upcoming);
    if (hasPast) hooks.renderPast(past);
  }

  sync();
  // Refresh public listings when returning to this tab after changes in the admin tab.
  window.addEventListener('focus', sync);
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') sync();
  });
})();
