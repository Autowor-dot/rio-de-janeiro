/* ==========================================================================
   Rio de Janeiro — Manual Events (copy & paste in events.html)
   --------------------------------------------------------------------------
   events.html holds an inert editing block:

       <template id="manual-events" class="manual-events-source">
         <article class="manual-event-card"> … one event … </article>
         …
       </template>

   A <template> is never displayed and browsers do not load images or run
   anything inside it, so the raw cards cost nothing and can never leak onto
   the page. Every <article class="manual-event-card"> inside it is validated
   and turned into a plain object that the shared renderer (main.js) displays:

     • events.html → cards are read straight from the page (no network).
     • index.html  → events.html is fetched and the same cards are read from
                     it, so the earliest upcoming events can be featured on
                     the homepage. If the fetch fails the homepage still works.

   Rules enforced here:
     • A ticket link is COMPULSORY. The pasted URL is used exactly as written
       (it is never generated, rewritten or shared between events).
     • Cards that still contain the template placeholders (PASTE …) or have no
       usable ticket URL are skipped and never shown to visitors.
     • Manual events never enter the shared ticketing database and are never
       touched by the admin dashboard; they live only in events.html.
       See MANUAL-EVENTS-GUIDE.md.
   ========================================================================== */
(function () {
  'use strict';

  const SOURCE_ID = 'manual-events';
  const CARD_SELECTOR = 'article.manual-event-card';
  const DELAYED_DATE = '9999-12-31';

  // Detects the obvious template placeholders only (PASTE, …_HERE, REPLACE ME).
  // A real title or URL that merely contains the letters "paste" is not matched.
  const PLACEHOLDER = /(^|[^a-z])paste([^a-z]|$)|_here\b|replace[-_ ]?me\b/i;

  function isPlaceholder(value) {
    const text = String(value == null ? '' : value).replace(/\s+/g, ' ').trim();
    return !text || PLACEHOLDER.test(text);
  }

  function textOf(el) {
    return el ? String(el.textContent || '').replace(/\s+/g, ' ').trim() : '';
  }

  /** A poster path/URL exactly as written, or '' if it is missing or unusable. */
  function cleanPoster(raw) {
    const src = String(raw == null ? '' : raw).trim();
    if (!src || /\s/.test(src) || isPlaceholder(src)) return '';
    if (/^(javascript|file):/i.test(src) || /^[a-z]:[\\/]/i.test(src)) return '';
    return src;
  }

  /**
   * The ticket URL is compulsory and is returned EXACTLY as pasted.
   * Accepted: http(s)://…, mailto:…, tel:…, site-relative paths (event.html?id=…,
   * /tickets/…, ./…). Anything empty, placeholder, '#', javascript: or with spaces
   * is rejected so a broken or fake link can never reach a visitor.
   */
  function cleanTicketUrl(raw) {
    const url = String(raw == null ? '' : raw).trim();
    if (!url || url === '#' || /\s/.test(url) || isPlaceholder(url)) return '';
    if (/^(https?:|mailto:|tel:)/i.test(url)) {
      try {
        new URL(url);
        return url;
      } catch (_) {
        return '';
      }
    }
    if (/^[a-z][a-z0-9+.-]*:/i.test(url)) return ''; // javascript:, data:, etc.
    if (/^www\./i.test(url)) return ''; // bare "www.…" address: missing https://
    return url; // relative link on this website
  }

  /** Read one pasted card. Returns { item } or { skipped, template?, title?, problems? }. */
  function parseCard(card) {
    const img = card.querySelector('.event-poster img') || card.querySelector('img');
    const titleEl = card.querySelector('h3');
    const timeEl = card.querySelector('time');
    const clockEl = card.querySelector('.event-time');
    const descEl = card.querySelector('.event-description')
      || card.querySelector('.manual-event-info > p:not(.event-time)');
    const tagEl = card.querySelector('.event-tag');
    const link = card.querySelector('a.event-ticket-btn') || card.querySelector('a[href]');

    const raw = {
      title: textOf(titleEl),
      poster: img ? String(img.getAttribute('src') || '').trim() : '',
      posterAlt: img ? String(img.getAttribute('alt') || '').trim() : '',
      dateLabel: textOf(timeEl),
      time: textOf(clockEl),
      description: textOf(descEl),
      category: textOf(tagEl) || 'Event',
      href: link ? String(link.getAttribute('href') || '').trim() : '',
    };

    // Machine-readable date (sets the display order). Missing/invalid dates sort last.
    let date = '';
    const iso = timeEl ? String(timeEl.getAttribute('datetime') || '').trim() : '';
    if (/^\d{4}-\d{2}-\d{2}$/.test(iso) && !Number.isNaN(new Date(`${iso}T00:00:00`).getTime())) date = iso;

    // An untouched copy of the example template is skipped silently.
    const untouched = isPlaceholder(raw.title) && isPlaceholder(raw.poster)
      && isPlaceholder(raw.dateLabel) && isPlaceholder(raw.href);
    if (untouched) return { skipped: true, template: true };

    const poster = cleanPoster(raw.poster);
    const ticketUrl = cleanTicketUrl(raw.href);
    const problems = [];
    if (isPlaceholder(raw.title)) problems.push('event title');
    if (isPlaceholder(raw.dateLabel)) problems.push('event date');
    if (isPlaceholder(raw.time)) problems.push('event time');
    if (isPlaceholder(raw.description)) problems.push('event description');
    if (!poster) problems.push('poster image path (e.g. assets/images/your-poster.jpg)');
    if (!ticketUrl) problems.push('ticket URL (paste this event’s real link in place of PASTE_TICKET_URL_HERE)');
    if (problems.length) return { skipped: true, title: raw.title, problems };

    return {
      item: {
        source: 'manual',
        title: raw.title,
        date,
        dateLabel: raw.dateLabel,
        time: raw.time,
        category: raw.category,
        poster,
        posterAlt: raw.posterAlt && !isPlaceholder(raw.posterAlt) ? raw.posterAlt : raw.title,
        description: raw.description,
        ticketUrl,
      },
    };
  }

  /** Earliest date first; events without a valid datetime keep their pasted order at the end. */
  function sortManual(items) {
    return items
      .map((item, index) => ({ item, index }))
      .sort((a, b) => {
        const da = a.item.date || DELAYED_DATE;
        const db = b.item.date || DELAYED_DATE;
        if (da !== db) return da < db ? -1 : 1;
        return a.index - b.index;
      })
      .map((entry) => entry.item);
  }

  function parseContainer(container) {
    const items = [];
    const skipped = [];
    // <template> keeps its markup in a DocumentFragment (`content`).
    const root = container.content || container;
    let position = 0;
    Array.from(root.querySelectorAll(CARD_SELECTOR)).forEach((card) => {
      const result = parseCard(card);
      if (result.item) {
        items.push(result.item);
      } else if (!result.template) {
        position += 1; // the untouched example template is not counted
        const named = result.title && !isPlaceholder(result.title) ? ` (“${result.title}”)` : '';
        skipped.push(`manual event card #${position}${named} was not shown — fix: ${result.problems.join('; ')}.`);
      }
    });
    return { items: sortManual(items), skipped };
  }

  const state = {
    /** Valid manual events, earliest first. Filled synchronously on events.html. */
    items: [],
    /** Human-readable reasons for cards that were skipped (for the browser console). */
    skipped: [],
    /** Resolves with `items` once they are available (after the fetch on index.html). */
    ready: Promise.resolve([]),
  };

  const source = document.getElementById(SOURCE_ID);
  const hasFeaturedGrid = Boolean(document.getElementById('featured-events-grid'));

  if (source) {
    const parsed = parseContainer(source);
    state.items = parsed.items;
    state.skipped = parsed.skipped;
    state.ready = Promise.resolve(state.items);
  } else if (hasFeaturedGrid) {
    state.ready = loadFromEventsPage();
  }

  function loadFromEventsPage() {
    if (typeof fetch !== 'function' || typeof DOMParser !== 'function') return Promise.resolve([]);
    return fetch('events.html', { credentials: 'same-origin' })
      .then((response) => {
        if (!response.ok) throw new Error(`events.html responded ${response.status}`);
        return response.text();
      })
      .then((html) => {
        const doc = new DOMParser().parseFromString(html, 'text/html');
        const container = doc.getElementById(SOURCE_ID);
        if (!container) return [];
        const parsed = parseContainer(container);
        state.items = parsed.items;
        state.skipped = parsed.skipped;
        warnSkipped(state.skipped);
        return state.items;
      })
      .catch(() => {
        /* events.html unreachable (e.g. opened from file://): the homepage falls back
           to admin-published events or its normal empty state. */
        return [];
      });
  }

  function warnSkipped(list) {
    if (!window.console || typeof console.warn !== 'function') return;
    list.forEach((message) => console.warn(`[Rio manual events] ${message}`));
  }
  warnSkipped(state.skipped);

  window.RIO_MANUAL_EVENTS = state;
})();
