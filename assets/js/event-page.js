/* ==========================================================================
   Rio de Janeiro — Public Event Page & Ticket Checkout
   --------------------------------------------------------------------------
   Loads a published event by ?id= from the shared backend, shows live
   remaining quantities per ticket category, lets the customer choose
   quantities, enter their details and start a Snippe mobile-money payment.

   No ticket is issued and no payment is "confirmed" in this file. After the
   server creates the order, the customer is sent to confirmation.html which
   polls the server (which in turn verifies with Snippe) until the payment is
   completed, failed, cancelled or expired.
   ========================================================================== */
(function () {
  'use strict';

  const store = window.RIO_STORE;
  const content = window.RIO_CONTENT || {};
  const contact = content.contact || {};
  const utils = window.RIO_UTILS || {};
  const main = document.getElementById('main');
  const $ = (selector, scope) => (scope || document).querySelector(selector);

  const PENDING_KEY = 'rio_pending_order';

  let state = {
    ev: null,
    qty: {},
    submitting: false,
    networkTouched: false,
    checkoutKey: null,
    refreshTimer: null,
  };

  function escapeHTML(str) {
    return String(str ?? '').replace(/[&<>"']/g, (ch) => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
    }[ch]));
  }

  function waUrl(message) {
    if (typeof utils.waUrl === 'function') return utils.waUrl(message);
    return `${contact.whatsappBase || 'https://wa.me/255714948693'}?text=${encodeURIComponent(message)}`;
  }

  function formatTZS(value) {
    return store.formatTZS(value);
  }

  function hideRioLoader() {
    const el = $('#rio-loader');
    if (!el || el.dataset.done) return;
    el.dataset.done = '1';
    el.classList.add('is-hidden');
    setTimeout(() => el.remove(), 650);
  }
  // Failsafe: never leave the branded loader stuck on screen.
  setTimeout(hideRioLoader, 8000);

  /* ------------------------------------------------------------ validation */
  function cleanPhone(raw) {
    let s = String(raw || '').trim().replace(/[\s\-().]/g, '');
    if (s.startsWith('+')) s = s.slice(1);
    if (s.startsWith('00')) s = s.slice(2);
    if (/^0[67]\d{8}$/.test(s)) s = '255' + s.slice(1);
    else if (/^[67]\d{8}$/.test(s)) s = '255' + s;
    return /^255[67]\d{8}$/.test(s) ? s : '';
  }

  function suggestNetwork(phone255) {
    if (!phone255 || phone255.length !== 12) return '';
    const prefix = phone255.slice(3, 5);
    if (['74', '75', '76'].includes(prefix)) return 'mpesa';
    if (['71', '65', '67'].includes(prefix)) return 'mixx';
    if (['78', '79'].includes(prefix)) return 'airtel';
    if (prefix === '62') return 'halopesa';
    return '';
  }

  function networkName(id) {
    const cfg = store.getConfigSync();
    const found = (cfg.networks || []).find((n) => n.id === id);
    return found ? found.name : '';
  }

  function validateName(value) {
    const name = String(value || '').trim().replace(/\s+/g, ' ');
    if (!name) return 'Please enter your full name (first and last name).';
    if (name.length < 3 || name.length > 120 || name.split(' ').length < 2) return 'Please enter your full name (first and last name).';
    return '';
  }

  function validatePhone(value) {
    if (!String(value || '').trim()) return 'Please enter your WhatsApp / mobile number.';
    if (!cleanPhone(value)) return 'Enter a valid Tanzanian mobile number, e.g. 0712 345 678 or +255 712 345 678.';
    return '';
  }

  function validateEmail(value) {
    const email = String(value || '').trim();
    if (!email) return 'Please enter your email address.';
    if (email.length > 160 || !/^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$/.test(email)) return 'Please enter a valid email address.';
    return '';
  }

  /* ----------------------------------------------------------- not-found UI */
  function renderNotFound() {
    hideRioLoader();
    document.title = 'Event Not Found | Rio de Janeiro Bukoba';
    main.innerHTML = `
      <section class="event-not-found">
        <div class="event-not-found-inner">
          <img src="assets/images/logo.png" alt="Rio de Janeiro" width="452" height="463">
          <p class="eyebrow">Event Unavailable</p>
          <h1>This night <em>is not listed.</em></h1>
          <p>The event link may be incorrect, unpublished or no longer available. Browse our confirmed upcoming events or contact Rio de Janeiro directly.</p>
          <div class="event-not-found-actions">
            <a class="btn btn-gold" href="events.html">View Events</a>
            <a class="btn btn-outline" href="${waUrl('Hello Rio de Janeiro, I have a question about an event link.')}" target="_blank" rel="noopener noreferrer">WhatsApp Us</a>
          </div>
        </div>
      </section>`;
  }

  function renderLoadError() {
    hideRioLoader();
    document.title = 'Event Unavailable | Rio de Janeiro Bukoba';
    main.innerHTML = `
      <section class="event-not-found">
        <div class="event-not-found-inner">
          <img src="assets/images/logo.png" alt="Rio de Janeiro" width="452" height="463">
          <p class="eyebrow">Connection Problem</p>
          <h1>This night <em>could not load.</em></h1>
          <p>We could not reach the ticketing server just now. Please check your connection and try again — availability is loaded fresh every time, never from a stale copy.</p>
          <div class="event-not-found-actions">
            <button type="button" class="btn btn-gold" id="retry-load-btn">Try Again</button>
            <a class="btn btn-outline" href="events.html">View Events</a>
            <a class="btn btn-outline" href="${waUrl('Hello Rio de Janeiro, I had trouble loading an event page.')}" target="_blank" rel="noopener noreferrer">WhatsApp Us</a>
          </div>
        </div>
      </section>`;
    $('#retry-load-btn')?.addEventListener('click', () => window.location.reload());
  }

  function totalTickets() {
    return Object.values(state.qty).reduce((sum, n) => sum + (Number(n) || 0), 0);
  }

  /* --------------------------------------------------------- booking state */
  function activeTickets() {
    return (state.ev && Array.isArray(state.ev.tickets)) ? state.ev.tickets : [];
  }

  function eventIsBookable(ev) {
    if (!ev || ev.status !== 'published' || ev.archiveAsPast) return false;
    const today = store.todayISO();
    if (ev.date && ev.date < today) return false;
    return activeTickets().some((t) => t.active !== false && !t.salesClosed && Number(t.remaining) > 0);
  }

  function computeTotal() {
    return activeTickets().reduce((sum, t) => sum + (Number(state.qty[t.id]) || 0) * Number(t.priceTZS || 0), 0);
  }

  function selectedLines() {
    return activeTickets()
      .filter((t) => (Number(state.qty[t.id]) || 0) > 0)
      .map((t) => {
        const qty = Number(state.qty[t.id]);
        return {
          categoryId: t.id, name: t.name, qty, unitPrice: Number(t.priceTZS || 0), lineTotal: qty * Number(t.priceTZS || 0),
        };
      });
  }

  function readForm() {
    return {
      fullName: ($('#bk-name')?.value || '').trim(),
      phone: ($('#bk-phone')?.value || '').trim(),
      email: ($('#bk-email')?.value || '').trim(),
      network: $('#bk-network')?.value || '',
    };
  }

  function setFieldError(field, message) {
    const hint = document.querySelector(`[data-bk-error="${field}"]`);
    const input = { name: '#bk-name', phone: '#bk-phone', email: '#bk-email' }[field];
    if (hint) {
      hint.textContent = message || '';
      hint.classList.toggle('is-visible', Boolean(message));
    }
    if (input) $(input)?.classList.toggle('is-invalid', Boolean(message));
  }

  function clearFieldErrors() {
    ['name', 'phone', 'email', 'items'].forEach((f) => setFieldError(f, ''));
  }

  function updateNetworkNote() {
    const note = $('#bk-network-note');
    if (!note) return;
    const cfg = store.getConfigSync();
    if (!cfg.paymentsEnabled) {
      note.textContent = 'Test booking only — no payment prompt will be sent to your phone.';
      return;
    }
    const phone = cleanPhone($('#bk-phone')?.value || '');
    const suggested = suggestNetwork(phone);
    const chosen = $('#bk-network')?.value || '';
    const effective = chosen || suggested;
    const suggestedName = suggested ? networkName(suggested) : '';
    const chosenName = chosen ? networkName(chosen) : '';
    if (chosenName) {
      let text = `Selected: ${chosenName}. This is a guide only — Snippe routes the USSD prompt automatically using your phone number.`;
      if (suggestedName && suggested !== chosen) text = `Heads up: ${String($('#bk-phone')?.value || '').trim()} usually looks like a ${suggestedName} number. You can still continue — Snippe routes the prompt by phone number.`;
      note.textContent = text;
    } else if (suggestedName) {
      note.textContent = `Suggested from your number: ${suggestedName}. Leave it on “Suggest from number” or pick your network — Snippe routes the prompt by phone number either way.`;
    } else {
      note.textContent = 'Choose your mobile-money network, or leave it to be suggested from your phone number. Snippe routes the USSD prompt automatically.';
    }
    void cfg;
  }

  /* ------------------------------------------------------------ review box */
  function renderReview() {
    const box = $('#booking-review');
    if (!box || !state.ev) return;
    const ev = state.ev;
    const form = readForm();
    const lines = selectedLines();
    const total = computeTotal();
    const cfg = store.getConfigSync();
    const min = Number(cfg.minOnlineAmountTZS || 500);
    const maxTickets = Number(cfg.maxTicketsPerOrder || 20);
    const dateLabel = store.formatDateLabel(ev.date) || 'Date to be announced';
    const timeLabel = [ev.startTime, ev.endTime].filter(Boolean).join(' – ') || 'Time to be announced';
    const ticketsWord = totalTickets() === 1 ? 'ticket' : 'tickets';
    let note = '';
    if (!lines.length) note = 'Select at least one ticket to continue.';
    else if (totalTickets() > maxTickets) note = `An order can contain at most ${maxTickets} tickets.`;
    else if (total < min) note = cfg.paymentsEnabled
      ? `Online mobile-money payment requires a total of at least ${formatTZS(min)}.`
      : `Test bookings require a total of at least ${formatTZS(min)}.`;

    box.innerHTML = `
      <div class="review-head">
        <span class="review-title">Review Your Order</span>
        <span class="review-edit">Check everything before paying</span>
      </div>
      <div class="review-event">
        <strong>${escapeHTML(ev.title)}</strong>
        <span>${escapeHTML(dateLabel)} · ${escapeHTML(timeLabel)}</span>
        <span>${escapeHTML(ev.venue || 'Hamugembe, Bukoba, Kagera, Tanzania')}</span>
      </div>
      ${lines.length ? `<ul class="review-lines">${lines.map((l) => `
        <li><span>${l.qty} × ${escapeHTML(l.name)} <small>(${formatTZS(l.unitPrice)} each)</small></span><b>${formatTZS(l.lineTotal)}</b></li>`).join('')}</ul>` : '<p class="review-empty">No tickets selected yet.</p>'}
      <div class="review-total"><span>Total to pay</span><strong id="booking-total">${formatTZS(total)}</strong></div>
      <div class="review-contact">
        <div><span>Name</span><b>${escapeHTML(form.fullName || '—')}</b></div>
        <div><span>Phone</span><b>${escapeHTML(form.phone || '—')}</b></div>
        <div><span>Email</span><b>${escapeHTML(form.email || '—')}</b></div>
        <div><span>Tickets</span><b>${totalTickets()} ${ticketsWord}</b></div>
      </div>
      ${note ? `<p class="review-note">${escapeHTML(note)}</p>` : ''}`;

    const payBtn = $('#booking-pay-btn');
    if (payBtn && !state.submitting) {
      const blocked = Boolean(note) || lines.length === 0;
      payBtn.disabled = blocked;
      payBtn.textContent = !cfg.paymentsEnabled
        ? 'Pay Now — Test Mode'
        : (lines.length ? `Pay ${formatTZS(total)} with Mobile Money` : 'Pay with Mobile Money');
    }
    const err = $('[data-bk-error="items"]');
    if (err && lines.length) { err.textContent = ''; err.classList.remove('is-visible'); }
  }

  function updateStepperButtons() {
    const maxTickets = Number(store.getConfigSync().maxTicketsPerOrder || 20);
    const total = totalTickets();
    activeTickets().forEach((t) => {
      const id = t.id;
      const q = Number(state.qty[id]) || 0;
      const remaining = Number(t.remaining) || 0;
      const closed = Boolean(t.salesClosed) || t.active === false;
      const val = document.querySelector(`[data-qty-value="${CSS.escape(id)}"]`);
      const plus = document.querySelector(`[data-qty-plus="${CSS.escape(id)}"]`);
      const minus = document.querySelector(`[data-qty-minus="${CSS.escape(id)}"]`);
      if (val) val.textContent = String(q);
      if (minus) minus.disabled = state.submitting || q <= 0;
      if (plus) plus.disabled = state.submitting || closed || remaining <= 0 || q >= remaining || total >= maxTickets;
    });
  }

  function availabilityLabel(t) {
    const total = Number(t.quantity) || 0;
    const sold = Number(t.sold) || 0;
    const reserved = Number(t.reserved) || 0;
    const remaining = Math.max(0, Number(t.remaining) || 0);
    if (t.active === false) return 'No longer available';
    let label;
    if (remaining <= 0) label = 'SOLD OUT';
    else {
      label = `${sold} sold / ${total} total / ${remaining} remaining`;
      if (reserved > 0) label += ` (${reserved} on hold)`;
    }
    const testIssued = Number(t.testIssued) || 0;
    if (testIssued > 0 && !store.getConfigSync().paymentsEnabled) {
      label += ` · ${testIssued} test issued (demo)`;
    }
    return label;
  }

  function availabilityPercent(t) {
    const total = Number(t.quantity) || 0;
    if (total <= 0) return 100;
    return Math.min(100, Math.max(0, Math.round((Number(t.sold) || 0) / total * 100)));
  }

  function updateAvailabilityUI() {
    const ev = state.ev;
    activeTickets().forEach((t) => {
      // clamp selected quantity to the latest live remaining figure
      const remaining = Math.max(0, Number(t.remaining) || 0);
      if ((Number(state.qty[t.id]) || 0) > remaining) state.qty[t.id] = remaining;
      const remEl = document.querySelector(`[data-remaining="${CSS.escape(t.id)}"]`);
      if (remEl) {
        remEl.textContent = availabilityLabel(t);
        remEl.classList.toggle('is-low', t.active !== false && remaining > 0 && remaining <= 5);
        remEl.classList.toggle('is-out', t.active === false || remaining <= 0);
      }
      const fillEl = document.querySelector(`[data-avail-fill="${CSS.escape(t.id)}"]`);
      if (fillEl) fillEl.style.width = `${availabilityPercent(t)}%`;
      const row = document.querySelector(`[data-picker-row="${CSS.escape(t.id)}"]`);
      if (row) row.classList.toggle('is-sold-out', t.active === false || Number(t.remaining) <= 0 || Boolean(t.salesClosed));
      const closedEl = document.querySelector(`[data-closed="${CSS.escape(t.id)}"]`);
      if (closedEl) {
        const closed = Boolean(t.salesClosed);
        closedEl.textContent = closed ? `Sales closed${t.salesCloseDate ? ` ${store.formatDateLabel(t.salesCloseDate)}` : ''}` : '';
        closedEl.hidden = !closed;
      }
    });
    updateStepperButtons();
    renderReview();
    void ev;
  }

  function stepQuantity(id, delta) {
    if (state.submitting) return;
    const t = activeTickets().find((x) => x.id === id);
    if (!t) return;
    const remaining = Number(t.remaining) || 0;
    const maxTickets = Number(store.getConfigSync().maxTicketsPerOrder || 20);
    const current = Number(state.qty[id]) || 0;
    const other = totalTickets() - current;
    let next = current + delta;
    if (next < 0) next = 0;
    if (next > remaining) next = remaining;
    if (next > current && other + next > maxTickets) {
      const err = $('[data-bk-error="items"]');
      if (err) { err.textContent = `An order can contain at most ${maxTickets} tickets.`; err.classList.add('is-visible'); }
      return;
    }
    state.qty[id] = next;
    updateStepperButtons();
    renderReview();
  }

  /* ------------------------------------------------------- pay configuration */
  function paymentDisabledNotice(cfg) {
    const enquiryText = `Hello Rio de Janeiro, I would like to buy tickets for ${state.ev ? state.ev.title : 'an event'}.`;
    return `<div class="booking-offline" id="booking-offline">
      <p class="eyebrow"><span class="eyebrow-rule" aria-hidden="true"></span> Test Booking Mode</p>
      <h3>Try the booking interface — demonstration only.</h3>
      <p>Online mobile-money payments are not switched on yet. You can complete a full test booking below — press <strong>PAY NOW — TEST MODE</strong> to generate demonstration tickets instantly. <strong>No payment will be taken, nothing is charged, and no real stock is reserved.</strong> Test tickets are labelled TEST and cannot be used for admission, and they do not change the genuine sold/remaining counts above. To buy for real, contact Rio de Janeiro on WhatsApp.</p>
      <a class="btn btn-gold" href="${escapeHTML(waUrl(enquiryText))}" target="_blank" rel="noopener noreferrer">Buy Tickets on WhatsApp</a>
    </div>`;
  }

  function pickerRowHTML(t, disabled, selectable) {
    const remaining = Number(t.remaining) || 0;
    const closed = Boolean(t.salesClosed) || t.active === false;
    const soldOut = closed || remaining <= 0;
    const qtyTotal = Number(t.quantity) || 0;
    const remLabel = closed && remaining > 0 ? `Sales closed — ${availabilityLabel(t)}` : availabilityLabel(t);
    const closeLabel = t.salesClosed && t.salesCloseDate ? `Sales closed ${store.formatDateLabel(t.salesCloseDate)}` : '';
    const canStep = selectable && !disabled;
    return `
      <article class="picker-row${soldOut ? ' is-sold-out' : ''}" data-picker-row="${escapeHTML(t.id)}">
        <div class="picker-info">
          <div class="picker-title-row">
            <h3>${escapeHTML(t.name)}</h3>
            ${t.description ? `<p class="picker-desc">${escapeHTML(t.description)}</p>` : ''}
          </div>
          <div class="picker-meta">
            <span class="picker-remaining${(!closed && remaining > 0 && remaining <= 5) ? ' is-low' : ''}${soldOut ? ' is-out' : ''}" data-remaining="${escapeHTML(t.id)}">${escapeHTML(remLabel)}</span>
            <span class="availability-bar" aria-hidden="true"><span class="availability-bar-fill" data-avail-fill="${escapeHTML(t.id)}" style="width:${availabilityPercent(t)}%"></span></span>
            <span class="picker-closed" data-closed="${escapeHTML(t.id)}"${closeLabel ? '' : ' hidden'}>${escapeHTML(closeLabel)}</span>
          </div>
        </div>
        <div class="picker-buy">
          <div class="picker-price">${formatTZS(t.priceTZS)}</div>
          ${selectable ? `
            <div class="qty-stepper" role="group" aria-label="Quantity for ${escapeHTML(t.name)}">
              <button type="button" class="qty-btn" data-qty-minus="${escapeHTML(t.id)}" aria-label="Decrease ${escapeHTML(t.name)} quantity" disabled>−</button>
              <span class="qty-value" data-qty-value="${escapeHTML(t.id)}" aria-live="polite">0</span>
              <button type="button" class="qty-btn" data-qty-plus="${escapeHTML(t.id)}" aria-label="Increase ${escapeHTML(t.name)} quantity"${soldOut || disabled ? ' disabled' : ''}>+</button>
            </div>` : (soldOut ? '<span class="picker-unavailable">Unavailable</span>' : '')}
        </div>
      </article>`;
  }

  /* ---------------------------------------------------------- main render */
  function renderEvent(ev) {
    state.ev = ev;
    state.qty = {};
    state.networkTouched = false;
    state.checkoutKey = null;
    const cfg = store.getConfigSync();
    const paymentsOn = Boolean(cfg.paymentsEnabled);
    const bookable = eventIsBookable(ev);
    const dateLabel = store.formatDateLabel(ev.date) || 'Date to be announced';
    const timeLabel = [ev.startTime, ev.endTime].filter(Boolean).join(' – ') || 'Time to be announced';
    const venue = ev.venue || 'Hamugembe, Bukoba, Kagera, Tanzania';
    const poster = ev.poster || 'assets/images/hero.webp';
    const tickets = activeTickets();
    const payment = ev.payment || {};
    const paymentReady = Boolean(payment.enabled && payment.instructions && payment.recipientName && payment.phoneNumber && payment.methodLabel);
    const enquiryText = `Hello Rio de Janeiro, I would like to enquire about tickets for ${ev.title}${ev.date ? ` on ${dateLabel}` : ''}.`;
    const whatsappHref = waUrl(enquiryText);
    const instagramHref = contact.instagramUrl || 'https://www.instagram.com/riodejaneirobukoba/';
    const mapsHref = contact.mapsUrl || 'https://www.google.com/maps?q=-1.3286875,31.8073125';
    const anyForSale = tickets.some((t) => t.active !== false && !t.salesClosed && Number(t.remaining) > 0);
    const networks = cfg.networks || [];
    const onlineForm = paymentsOn && bookable;
    const formVisible = bookable;
    let closedNotice = '';
    if (!bookable) {
      if (ev.archiveAsPast) closedNotice = 'This event has been archived as a past event. Online ticket sales are closed.';
      else if (ev.date && ev.date < store.todayISO()) closedNotice = 'This event date has passed. Online ticket sales are closed.';
      else if (!anyForSale) closedNotice = 'Tickets for this event are sold out or sales have closed.';
    }

    document.title = `${ev.title} | Rio de Janeiro Bukoba`;
    const descriptionMeta = document.querySelector('meta[name="description"]');
    if (descriptionMeta) descriptionMeta.content = `${ev.title} — ${dateLabel}, ${venue}. Choose ticket categories and pay securely by mobile money at Rio de Janeiro, Bukoba.`;
    const ogTitle = document.querySelector('meta[property="og:title"]');
    if (ogTitle) ogTitle.content = document.title;
    const ogDesc = document.querySelector('meta[property="og:description"]');
    if (ogDesc) ogDesc.content = descriptionMeta ? descriptionMeta.content : '';

    main.innerHTML = `
      <section class="public-event-hero">
        <div class="public-event-hero-media">
          <img src="${escapeHTML(poster)}" alt="${escapeHTML(ev.posterAlt || ev.title)}" fetchpriority="high" decoding="async">
        </div>
        <div class="public-event-hero-scrim" aria-hidden="true"></div>
        <div class="container public-event-hero-inner">
          <p class="eyebrow"><span class="breadcrumb"><a href="index.html">Home</a><i>/</i><a href="events.html">Events</a><i>/</i><span>Event Details</span></span></p>
          <div class="event-chips">
            <span class="event-chip">${escapeHTML(ev.category || 'Event')}</span>
            <span class="event-chip">Rio de Janeiro · Bukoba</span>
          </div>
          <h1 class="public-event-title">${escapeHTML(ev.title)}</h1>
          <div class="public-event-meta">
            <span><svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><rect x="3" y="5" width="18" height="16" stroke="currentColor" stroke-width="1.5"/><path d="M3 10h18M8 3v4M16 3v4" stroke="currentColor" stroke-width="1.5"/></svg><time datetime="${escapeHTML(ev.date || '')}">${escapeHTML(dateLabel)}</time></span>
            <span><svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><circle cx="12" cy="12" r="9" stroke="currentColor" stroke-width="1.5"/><path d="M12 7v5l3 2" stroke="currentColor" stroke-width="1.5"/></svg>${escapeHTML(timeLabel)}</span>
            <span><svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M12 21s7-6.2 7-11a7 7 0 1 0-14 0c0 4.8 7 11 7 11Z" stroke="currentColor" stroke-width="1.5" stroke-width="1.5"/><circle cx="12" cy="10" r="2.5" stroke="currentColor" stroke-width="1.5"/></svg>${escapeHTML(venue)}</span>
          </div>
        </div>
      </section>

      <section class="section section--alt">
        <div class="container event-detail-layout">
          <div class="event-detail-main">
            <div class="event-description">
              <p class="eyebrow"><span class="eyebrow-rule" aria-hidden="true"></span> About This Event</p>
              <div class="event-block-title">The Evening</div>
              <p>${escapeHTML(ev.description)}</p>
            </div>

            <div class="booking-panel" id="booking">
              ${closedNotice ? `<div class="booking-closed" id="booking-closed"><strong>Ticket sales closed.</strong> ${escapeHTML(closedNotice)} Contact Rio de Janeiro on WhatsApp for any questions.</div>` : ''}
              <div id="resume-banner"></div>
              ${!paymentsOn ? paymentDisabledNotice(cfg) : ''}
              <p class="eyebrow"><span class="eyebrow-rule" aria-hidden="true"></span> Tickets</p>
              <div class="event-block-title">Choose Your Tickets</div>
              <p class="booking-live-note"><span class="live-dot" aria-hidden="true"></span> Live availability — remaining quantities update automatically.</p>
              ${tickets.length ? `<div class="ticket-picker" id="ticket-picker">${tickets.map((t) => pickerRowHTML(t, state.submitting, bookable)).join('')}</div>` : '<p style="color:var(--muted)">Ticket categories will be announced.</p>'}
              <p class="field-error booking-items-error" data-bk-error="items"></p>

              ${formVisible ? `
              <form id="booking-form" class="booking-form" novalidate autocomplete="on">
                <div class="booking-customer">
                  <h3 class="booking-subtitle">Your Details</h3>
                  <p class="booking-hint">We use these details to issue your tickets and to send the mobile-money prompt to your phone.</p>
                  <div class="form-grid booking-grid">
                    <div class="form-field form-col-full">
                      <label class="field-label" for="bk-name">Full Name <span class="req">*</span></label>
                      <input class="field-input" id="bk-name" name="name" type="text" autocomplete="name" maxlength="120" placeholder="e.g. Amina Juma" required>
                      <span class="field-error" data-bk-error="name"></span>
                    </div>
                    <div class="form-field">
                      <label class="field-label" for="bk-phone">WhatsApp / Mobile Number <span class="req">*</span></label>
                      <input class="field-input" id="bk-phone" name="phone" type="tel" inputmode="tel" autocomplete="tel" maxlength="24" placeholder="e.g. 0712 345 678" required>
                      <span class="field-hint">Tanzanian mobile number that will receive the USSD prompt.</span>
                      <span class="field-error" data-bk-error="phone"></span>
                    </div>
                    <div class="form-field">
                      <label class="field-label" for="bk-email">Email Address <span class="req">*</span></label>
                      <input class="field-input" id="bk-email" name="email" type="email" inputmode="email" autocomplete="email" maxlength="160" placeholder="you@example.com" required>
                      <span class="field-hint">Used for your payment receipt and ticket records.</span>
                      <span class="field-error" data-bk-error="email"></span>
                    </div>
                  </div>
                </div>

                <div class="booking-network">
                  <label class="field-label" for="bk-network">Mobile-Money Network</label>
                  <select class="field-select" id="bk-network" name="network">
                    <option value="">Suggest from phone number</option>
                    ${networks.map((n) => `<option value="${escapeHTML(n.id)}">${escapeHTML(n.name)}</option>`).join('')}
                  </select>
                  <p class="booking-hint" id="bk-network-note">Choose your mobile-money network, or leave it to be suggested from your phone number.</p>
                </div>

                <div class="booking-review" id="booking-review" aria-live="polite"></div>

                <div class="booking-submit">
                  <button type="submit" id="booking-pay-btn" class="btn btn-gold booking-pay-btn" disabled>Pay with Mobile Money</button>
                  <p class="booking-pay-note">${paymentsOn ? 'How it works: tap pay and Snippe sends a USSD prompt to your phone. Enter your mobile-money PIN to confirm. Your tickets are issued only after Snippe confirms the payment — never from a screenshot or message.' : 'Test mode: pressing Pay Now creates demonstration tickets only. No payment is taken, no USSD prompt is sent, and no real stock is reserved or revenue recorded. Test tickets are labelled TEST and cannot be used for admission.'}</p>
                  <div class="booking-status" id="booking-status" role="status" aria-live="polite"></div>
                </div>
              </form>` : ''}
            </div>

            ${paymentReady ? `
            <div class="payment-panel">
              <p class="eyebrow"><span class="eyebrow-rule" aria-hidden="true"></span> Also From Rio de Janeiro</p>
              <div class="event-block-title">${paymentsOn ? 'Other Payment Instructions' : 'Pay Rio de Janeiro Directly'}</div>
              <p class="payment-lede">${escapeHTML(payment.instructions)}</p>
              <dl class="payment-details">
                <div><dt>Payment Method</dt><dd>${escapeHTML(payment.methodLabel)}</dd></div>
                <div><dt>Recipient Name</dt><dd>${escapeHTML(payment.recipientName)}</dd></div>
                <div><dt>Payment Phone Number</dt><dd><a href="tel:${escapeHTML(String(payment.phoneNumber).replace(/\s+/g, ''))}" style="color:var(--gold-light)">${escapeHTML(payment.phoneNumber)}</a></dd></div>
              </dl>
              <p class="payment-disclaimer">${paymentsOn ? 'These instructions are published by Rio de Janeiro for enquiries. Tickets shown on this page are issued only through the verified online checkout above (or by Rio de Janeiro staff).' : 'Online checkout is not available for this event yet. If you use these payment details, please send your payment confirmation to Rio de Janeiro on WhatsApp so the venue can confirm receipt and issue your tickets.'}</p>
            </div>` : ''}
          </div>

          <aside class="event-detail-aside" aria-label="Event poster, contact and location">
            <div class="event-aside-card">
              <h3>Event Poster</h3>
              <img class="event-poster-full" src="${escapeHTML(poster)}" alt="${escapeHTML(ev.posterAlt || ev.title)}" width="${ev.poster ? '' : '1200'}" ${ev.poster ? '' : 'height="900"'} loading="lazy" decoding="async">
            </div>

            <div class="event-aside-card">
              <h3>Need Help?</h3>
              <p>Message Rio de Janeiro on WhatsApp about this event, ticket categories or payment questions.</p>
              <div class="event-aside-actions">
                <a class="btn btn-gold" href="${escapeHTML(whatsappHref)}" target="_blank" rel="noopener noreferrer">WhatsApp Enquiry</a>
                <a class="btn btn-outline" href="${escapeHTML(instagramHref)}" target="_blank" rel="noopener noreferrer">Official Instagram</a>
                <a class="btn btn-outline" href="${escapeHTML(contact.phoneHref || 'tel:+255714948693')}">${escapeHTML(contact.phoneDisplay || '+255 714 948 693')}</a>
              </div>
            </div>

            <div class="event-aside-card">
              <h3>Venue &amp; Directions</h3>
              <p><strong style="color:var(--ivory)">Rio de Janeiro</strong><br>Hamugembe, Bukoba, Kagera, Tanzania<br>Plus Code: ${escapeHTML(contact.plusCode || 'MRC4+GWP, Bukoba')}</p>
              <div class="event-aside-actions">
                <a class="btn btn-outline" href="${escapeHTML(mapsHref)}" target="_blank" rel="noopener noreferrer">Google Maps Directions</a>
              </div>
            </div>

            <div class="event-aside-card">
              <h3>Share This Event</h3>
              <p>Copy this event's unique link to share with friends.</p>
              <div class="event-aside-actions">
                <button type="button" class="btn btn-outline" id="copy-event-link">Copy Event Link</button>
              </div>
            </div>
          </aside>
        </div>
      </section>`;

    bindBooking();
    renderResumeBanner();
    if (formVisible) {
      updateStepperButtons();
      renderReview();
      updateNetworkNote();
    }
    startLiveRefresh();
    bindCopyLink();
    hideRioLoader();
  }

  function renderResumeBanner() {
    const slot = $('#resume-banner');
    if (!slot || !state.ev) return;
    let saved = null;
    try { saved = JSON.parse(sessionStorage.getItem(PENDING_KEY) || 'null'); } catch (_) { saved = null; }
    if (!saved || !saved.path || saved.eventId !== state.ev.id) return;
    if (Date.now() - Number(saved.ts || 0) > 30 * 60 * 1000) return;
    slot.innerHTML = `<div class="booking-resume">
      <div><strong>You have a checkout waiting for confirmation.</strong><span>Order ${escapeHTML(saved.ref || '')} — continue to see its live payment status.</span></div>
      <a class="btn btn-outline btn-sm" href="${escapeHTML(saved.path)}">Resume Payment</a>
    </div>`;
  }

  function bindCopyLink() {
    const copyBtn = document.getElementById('copy-event-link');
    copyBtn?.addEventListener('click', async () => {
      const url = window.location.href;
      let copied = false;
      try {
        if (navigator.clipboard && window.isSecureContext) {
          await navigator.clipboard.writeText(url);
          copied = true;
        }
      } catch (_) { copied = false; }
      if (!copied) {
        const ta = document.createElement('textarea');
        ta.value = url;
        ta.style.position = 'fixed';
        ta.style.opacity = '0';
        document.body.appendChild(ta);
        ta.select();
        try { copied = document.execCommand('copy'); } catch (e) { copied = false; }
        ta.remove();
      }
      const prev = copyBtn.textContent;
      copyBtn.textContent = copied ? 'Link Copied' : 'Press Ctrl+C to Copy';
      if (!copied) window.prompt('Copy this event link:', url);
      setTimeout(() => { copyBtn.textContent = prev; }, 2200);
    });
  }

  function bindBooking() {
    const picker = $('#ticket-picker');
    picker?.addEventListener('click', (e) => {
      const plus = e.target.closest('[data-qty-plus]');
      const minus = e.target.closest('[data-qty-minus]');
      if (plus) stepQuantity(plus.dataset.qtyPlus, 1);
      else if (minus) stepQuantity(minus.dataset.qtyMinus, -1);
    });

    const form = $('#booking-form');
    if (!form) return;

    const onFieldInput = () => { renderReview(); updateNetworkNote(); };
    ['#bk-name', '#bk-phone', '#bk-email'].forEach((sel) => {
      $(sel)?.addEventListener('input', () => {
        setFieldError({ '#bk-name': 'name', '#bk-phone': 'phone', '#bk-email': 'email' }[sel], '');
        onFieldInput();
      });
    });
    $('#bk-phone')?.addEventListener('blur', () => {
      const v = $('#bk-phone').value.trim();
      if (v) setFieldError('phone', validatePhone(v));
    });
    $('#bk-network')?.addEventListener('change', () => { state.networkTouched = true; updateNetworkNote(); });

    form.addEventListener('submit', submitBooking);
  }

  function setBookingStatus(message, kind) {
    const el = $('#booking-status');
    if (!el) return;
    el.textContent = message || '';
    el.className = `booking-status${kind ? ` is-${kind}` : ''}`;
  }

  function newCheckoutKey() {
    if (window.crypto && typeof window.crypto.getRandomValues === 'function') {
      const bytes = new Uint8Array(16);
      window.crypto.getRandomValues(bytes);
      return 'ck-' + Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
    }
    return 'ck-' + Date.now().toString(36) + Math.random().toString(36).slice(2, 12);
  }

  async function submitBooking(e) {
    e.preventDefault();
    if (state.submitting || !state.ev) return;
    clearFieldErrors();
    setBookingStatus('');

    const form = readForm();
    let valid = true;
    const nameErr = validateName(form.fullName);
    if (nameErr) { setFieldError('name', nameErr); valid = false; }
    const phoneErr = validatePhone(form.phone);
    if (phoneErr) { setFieldError('phone', phoneErr); valid = false; }
    const emailErr = validateEmail(form.email);
    if (emailErr) { setFieldError('email', emailErr); valid = false; }
    const lines = selectedLines();
    const total = computeTotal();
    const cfg = store.getConfigSync();
    const min = Number(cfg.minOnlineAmountTZS || 500);
    const maxTickets = Number(cfg.maxTicketsPerOrder || 20);
    let itemsError = '';
    if (!lines.length) itemsError = cfg.paymentsEnabled ? 'Select at least one ticket before paying.' : 'Select at least one ticket for your test booking.';
    else if (totalTickets() > maxTickets) itemsError = `An order can contain at most ${maxTickets} tickets.`;
    else if (total < min) itemsError = cfg.paymentsEnabled
      ? `Online mobile-money payment requires a total of at least ${formatTZS(min)}.`
      : `Test bookings require a total of at least ${formatTZS(min)}.`;
    else {
      for (const l of lines) {
        const t = activeTickets().find((x) => x.id === l.categoryId);
        if (!t || l.qty > Number(t.remaining)) {
          itemsError = `Only ${t ? Number(t.remaining) : 0} ticket(s) of “${l.name}” are still available.`;
          break;
        }
      }
    }
    if (itemsError) { setFieldError('items', itemsError); valid = false; }
    if (!valid) {
      const firstBad = document.querySelector('#booking-form .is-invalid') || document.querySelector('.booking-items-error.is-visible');
      firstBad?.scrollIntoView({ behavior: 'smooth', block: 'center' });
      return;
    }

    if (!cfg.paymentsEnabled) {
      // Demonstration checkout: a persistent test order + test tickets are
      // created server-side (is_test=1). No Snippe call, no charge, and no
      // genuine stock movement. Idempotent on the checkout key.
      if (!state.checkoutKey) state.checkoutKey = newCheckoutKey();
      const tkey = state.checkoutKey;
      const testPayload = {
        eventId: state.ev.id,
        items: lines.map((l) => ({ categoryId: l.categoryId, qty: l.qty })),
        customer: { fullName: form.fullName.replace(/\s+/g, ' '), phone: form.phone, email: form.email },
        network: form.network || '',
      };
      state.submitting = true;
      const testBtn = $('#booking-pay-btn');
      if (testBtn) { testBtn.disabled = true; testBtn.textContent = 'Creating Test Tickets…'; }
      updateStepperButtons();
      setBookingStatus('Creating your test tickets…', 'info');
      try {
        const result = await store.testCheckout(testPayload, tkey);
        const order = result.order;
        state.checkoutKey = null;
        state.submitting = false;
        try {
          sessionStorage.setItem(PENDING_KEY, JSON.stringify({
            ref: order.ref, path: order.confirmationPath, eventId: state.ev.id, ts: Date.now(),
          }));
        } catch (_) { /* storage may be blocked */ }
        window.location.href = order.confirmationPath || `confirmation.html?ref=${encodeURIComponent(order.ref)}&t=${encodeURIComponent(order.accessToken || '')}`;
      } catch (err) {
        state.submitting = false;
        if (err.status >= 400 && err.status < 500) state.checkoutKey = null;
        if (testBtn) { testBtn.disabled = false; }
        updateStepperButtons();
        renderReview();
        setBookingStatus(err.message || 'Could not create the test booking. Please try again.', 'error');
      }
      return;
    }

    if (!state.checkoutKey) state.checkoutKey = newCheckoutKey();
    const key = state.checkoutKey;
    state.submitting = true;
    const payBtn = $('#booking-pay-btn');
    if (payBtn) { payBtn.disabled = true; payBtn.textContent = 'Starting Secure Payment…'; }
    updateStepperButtons();
    setBookingStatus('Contacting the payment provider…', 'info');

    const payload = {
      eventId: state.ev.id,
      items: lines.map((l) => ({ categoryId: l.categoryId, qty: l.qty })),
      customer: { fullName: form.fullName.replace(/\s+/g, ' '), phone: form.phone, email: form.email },
      network: form.network || '',
    };

    try {
      const result = await store.checkout(payload, key);
      const order = result.order;
      state.checkoutKey = null;
      state.submitting = false;
      try {
        sessionStorage.setItem(PENDING_KEY, JSON.stringify({
          ref: order.ref, path: order.confirmationPath, eventId: state.ev.id, ts: Date.now(),
        }));
      } catch (_) { /* storage may be blocked */ }
      const path = order.confirmationPath || `confirmation.html?ref=${encodeURIComponent(order.ref)}&t=${encodeURIComponent(order.accessToken || '')}`;
      setBookingStatus(order.status === 'failed' ? 'Payment could not be started. Taking you to your order page…' : 'Payment request created. Taking you to your order page…', 'info');
      window.location.href = path;
    } catch (err) {
      state.submitting = false;
      // Input/stock errors definitely did not create an order, so a fresh key is safe next time.
      if (err.status >= 400 && err.status < 500) state.checkoutKey = null;
      if (err.code === 'insufficient_stock' || err.code === 'category_unavailable' || err.code === 'sales_closed') {
        await refreshLiveEvent(true);
      }
      if (payBtn) { payBtn.disabled = false; }
      updateStepperButtons();
      renderReview();
      setBookingStatus(err.message || 'Could not start the payment. Please try again.', 'error');
      if (err.status === 503) {
        const note = $('#booking-payment-note');
        if (note) note.textContent = err.message;
      }
    }
  }

  /* ------------------------------------------------------ live availability */
  async function refreshLiveEvent(force) {
    if (!state.ev || state.submitting) return;
    if (!force && document.visibilityState === 'hidden') return;
    try {
      const prev = state.ev;
      const fresh = await store.getEvent(prev.id);
      if (!fresh || !state.ev || fresh.id !== prev.id) return;
      const isBookableList = (evObj, list) => !!evObj && evObj.status === 'published' && !evObj.archiveAsPast
        && !(evObj.date && evObj.date < store.todayISO())
        && (list || []).some((t) => t.active !== false && !t.salesClosed && Number(t.remaining) > 0);
      const prevIds = (prev.tickets || []).map((t) => t.id).sort().join(',');
      const freshIds = (fresh.tickets || []).map((t) => t.id).sort().join(',');
      const structural = prevIds !== freshIds
        || isBookableList(prev, prev.tickets) !== isBookableList(fresh, fresh.tickets)
        || !!fresh.archiveAsPast;
      const liveForm = readForm();
      if (liveForm.fullName || liveForm.phone || liveForm.email) state._lastForm = liveForm;
      state.ev = fresh;
      if (structural) {
        // Category added/removed or bookability flipped: re-render the page
        // section while preserving the customer's selections and typed details.
        const savedQty = { ...state.qty };
        const last = state._lastForm || {};
        const savedForm = {
          fullName: liveForm.fullName || last.fullName || '',
          phone: liveForm.phone || last.phone || '',
          email: liveForm.email || last.email || '',
          network: liveForm.network || last.network || '',
        };
        const savedKey = state.checkoutKey;
        renderEvent(fresh);
        state.qty = savedQty;
        state.checkoutKey = savedKey;
        state._lastForm = savedForm;
        const nameEl = $('#bk-name'); if (nameEl && savedForm.fullName) nameEl.value = savedForm.fullName;
        const phoneEl = $('#bk-phone'); if (phoneEl && savedForm.phone) phoneEl.value = savedForm.phone;
        const emailEl = $('#bk-email'); if (emailEl && savedForm.email) emailEl.value = savedForm.email;
        const netEl = $('#bk-network'); if (netEl && savedForm.network) netEl.value = savedForm.network;
        updateAvailabilityUI();
        updateNetworkNote();
        return;
      }
      updateAvailabilityUI();
    } catch (_) { /* keep the last known availability; next poll retries */ }
  }

  function startLiveRefresh() {
    clearInterval(state.refreshTimer);
    state.refreshTimer = setInterval(() => refreshLiveEvent(false), 12000);
    if (state.refreshBound) return;
    state.refreshBound = true;
    document.addEventListener('visibilitychange', () => {
      if (document.visibilityState === 'visible') refreshLiveEvent(false);
    });
  }

  /* ------------------------------------------------------------------ init */
  async function init() {
    const id = new URLSearchParams(window.location.search).get('id');
    if (!id) { renderNotFound(); return; }
    try {
      await store.ready();
      const ev = await store.getEvent(id);
      if (!ev || ev.status !== 'published') { renderNotFound(); return; }
      renderEvent(ev);
    } catch (_) {
      renderLoadError();
    }
  }

  init();
})();
