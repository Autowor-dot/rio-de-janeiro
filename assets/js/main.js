/* ==========================================================================
   Rio de Janeiro — Interactions
   Vanilla JS, no dependencies. Shared across all pages.
   ========================================================================== */
(function () {
  'use strict';

  const config = window.RIO_CONTENT || {};
  const contact = config.contact || {};
  const messages = config.whatsappMessages || {};
  const utils = window.RIO_UTILS || {
    waUrl: (msg) => `https://wa.me/${(contact.whatsappNumber || '').replace(/\D/g, '')}?text=${encodeURIComponent(msg || '')}`,
  };
  const gallery = Array.isArray(config.gallery) ? config.gallery : [];
  const events = config.events || { upcoming: [], past: [] };
  const upcoming = Array.isArray(events.upcoming) ? events.upcoming : [];
  const past = Array.isArray(events.past) ? events.past : [];
  const prefersReducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  let revealObserver = null;

  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));

  function escapeHTML(str) {
    return String(str ?? '').replace(/[&<>"']/g, (ch) => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
    }[ch]));
  }

  /* ------------------------------------------------------------------------
     WhatsApp links with prefilled, professional messages
     ------------------------------------------------------------------------ */
  $$('[data-wa]').forEach((el) => {
    el.href = utils.waUrl(messages[el.dataset.wa] || messages.general);
  });
  $$('[data-phone]').forEach((el) => {
    if (contact.phoneHref) el.href = contact.phoneHref;
    if (contact.phoneDisplay) el.textContent = contact.phoneDisplay;
  });
  $$('[data-maps]').forEach((el) => {
    if (contact.mapsUrl) el.href = contact.mapsUrl;
  });
  $$('[data-instagram]').forEach((el) => {
    if (contact.instagramUrl) el.href = contact.instagramUrl;
  });

  /* ------------------------------------------------------------------------
     Header state
     ------------------------------------------------------------------------ */
  const header = $('#site-header');
  if (header) {
    const updateHeader = () => header.classList.toggle('is-scrolled', window.scrollY > 24);
    updateHeader();
    window.addEventListener('scroll', updateHeader, { passive: true });
  }

  /* ------------------------------------------------------------------------
     Mobile navigation
     ------------------------------------------------------------------------ */
  const menuToggle = $('#menu-toggle');
  const mobileMenu = $('#mobile-menu');

  function openMenu() {
    if (!mobileMenu || !menuToggle) return;
    mobileMenu.hidden = false;
    void mobileMenu.offsetWidth;
    mobileMenu.classList.add('is-open');
    header.classList.add('is-open');
    document.body.classList.add('menu-open');
    menuToggle.setAttribute('aria-expanded', 'true');
    menuToggle.setAttribute('aria-label', 'Close menu');
    $('.mobile-nav-link', mobileMenu)?.focus({ preventScroll: true });
  }

  function closeMenu(restoreFocus = false) {
    if (!mobileMenu || !menuToggle || mobileMenu.hidden) return;
    mobileMenu.classList.remove('is-open');
    header.classList.remove('is-open');
    document.body.classList.remove('menu-open');
    menuToggle.setAttribute('aria-expanded', 'false');
    menuToggle.setAttribute('aria-label', 'Open menu');
    mobileMenu.hidden = true;
    if (restoreFocus) menuToggle.focus({ preventScroll: true });
  }

  if (menuToggle && mobileMenu) {
    menuToggle.addEventListener('click', () => {
      if (mobileMenu.hidden) openMenu();
      else closeMenu(true);
    });
    $$('a', mobileMenu).forEach((link) => link.addEventListener('click', () => closeMenu(false)));
    window.addEventListener('resize', () => {
      if (window.innerWidth > 900) closeMenu(false);
    });
  }

  /* ------------------------------------------------------------------------
     Focus trap helper
     ------------------------------------------------------------------------ */
  const FOCUSABLE = 'a[href], button:not([disabled]), [tabindex]:not([tabindex="-1"])';
  function trapFocus(container, event) {
    if (event.key !== 'Tab' || !container) return;
    const items = $$(FOCUSABLE, container).filter((el) => el.offsetParent !== null);
    if (!items.length) return;
    const first = items[0];
    const last = items[items.length - 1];
    if (event.shiftKey && document.activeElement === first) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault();
      first.focus();
    }
  }

  /* ------------------------------------------------------------------------
     Lightbox (shared by gallery page and past-event photo sets)
     ------------------------------------------------------------------------ */
  const lightbox = $('#lightbox');
  const lightboxImg = $('#lightbox-img');
  const lightboxCaption = $('#lightbox-caption');
  const lightboxCounter = $('#lightbox-counter');
  let lightboxSet = [];
  let currentIndex = 0;
  let lightboxOpener = null;
  let touchStartX = 0;

  function renderLightbox() {
    const item = lightboxSet[currentIndex];
    if (!item) return;
    lightboxImg.src = item.src;
    lightboxImg.alt = item.alt || item.caption || '';
    lightboxCaption.textContent = item.caption || '';
    lightboxCounter.textContent = `${String(currentIndex + 1).padStart(2, '0')} / ${String(lightboxSet.length).padStart(2, '0')}`;
  }

  function openLightbox(set, index, opener) {
    if (!set.length || !lightbox) return;
    lightboxSet = set;
    currentIndex = index;
    lightboxOpener = opener || document.activeElement;
    renderLightbox();
    lightbox.hidden = false;
    document.body.classList.add('modal-open');
    $('#lightbox-close')?.focus({ preventScroll: true });
  }

  function closeLightbox() {
    if (!lightbox || lightbox.hidden) return;
    lightbox.hidden = true;
    document.body.classList.remove('modal-open');
    if (lightboxOpener) lightboxOpener.focus({ preventScroll: true });
  }

  function stepLightbox(delta) {
    if (!lightboxSet.length) return;
    currentIndex = (currentIndex + delta + lightboxSet.length) % lightboxSet.length;
    renderLightbox();
  }

  $('#lightbox-close')?.addEventListener('click', closeLightbox);
  $('[data-close-lightbox]')?.addEventListener('click', closeLightbox);
  $('#lightbox-prev')?.addEventListener('click', () => stepLightbox(-1));
  $('#lightbox-next')?.addEventListener('click', () => stepLightbox(1));
  lightbox?.addEventListener('keydown', (e) => {
    if (e.key === 'ArrowLeft') stepLightbox(-1);
    else if (e.key === 'ArrowRight') stepLightbox(1);
    else trapFocus($('.lightbox-inner', lightbox), e);
  });
  lightbox?.addEventListener('touchstart', (e) => {
    touchStartX = e.changedTouches[0].screenX;
  }, { passive: true });
  lightbox?.addEventListener('touchend', (e) => {
    const diff = e.changedTouches[0].screenX - touchStartX;
    if (Math.abs(diff) > 50) stepLightbox(diff < 0 ? 1 : -1);
  }, { passive: true });

  /* ------------------------------------------------------------------------
     Event details dialog
     ------------------------------------------------------------------------ */
  const eventModal = $('#event-modal');
  const eventModalBody = $('#event-modal-body');
  let lastFocused = null;

  function closeEventModal() {
    if (!eventModal || eventModal.hidden) return;
    eventModal.hidden = true;
    document.body.classList.remove('modal-open');
    if (lastFocused) lastFocused.focus({ preventScroll: true });
  }

  function openEventModal(id) {
    const event = upcoming.find((item) => String(item.id) === String(id));
    if (!event || !eventModal || !eventModalBody) return;
    lastFocused = document.activeElement;
    const eventMsg = encodeURIComponent(`Hello Rio de Janeiro, I would like to enquire about ${event.title}.`);
    const waHref = `${contact.whatsappBase || 'https://wa.me/255714948693'}?text=${eventMsg}`;
    eventModalBody.innerHTML = `
      <div class="modal-body-inner">
        ${event.poster ? `<img class="modal-poster" src="${escapeHTML(event.poster)}" alt="${escapeHTML(event.posterAlt || event.title)}">` : ''}
        <p class="eyebrow">${escapeHTML(event.category || 'Event')}${event.dateLabel ? ` · ${escapeHTML(event.dateLabel)}` : ''}</p>
        <h2 id="event-modal-title">${escapeHTML(event.title || '')}</h2>
        ${event.time ? `<p class="modal-meta">Time: ${escapeHTML(event.time)}</p>` : ''}
        ${event.performers ? `<p style="color:var(--gold-light);font-weight:600">${escapeHTML(event.performers)}</p>` : ''}
        ${event.description ? `<p>${escapeHTML(event.description)}</p>` : ''}
        ${event.details ? `<p>${escapeHTML(event.details)}</p>` : ''}
        ${event.reservationInfo ? `<p>${escapeHTML(event.reservationInfo)}</p>` : ''}
        <div class="modal-actions">
          <a class="btn btn-gold" href="${waHref}" target="_blank" rel="noopener noreferrer">Enquire on WhatsApp
            <svg class="btn-arrow" viewBox="0 0 20 20" fill="none" aria-hidden="true"><path d="M4 10h11M11 5l5 5-5 5" stroke="currentColor" stroke-width="1.6" stroke-linecap="square"/></svg>
          </a>
        </div>
      </div>`;
    eventModal.hidden = false;
    document.body.classList.add('modal-open');
    $('#modal-close')?.focus({ preventScroll: true });
  }

  $('#modal-close')?.addEventListener('click', closeEventModal);
  $('[data-close-modal]')?.addEventListener('click', closeEventModal);
  eventModal?.addEventListener('keydown', (e) => trapFocus($('.modal-panel', eventModal), e));

  /* ------------------------------------------------------------------------
     Upcoming events — homepage preview & events page
     ------------------------------------------------------------------------ */
  const eventsEmptyUpcoming = `
    <div class="events-empty" data-reveal>
      <div class="events-empty-copy">
        <svg class="events-empty-mark" viewBox="0 0 96 96" fill="none" aria-hidden="true">
          <path d="M48 6 90 30v36L48 90 6 66V30L48 6Z" stroke="currentColor" stroke-width="1"/>
          <path d="M48 18 78 35v26L48 78 18 61V35L48 18Z" stroke="currentColor" stroke-width=".6" opacity=".55"/>
          <path d="M32 56V40l16-9 16 9v16l-16 9-16-9Z" stroke="currentColor" stroke-width="1.2"/>
          <path d="M48 31v34M32 40l32 16M64 40 32 56" stroke="currentColor" stroke-width=".6" opacity=".6"/>
        </svg>
        <p class="eyebrow">Coming Soon</p>
        <h3 class="events-empty-title">The next chapter<br><em>is being written.</em></h3>
        <p class="events-empty-text">
          No upcoming events have been announced yet. Follow our official Instagram or check back soon for confirmed dates and line-ups.
        </p>
        <div class="events-empty-actions">
          <a class="btn btn-outline" href="${utils.waUrl(messages.events)}" target="_blank" rel="noopener noreferrer">Enquire About Events</a>
          <a class="btn btn-text" data-instagram href="${contact.instagramUrl || 'https://www.instagram.com/riodejaneirobukoba/'}" target="_blank" rel="noopener noreferrer">
            Follow on Instagram
            <svg class="btn-arrow" viewBox="0 0 20 20" fill="none" aria-hidden="true"><path d="M4 10h11M11 5l5 5-5 5" stroke="currentColor" stroke-width="1.6" stroke-linecap="square"/></svg>
          </a>
        </div>
      </div>
      <div class="events-empty-ledger" aria-hidden="true">
        <div class="events-empty-ledger-head"><span>Rio de Janeiro</span><span>Bukoba</span></div>
        <div class="events-empty-ledger-row"><span>01</span><i></i><span>—</span></div>
        <div class="events-empty-ledger-row"><span>02</span><i></i><span>—</span></div>
        <div class="events-empty-ledger-row"><span>03</span><i></i><span>—</span></div>
        <div class="events-empty-ledger-foot">Announcements to follow</div>
      </div>
    </div>`;

  const cardArrow = '<svg class="btn-arrow" viewBox="0 0 20 20" fill="none" aria-hidden="true"><path d="M4 10h11M11 5l5 5-5 5" stroke="currentColor" stroke-width="1.6" stroke-linecap="square"/></svg>';

  /**
   * Card action button. Three kinds of event share the same card design:
   *   • manual event (pasted in events.html) → GET TICKETS, exact pasted URL
   *   • admin-published event                 → View Event, its event.html URL
   *   • curated static event                  → Event Details dialog
   */
  function cardAction(event, isManual) {
    if (isManual) {
      return `<a class="btn btn-gold event-ticket-btn" href="${escapeHTML(event.ticketUrl)}" target="_blank" rel="noopener noreferrer">GET TICKETS ${cardArrow}</a>`;
    }
    if (event.url) {
      return `<a class="btn btn-outline event-view-btn" href="${escapeHTML(event.url)}">View Event ${cardArrow}</a>`;
    }
    return `<button type="button" class="text-link" data-event-details="${escapeHTML(event.id || '')}">
                Event Details
                <svg viewBox="0 0 20 20" fill="none" aria-hidden="true"><path d="M4 10h11M11 5l5 5-5 5" stroke="currentColor" stroke-width="1.6" stroke-linecap="square"/></svg>
              </button>`;
  }

  function renderUpcomingCards(items) {
    return `<div class="events-cards">${items.map((event) => {
      const isManual = Boolean(event.ticketUrl);
      const cardClass = ['event-card', isManual ? 'manual-event-card' : '', event.url ? 'event-card--dynamic' : ''].filter(Boolean).join(' ');
      const description = isManual
        ? (event.description ? `<p class="event-description">${escapeHTML(event.description)}</p>` : '')
        : `<p>${escapeHTML(event.description || '')}</p>`;
      return `
      <article class="${cardClass}">
        ${event.poster ? `<div class="event-poster"><img src="${escapeHTML(event.poster)}" alt="${escapeHTML(event.posterAlt || event.title)}" loading="lazy" decoding="async"></div>` : ''}
        <div class="event-body${isManual ? ' manual-event-info' : ''}">
          <div class="event-meta">
            <span class="event-tag">${escapeHTML(event.category || 'Rio de Janeiro')}</span>
            ${event.dateLabel ? `<time datetime="${escapeHTML(event.date || '')}">${escapeHTML(event.dateLabel)}</time>` : ''}
          </div>
          <h3>${escapeHTML(event.title || '')}</h3>
          ${event.time ? `<p class="event-time">${escapeHTML(event.time)}</p>` : ''}
          ${description}
          ${event.performers ? `<p class="event-artist">${escapeHTML(event.performers)}</p>` : ''}
          ${cardAction(event, isManual)}
        </div>
      </article>`;
    }).join('')}</div>`;
  }

  function wireEventDetails(root) {
    $$('[data-event-details]', root).forEach((btn) => {
      btn.addEventListener('click', () => openEventModal(btn.dataset.eventDetails));
    });
  }

  function renderUpcomingBlocks(list) {
    const featuredGrid = $('#featured-events-grid');
    if (featuredGrid) {
      featuredGrid.innerHTML = list.length ? renderUpcomingCards(list.slice(0, 3)) : eventsEmptyUpcoming;
      wireEventDetails(featuredGrid);
    }
    const upcomingGrid = $('#upcoming-events-grid');
    if (upcomingGrid) {
      upcomingGrid.innerHTML = list.length ? renderUpcomingCards(list) : eventsEmptyUpcoming;
      wireEventDetails(upcomingGrid);
    }
  }

  /* ------------------------------------------------------------------------
     Past events — distinct editorial archive
     ------------------------------------------------------------------------ */
  function renderPastBlock(list) {
    const pastGrid = $('#past-events-grid');
    if (!pastGrid) return;
    if (!list.length) {
      pastGrid.innerHTML = `
        <div class="archive-empty" data-reveal>
          <div class="archive-empty-media" aria-hidden="true">
            <img src="assets/images/gallery-5.webp" alt="" loading="lazy" decoding="async">
            <span class="archive-empty-label">Archive</span>
          </div>
          <div class="archive-empty-copy">
            <p class="eyebrow">Past Events</p>
            <h3 class="events-empty-title">Memories, soon <em>in the archive.</em></h3>
            <p class="events-empty-text">
              Photographs, posters and stories from previous nights at Rio de Janeiro will be published here as they are gathered.
            </p>
            <div class="events-empty-actions">
              <a class="btn btn-outline" href="gallery.html">Explore the Gallery</a>
              <a class="btn btn-text" data-instagram href="${contact.instagramUrl || 'https://www.instagram.com/riodejaneirobukoba/'}" target="_blank" rel="noopener noreferrer">
                See Instagram
                <svg class="btn-arrow" viewBox="0 0 20 20" fill="none" aria-hidden="true"><path d="M4 10h11M11 5l5 5-5 5" stroke="currentColor" stroke-width="1.6" stroke-linecap="square"/></svg>
              </a>
            </div>
          </div>
        </div>`;
    } else {
      pastGrid.innerHTML = `<div class="archive-cards">${list.map((event) => {
        const set = Array.isArray(event.gallery) && event.gallery.length
          ? event.gallery
          : (event.poster ? [{ src: event.poster, alt: event.posterAlt || event.title, caption: event.title }] : []);
        return `
          <article class="archive-card">
            ${event.url
              ? `<a class="archive-photo archive-photo--fit" href="${escapeHTML(event.url)}" aria-label="View event: ${escapeHTML(event.title || 'event')}">
                  ${event.poster ? `<img src="${escapeHTML(event.poster)}" alt="${escapeHTML(event.posterAlt || event.title)}" loading="lazy" decoding="async">` : ''}
                </a>`
              : `<button type="button" class="archive-photo" data-archive-id="${escapeHTML(event.id || '')}" aria-label="View photographs from ${escapeHTML(event.title || 'event')}">
                  ${event.poster ? `<img src="${escapeHTML(event.poster)}" alt="${escapeHTML(event.posterAlt || event.title)}" loading="lazy" decoding="async">` : ''}
                  ${set.length > 1 ? `<span class="archive-count">${set.length} photos</span>` : ''}
                </button>`}
            <div class="archive-body">
              ${event.dateLabel ? `<p class="eyebrow"><time datetime="${escapeHTML(event.date || '')}">${escapeHTML(event.dateLabel)}</time></p>` : ''}
              <h3>${escapeHTML(event.title || '')}</h3>
              ${event.description ? `<p>${escapeHTML(event.description)}</p>` : ''}
              ${event.url
                ? `<a class="btn btn-outline event-view-btn" href="${escapeHTML(event.url)}">View Event <svg class="btn-arrow" viewBox="0 0 20 20" fill="none" aria-hidden="true"><path d="M4 10h11M11 5l5 5-5 5" stroke="currentColor" stroke-width="1.6" stroke-linecap="square"/></svg></a>`
                : (set.length ? `<button type="button" class="text-link" data-archive-id="${escapeHTML(event.id || '')}">View Event Gallery <svg viewBox="0 0 20 20" fill="none" aria-hidden="true"><path d="M4 10h11M11 5l5 5-5 5" stroke="currentColor" stroke-width="1.6" stroke-linecap="square"/></svg></button>` : '')}
            </div>
          </article>`;
      }).join('')}</div>`;

      $$('[data-archive-id]', pastGrid).forEach((btn) => {
        btn.addEventListener('click', () => {
          const event = list.find((item) => String(item.id) === String(btn.dataset.archiveId));
          if (!event) return;
          const set = Array.isArray(event.gallery) && event.gallery.length
            ? event.gallery
            : [{ src: event.poster, alt: event.posterAlt || event.title, caption: event.title }];
          openLightbox(set, 0, btn);
        });
      });
    }
    const fresh = $$('[data-reveal]:not(.is-visible)', pastGrid);
    if (prefersReducedMotion || !revealObserver) fresh.forEach((el) => el.classList.add('is-visible'));
    else fresh.forEach((el) => revealObserver.observe(el));
  }

  /* Manual events pasted in events.html are available synchronously on that page
     (assets/js/manual-events.js loads before this file). On the homepage they are
     fetched from events.html and merged in by event-bridge.js. */
  const manualInitial = (window.RIO_MANUAL_EVENTS && Array.isArray(window.RIO_MANUAL_EVENTS.items))
    ? window.RIO_MANUAL_EVENTS.items
    : [];
  const byUpcomingDate = (a, b) => String(a.date || '9999-12-31').localeCompare(String(b.date || '9999-12-31'));
  renderUpcomingBlocks([...manualInitial, ...upcoming].sort(byUpcomingDate));
  renderPastBlock(past);

  /* Public hooks: used by event-bridge.js to merge manual events, published
     events from the ticketing server and curated static events into the same grids. */
  window.RIO_PUBLIC = {
    renderUpcoming: renderUpcomingBlocks,
    renderPast: renderPastBlock,
  };

  /* ------------------------------------------------------------------------
     Gallery page — category filtering & aspect-matched editorial rows
     ------------------------------------------------------------------------ */
  const galleryGrid = $('#gallery-page-grid');
  const filterButtons = $$('[data-gallery-filter]');

  function ratio(item) {
    if (item.width && item.height) return item.width / item.height;
    return String(item.shape) === 'portrait' ? 3 / 4 : 4 / 3;
  }

  function buildRows(items) {
    const rows = [];
    let i = 0;
    let r = 0;
    while (i < items.length) {
      const remaining = items.length - i;
      let n = r % 2 === 0 ? Math.min(3, remaining) : Math.min(2, remaining);
      if (n === 1 && rows.length && rows[rows.length - 1].length === 2) {
        rows[rows.length - 1].push(items[i]);
        i += 1;
        continue;
      }
      rows.push(items.slice(i, i + n));
      i += n;
      r += 1;
    }
    return rows;
  }

  function renderGalleryPage(category) {
    if (!galleryGrid) return;
    const items = category === 'All'
      ? gallery
      : gallery.filter((item) => Array.isArray(item.category) && item.category.includes(category));
    const rows = buildRows(items);

    galleryGrid.innerHTML = rows.map((row) => {
      const ratios = row.map(ratio);
      const total = ratios.reduce((s, r) => s + r, 0);
      const cols = ratios.map((r) => `${r.toFixed(3)}fr`).join(' ');
      const single = row.length === 1 ? ' gallery-row--single' : '';
      return `<div class="gallery-row${single}" style="grid-template-columns:${cols};aspect-ratio:${total.toFixed(3)} / 1">
        ${row.map((item, idx) => {
          const r = ratio(item);
          const shape = r > 1.15 ? 'landscape' : 'portrait';
          return `
          <button type="button" class="gallery-item gallery-item--${shape}" style="--item-ar:${r.toFixed(3)}" data-gallery-index="${items.indexOf(item)}" data-reveal aria-label="Enlarge image: ${escapeHTML(item.caption || 'Gallery photograph')}">
            <img src="${escapeHTML(item.src)}" alt="${escapeHTML(item.alt || '')}" width="${item.width || 1200}" height="${item.height || 900}" loading="lazy" decoding="async">
            <span class="gallery-caption"><span class="gallery-caption-title">${escapeHTML(item.caption || '')}</span><span class="gallery-caption-icon" aria-hidden="true">+</span></span>
          </button>`;
        }).join('')}
      </div>`;
    }).join('');

    $$('[data-gallery-index]', galleryGrid).forEach((btn) => {
      btn.addEventListener('click', () => openLightbox(items, Number(btn.dataset.galleryIndex), btn));
    });

    // Re-observe newly rendered reveal elements
    if (!prefersReducedMotion && revealObserver) {
      $$('[data-reveal]:not(.is-visible)', galleryGrid).forEach((el) => revealObserver.observe(el));
    } else {
      $$('[data-reveal]', galleryGrid).forEach((el) => el.classList.add('is-visible'));
    }
  }

  if (galleryGrid && filterButtons.length) {
    filterButtons.forEach((btn) => {
      btn.addEventListener('click', () => {
        filterButtons.forEach((b) => {
          const active = b === btn;
          b.classList.toggle('is-active', active);
          if (active) b.setAttribute('aria-pressed', 'true');
          else b.removeAttribute('aria-pressed');
        });
        renderGalleryPage(btn.dataset.galleryFilter);
      });
    });
    renderGalleryPage('All');
  }

  /* ------------------------------------------------------------------------
     Global keyboard handling
     ------------------------------------------------------------------------ */
  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape') return;
    if (lightbox && !lightbox.hidden) closeLightbox();
    else if (eventModal && !eventModal.hidden) closeEventModal();
    else if (mobileMenu && !mobileMenu.hidden) closeMenu(true);
    if (mobileMenu && !mobileMenu.hidden) trapFocus($('.mobile-nav', mobileMenu), e);
  });

  /* ------------------------------------------------------------------------
     Scroll reveal
     ------------------------------------------------------------------------ */
  const revealItems = $$('[data-reveal]');
  if (prefersReducedMotion || !('IntersectionObserver' in window)) {
    revealItems.forEach((el) => el.classList.add('is-visible'));
  } else {
    revealObserver = new IntersectionObserver(
      (entries, observer) => {
        entries.forEach((entry) => {
          if (!entry.isIntersecting) return;
          entry.target.classList.add('is-visible');
          observer.unobserve(entry.target);
        });
      },
      { rootMargin: '0px 0px -8% 0px', threshold: 0.08 }
    );
    revealItems.forEach((el) => revealObserver.observe(el));
  }
})();
