/* ==========================================================================
   Rio de Janeiro — Customer Order & Ticket Confirmation Page
   --------------------------------------------------------------------------
   Reads ?ref=<order reference>&t=<order access token> and asks the server
   for the order. The server is the only source of truth:

   * pending / processing -> shows USSD instructions, countdown, resend
     prompt button and polls the server every few seconds. The server checks
     Snippe (webhook or authenticated status call) — the browser never decides
     that a payment succeeded.
   * completed -> shows one unique ticket per ticket purchased, each with its
     own QR code (opaque verification URL), and a DOWNLOAD MY TICKETS button
     that builds a self-contained HTML file with inline SVG QR codes.
   * failed / cancelled / expired / reversed -> honest status pages, no
     tickets are shown for unpaid/cancelled orders. Failed, cancelled and
     expired pages keep checking quietly for a while: Snippe can deliver a
     late payment.completed, and the server honours it once verified.
   ========================================================================== */
(function () {
  'use strict';

  const store = window.RIO_STORE;
  const qrLib = window.RIO_QR;
  const content = window.RIO_CONTENT || {};
  const contact = content.contact || {};
  const utils = window.RIO_UTILS || {};
  const root = document.getElementById('order-root');
  const hero = document.querySelector('.confirm-hero');

  const PENDING_KEY = 'rio_pending_order';
  const WARNING_TEXT = 'IMPORTANT: Download and save your tickets before leaving this page. Keep your QR codes safe and present them at the event entrance.';
  const TEST_WARNING_TEXT = 'IMPORTANT: DOWNLOAD AND SAVE YOUR TICKETS NOW. These are TEST tickets for demonstration only — no payment was taken and they cannot be used for admission. Keep your QR codes safe and present them at the test verification page.';
  // Unsuccessful states that a late verified payment.completed may still overturn.
  const LATE_WATCHABLE = ['failed', 'cancelled', 'expired'];
  const LATE_WATCH_MS = 30 * 60 * 1000;
  const LATE_POLL_MS = 7000;

  const params = new URLSearchParams(window.location.search);
  const REF = (params.get('ref') || '').trim();
  const TOKEN = (params.get('t') || '').trim();

  let order = null;
  let pollTimer = null;
  let countdownTimer = null;
  let lastStatus = '';
  let pushing = false;
  let watchDeadline = 0;

  function esc(str) {
    return String(str ?? '').replace(/[&<>"']/g, (ch) => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[ch]));
  }

  function waUrl(message) {
    if (typeof utils.waUrl === 'function') return utils.waUrl(message);
    return `${contact.whatsappBase || 'https://wa.me/255714948693'}?text=${encodeURIComponent(message)}`;
  }

  function hideRioLoader() {
    const el = document.getElementById('rio-loader');
    if (!el || el.dataset.done) return;
    el.dataset.done = '1';
    el.classList.add('is-hidden');
    setTimeout(() => el.remove(), 650);
  }
  // Failsafe: never leave the branded loader stuck on screen.
  setTimeout(hideRioLoader, 8000);

  function fmtDate(iso) {
    return store.formatDateLabel(iso) || '';
  }

  function fmtDateTime(iso) {
    return store.formatDateTime(iso);
  }

  function fmtTZS(v) {
    return store.formatTZS(v);
  }

  function eventWhen(o) {
    const date = fmtDate(o.eventDate) || 'Date to be announced';
    const time = o.eventStartTime ? ` · ${o.eventStartTime}` : '';
    return `${date}${time}`;
  }

  function fullName(o) {
    return o.customerName || 'Guest';
  }

  function ticketsWord(n) {
    return n === 1 ? 'ticket' : 'tickets';
  }

  function verifyUrlFor(t) {
    if (t.verifyUrl) return t.verifyUrl;
    return `${window.location.origin}/verify.html?t=${encodeURIComponent(t.token)}`;
  }

  function orderLink() {
    return `${window.location.origin}${window.location.pathname}?ref=${encodeURIComponent(REF)}&t=${encodeURIComponent(TOKEN)}`;
  }

  function networkLabel(o) {
    const cfg = store.getConfigSync();
    const hint = o.networkHint || '';
    const found = (cfg.networks || []).find((n) => n.id === hint);
    return found ? found.name : '';
  }

  function clearTimers() {
    clearTimeout(pollTimer);
    clearInterval(countdownTimer);
    pollTimer = null;
    countdownTimer = null;
  }

  function drawTicketQrs(scope) {
    (scope || root).querySelectorAll('canvas[data-ticket-qr]').forEach((canvas) => {
      const url = canvas.dataset.ticketQr;
      try {
        qrLib.draw(canvas, url, 300);
      } catch (err) {
        const fallback = canvas.parentElement;
        if (fallback) fallback.innerHTML = `<p class="ticket-qr-error">QR could not be rendered: ${esc(err.message)}</p>`;
      }
    });
  }

  function setHero(eyebrow, titleHtml, lead) {
    if (!hero) return;
    hero.querySelector('.eyebrow').textContent = eyebrow;
    hero.querySelector('.confirm-title').innerHTML = titleHtml;
    const leadEl = hero.querySelector('.confirm-lead');
    if (leadEl) leadEl.textContent = lead || '';
  }

  /* ---------------------------------------------------------- QR downloads */
  function downloadBlob(filename, mime, text) {
    const blob = new Blob([text], { type: mime });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    a.style.display = 'none';
    document.body.appendChild(a);
    a.click();
    setTimeout(() => { a.remove(); URL.revokeObjectURL(url); }, 4000);
  }

  function safeFilePart(str) {
    return String(str || 'ticket').replace(/[^A-Za-z0-9._-]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 60) || 'ticket';
  }

  /** Self-contained HTML file (inline CSS + inline SVG QR codes, no external resources or scripts). */
  function buildTicketsFileHTML(o) {
    const tickets = o.tickets || [];
    const isComp = o.kind === 'complimentary';
    const isTest = !!o.isTest;
    const cards = tickets.map((t) => {
      const url = verifyUrlFor(t);
      const svg = qrLib.toSVG(url, { px: 240, label: `Ticket QR code ${t.id}` });
      const statusText = t.status === 'valid' ? (t.isTest ? 'TEST TICKET · VALID TEST ONLY' : (t.complimentary ? 'COMPLIMENTARY · VALID' : 'VALID')) : String(t.status || '').toUpperCase();
      return `
      <article class="ticket">
        <div class="ticket-main">
          <div class="ticket-brand">
            <svg viewBox="0 0 40 40" width="40" height="40" aria-hidden="true"><path d="M20 2 37 11.5v17L20 38 3 28.5v-17L20 2Z" fill="none" stroke="#d4af6a" stroke-width="2"/><path d="M20 9 31 15.5v9L20 31 9 24.5v-9L20 9Z" fill="none" stroke="#d4af6a" stroke-width="1.2"/></svg>
            <div><strong>RIO DE JANEIRO</strong><span>Hamugembe · Bukoba</span></div>
          </div>
          <div class="ticket-cat">${esc(t.categoryName)}</div>
          ${t.complimentary ? '<div class="ticket-comp">COMPLIMENTARY TICKET</div>' : ''}
          ${t.isTest ? '<div class="ticket-comp">TEST TICKET — DEMONSTRATION ONLY</div>' : ''}
          <h1>${esc(t.eventTitle)}</h1>
          <dl>
            <div><dt>Ticket Holder</dt><dd>${esc(t.customerName)}</dd></div>
            <div><dt>Event Date</dt><dd>${esc(fmtDate(t.eventDate) || 'To be announced')}${t.eventStartTime ? ` · ${esc(t.eventStartTime)}` : ''}</dd></div>
            <div><dt>Venue</dt><dd>${esc(t.eventVenue || 'Rio de Janeiro, Bukoba')}</dd></div>
            <div><dt>Order Reference</dt><dd>${esc(t.orderRef)} · Ticket ${esc(t.id)}</dd></div>
            <div><dt>Status</dt><dd>${esc(statusText)}</dd></div>
          </dl>
          <p class="ticket-warn">Present this QR code at the event entrance. Each ticket is scanned once — duplicate entry is refused.</p>
        </div>
        <div class="ticket-qr">
          ${svg}
          <span>SCAN AT ENTRANCE</span>
          ${t.token ? `<code class="ticket-code">${esc(t.token)}</code>` : ''}
        </div>
      </article>`;
    }).join('');

    return `<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Rio de Janeiro Tickets — ${esc(o.ref)}</title>
<style>
  * { box-sizing: border-box; }
  body { margin: 0; padding: 24px; background: #f4efe6; color: #070608; font-family: "Segoe UI", Arial, Helvetica, sans-serif; }
  .sheet { max-width: 860px; margin: 0 auto; }
  .sheet-head { margin-bottom: 18px; padding-bottom: 14px; border-bottom: 2px solid #070608; }
  .sheet-head h1 { margin: 0 0 6px; font-size: 22px; letter-spacing: .02em; text-transform: uppercase; }
  .sheet-head p { margin: 3px 0; font-size: 13px; color: #3a3238; }
  .notice { margin: 0 0 18px; padding: 12px 14px; border: 2px solid #5c1123; background: #fff; font-size: 13px; font-weight: 700; line-height: 1.5; }
  .ticket { display: flex; justify-content: space-between; gap: 22px; margin: 0 0 18px; padding: 22px; background: #ffffff; border: 2px solid #070608; border-left: 8px solid #5c1123; page-break-inside: avoid; }
  .ticket-main { min-width: 0; flex: 1; }
  .ticket-brand { display: flex; align-items: center; gap: 10px; margin-bottom: 14px; }
  .ticket-brand strong { display: block; font-size: 13px; letter-spacing: .14em; }
  .ticket-brand span { display: block; margin-top: 2px; font-size: 9px; letter-spacing: .18em; text-transform: uppercase; color: #7a6320; }
  .ticket-cat { display: inline-block; margin-bottom: 8px; padding: 4px 9px; background: #070608; color: #e7c98b; font-size: 10px; font-weight: 700; letter-spacing: .16em; text-transform: uppercase; }
  .ticket-comp { display: inline-block; margin: 0 0 8px 6px; padding: 4px 9px; background: #5c1123; color: #ffffff; font-size: 10px; font-weight: 700; letter-spacing: .14em; text-transform: uppercase; }
  .ticket h1 { margin: 0 0 12px; font-size: 24px; line-height: 1.1; text-transform: uppercase; letter-spacing: -.01em; }
  dl { margin: 0; display: grid; gap: 7px; }
  dl div { display: grid; grid-template-columns: 120px 1fr; gap: 8px; }
  dt { font-size: 9px; font-weight: 700; letter-spacing: .14em; text-transform: uppercase; color: #6b625c; padding-top: 2px; }
  dd { margin: 0; font-size: 13px; font-weight: 600; }
  .ticket-warn { margin: 14px 0 0; font-size: 11px; line-height: 1.5; color: #5a5048; }
  .ticket-qr { flex: none; display: grid; justify-items: center; align-content: center; gap: 6px; text-align: center; }
  .ticket-qr svg { width: 190px; height: 190px; display: block; }
  .ticket-qr span { font-size: 9px; font-weight: 700; letter-spacing: .18em; color: #3a3238; }
  .ticket-code { max-width: 190px; font-family: Consolas, Menlo, monospace; font-size: 9px; line-height: 1.4; letter-spacing: .02em; color: #3a3238; word-break: break-all; }
  .sheet-foot { margin-top: 16px; padding-top: 12px; border-top: 1px solid #b9b0a4; font-size: 11px; color: #5a5048; line-height: 1.6; }
  @media (max-width: 620px) { .ticket { flex-direction: column; } .ticket-qr svg { width: 220px; height: 220px; } dl div { grid-template-columns: 1fr; gap: 1px; } }
  @media print { body { padding: 8mm; background: #fff; } .notice { background: #fff; } }
</style>
</head>
<body>
<div class="sheet">
  <div class="sheet-head">
    <h1>Rio de Janeiro — Event Tickets</h1>
    <p>Order ${esc(o.ref)} · ${esc(fullName(o))} · ${esc(o.eventTitle)}</p>
    <p>${esc(eventWhen(o))} · ${esc(o.eventVenue || 'Hamugembe, Bukoba, Kagera, Tanzania')}</p>
    <p>${tickets.length} ${ticketsWord(tickets.length)} · ${isComp ? 'Complimentary tickets (not a paid purchase)' : (isTest ? `TEST tickets (demonstration only) · TZS 0 charged · Value shown ${fmtTZS(o.totalTZS)}` : `Paid ${fmtTZS(o.totalTZS)} · Payment ${esc((o.payment && o.payment.status) || o.status)}`)}</p>
  </div>
  <p class="notice">${esc(isTest ? TEST_WARNING_TEXT : WARNING_TEXT)}</p>
  ${cards}
  <p class="sheet-foot">Each ticket has its own unique QR code and can be checked in only once. Staff verify every QR code against the Rio de Janeiro ticketing system at the entrance; if a QR code cannot be scanned, staff can enter the ticket code printed under it. If you have any questions contact Rio de Janeiro on WhatsApp ${esc(contact.phoneDisplay || '+255 714 948 693')}.</p>
</div>
</body>
</html>`;
  }

  function downloadAllTickets() {
    if (!order || order.status !== 'completed') return;
    const html = buildTicketsFileHTML(order);
    downloadBlob(`${order.isTest ? 'rio-de-janeiro-TEST-tickets' : 'rio-de-janeiro-tickets'}-${safeFilePart(order.ref)}.html`, 'text/html;charset=utf-8', html);
  }

  /* -------------------------------------------------------------- COMPLETED */
  function ticketCardHTML(t) {
    const statusLabel = t.status === 'valid' ? 'Valid' : (t.status === 'used' ? 'Already used' : 'Cancelled');
    const comp = t.complimentary;
    const isTest = !!t.isTest;
    return `
    <article class="ticket-card${comp ? ' is-complimentary' : ''}" data-ticket-id="${esc(t.id)}">
      <div class="ticket-card-qr">
        <canvas data-ticket-qr="${esc(verifyUrlFor(t))}" role="img" aria-label="QR code for ticket ${esc(t.id)}"></canvas>
        <button type="button" class="adm-btn adm-btn--outline adm-btn--sm" data-download-one="${esc(t.id)}">Save QR (PNG)</button>
      </div>
      <div class="ticket-card-info">
        <div class="ticket-badges">
          <span class="ticket-cat-badge">${esc(t.categoryName)}</span>
          ${comp ? '<span class="ticket-comp-badge">Complimentary</span>' : ''}
          ${isTest ? '<span class="ticket-comp-badge">TEST TICKET</span>' : ''}
          <span class="ticket-status-badge is-${esc(t.status)}">${esc(statusLabel)}</span>
        </div>
        <h3 class="ticket-event">${esc(t.eventTitle)}</h3>
        <dl class="ticket-meta">
          <div><dt>Ticket ID</dt><dd>${esc(t.id)}</dd></div>
          <div><dt>Ticket Holder</dt><dd>${esc(t.customerName)}</dd></div>
          <div><dt>Event Date</dt><dd>${esc(fmtDate(t.eventDate) || 'To be announced')}${t.eventStartTime ? ` · ${esc(t.eventStartTime)}` : ''}</dd></div>
          <div><dt>Venue</dt><dd>${esc(t.eventVenue || 'Hamugembe, Bukoba, Kagera, Tanzania')}</dd></div>
          <div><dt>Price</dt><dd>${comp ? 'Complimentary' : fmtTZS(t.priceTZS)}</dd></div>
          <div><dt>Status</dt><dd>${esc(statusLabel)}</dd></div>
          ${t.token ? `<div><dt>Ticket Code (manual entry)</dt><dd class="ticket-token">${esc(t.token)}</dd></div>` : ''}
        </dl>
        <p class="ticket-scan-note">${isTest ? 'TEST TICKET — demonstration only, not valid for admission. Scan it at the test verification page; each test ticket can be checked in once.' : 'Present this QR code at the entrance. It is scanned once — each ticket admits one person.'}</p>
      </div>
    </article>`;
  }

  function renderCompleted(o) {
    hideRioLoader();
    const tickets = o.tickets || [];
    const isComp = o.kind === 'complimentary';
    const isTest = !!o.isTest;
    const paidTotal = Number(o.totalTZS || 0);

    setHero(
      isTest ? 'Test Tickets — Demonstration Only' : (isComp ? 'Complimentary Tickets' : 'Payment Confirmed'),
      isTest ? 'Your <em>test tickets</em> are ready.' : 'Your tickets <em>are ready.</em>',
      isTest
        ? 'Simulated test payment completed — no money was charged. Download and save your test tickets now. They are for demonstration only and cannot be used for admission.'
        : (isComp
          ? 'These tickets were issued by Rio de Janeiro staff as complimentary. Download and save them now.'
          : 'Your mobile-money payment was verified by Snippe. Download and save your tickets now.')
    );
    document.title = isTest ? 'TEST Tickets (Demonstration Only) | Rio de Janeiro' : (isComp ? 'Complimentary Tickets Confirmed | Rio de Janeiro' : 'Payment Confirmed — Your Tickets | Rio de Janeiro');

    const shareText = isTest
      ? `TEST TICKETS (demonstration only, no payment made) for ${o.eventTitle} (${eventWhen(o)}) — test order ${o.ref}.`
      : (isComp
        ? `My tickets for ${o.eventTitle} (${eventWhen(o)}) — order ${o.ref}.`
        : `I have my tickets for ${o.eventTitle} (${eventWhen(o)}) — order ${o.ref}.`);

    root.innerHTML = `
      <div class="confirm-stack">
        <div class="confirm-banner is-success" role="status">
          <span class="confirm-banner-icon" aria-hidden="true">
            <svg viewBox="0 0 24 24" fill="none"><circle cx="12" cy="12" r="10" stroke="currentColor" stroke-width="1.6"/><path d="m7.5 12.5 3 3 6-7" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>
          </span>
          <div>
            <strong>${isTest ? 'Test payment simulated — no charge' : (isComp ? 'Complimentary tickets issued' : 'Payment confirmed')}</strong>
            <span>${isTest ? 'TZS 0 charged. Demonstration tickets issued for testing only.' : (isComp ? 'No payment is required for this order.' : `${fmtTZS(paidTotal)} received and verified via Snippe.`)} Order reference <b>${esc(o.ref)}</b>.</span>
          </div>
        </div>

        <div class="confirm-summary">
          <div class="confirm-summary-grid">
            <div><span>Event</span><strong>${esc(o.eventTitle)}</strong></div>
            <div><span>Date &amp; Time</span><strong>${esc(eventWhen(o))}</strong></div>
            <div><span>Venue</span><strong>${esc(o.eventVenue || 'Hamugembe, Bukoba, Kagera, Tanzania')}</strong></div>
            <div><span>Ticket Holder</span><strong>${esc(fullName(o))}</strong></div>
            <div><span>Number of Tickets</span><strong>${tickets.length} ${ticketsWord(tickets.length)}</strong></div>
            <div><span>${isTest ? 'Test Total (not charged)' : (isComp ? 'Order Type' : 'Total Paid')}</span><strong>${isComp ? 'Complimentary' : fmtTZS(paidTotal)}</strong></div>
          </div>
          <ul class="confirm-items">
            ${(o.items || []).map((it) => `<li><span>${it.qty} × ${esc(it.categoryName)}</span><b>${isComp ? 'Complimentary' : `${fmtTZS(it.unitPriceTZS)} each · ${fmtTZS(it.lineTotalTZS)}`}</b></li>`).join('')}
          </ul>
        </div>

        <div class="confirm-warning" role="alert">
          <svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M12 3 2.5 20h19L12 3Z" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"/><path d="M12 10v4.5M12 17.2v.3" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/></svg>
          <p>${esc(isTest ? TEST_WARNING_TEXT : WARNING_TEXT)}</p>
        </div>

        <div class="confirm-actions">
          <button type="button" class="btn btn-gold confirm-download-btn" id="download-tickets-btn">
            <svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M12 3v12M7 10l5 5 5-5M4 20h16" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>
            DOWNLOAD MY TICKETS
          </button>
          <button type="button" class="btn btn-outline" id="print-tickets-btn">Print Tickets</button>
          <a class="btn btn-outline" href="${esc(waUrl(`${shareText} ${orderLink()}`))}" target="_blank" rel="noopener noreferrer">Share on WhatsApp</a>
          <button type="button" class="btn btn-outline" id="copy-order-link">Copy Order Link</button>
        </div>
        <p class="confirm-save-note">Your tickets are <strong>not emailed or sent by SMS automatically</strong>. Tap <strong>DOWNLOAD MY TICKETS</strong> to save a file containing all ${tickets.length} ${ticketsWord(tickets.length)} and their QR codes, or print this page. Keep the file safe — you will need it at the entrance. This page can be reopened with the order link above.</p>
        <p class="confirm-copy-status" id="confirm-copy-status" role="status"></p>

        <div class="ticket-grid" id="ticket-grid">
          ${tickets.map(ticketCardHTML).join('')}
        </div>

        <div class="confirm-help">
          <h3>Need help with your order?</h3>
          <p>Contact Rio de Janeiro on WhatsApp and quote order reference <b>${esc(o.ref)}</b>.</p>
          <a class="btn btn-outline" href="${esc(waUrl(`Hello Rio de Janeiro, I need help with my ticket order ${o.ref} for ${o.eventTitle}.`))}" target="_blank" rel="noopener noreferrer">WhatsApp About This Order</a>
        </div>
      </div>`;

    drawTicketQrs(root);

    const dl = document.getElementById('download-tickets-btn');
    dl?.addEventListener('click', () => {
      try {
        downloadAllTickets();
        setCopyStatus('Tickets file downloaded. Open it anytime to view or print your QR codes.');
      } catch (err) {
        setCopyStatus(`Download failed: ${err.message}`, true);
      }
    });
    document.getElementById('print-tickets-btn')?.addEventListener('click', () => window.print());
    document.getElementById('copy-order-link')?.addEventListener('click', async () => {
      const ok = await copyText(orderLink());
      setCopyStatus(ok ? 'Order link copied. Keep it private — anyone with it can view your tickets.' : 'Could not copy automatically. Copy the page URL from your browser.', !ok);
    });
    root.querySelectorAll('[data-download-one]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const t = tickets.find((x) => x.id === btn.dataset.downloadOne);
        if (!t) return;
        try {
          qrLib.download(verifyUrlFor(t), `rio-ticket-${safeFilePart(t.id)}.png`);
        } catch (err) { setCopyStatus(`Could not save QR: ${err.message}`, true); }
      });
    });
  }

  function setCopyStatus(message, isError) {
    const el = document.getElementById('confirm-copy-status');
    if (!el) return;
    el.textContent = message || '';
    el.classList.toggle('is-error', Boolean(isError));
  }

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

  /* ---------------------------------------------------------------- PENDING */
  function holdDeadline(o) {
    const candidates = [];
    if (o.payment && o.payment.expiresAt) candidates.push(Date.parse(o.payment.expiresAt));
    if (o.holdExpiresAt) candidates.push(Date.parse(o.holdExpiresAt));
    const valid = candidates.filter((n) => Number.isFinite(n));
    if (!valid.length) return 0;
    // Show the provider payment expiry when available (the hold may include extra grace seconds).
    return o.payment && o.payment.expiresAt ? Date.parse(o.payment.expiresAt) : Math.min(...valid);
  }

  function updateCountdown() {
    const el = document.getElementById('pay-countdown');
    if (!el || !order) return;
    const deadline = holdDeadline(order);
    if (!deadline) { el.textContent = 'Waiting for confirmation…'; return; }
    const left = Math.max(0, Math.round((deadline - Date.now()) / 1000));
    if (left <= 0) {
      el.textContent = 'Request time elapsed — confirming final status…';
      return;
    }
    const m = Math.floor(left / 60);
    const s = String(left % 60).padStart(2, '0');
    el.textContent = `${m}:${s}`;
  }

  function renderPending(o) {
    hideRioLoader();
    const isProcessing = o.status === 'processing';
    const net = networkLabel(o);
    setHero(
      isProcessing ? 'Payment Processing' : 'Waiting For Payment',
      'Check your <em>phone.</em>',
      `We are waiting for Snippe to confirm your mobile-money payment for order ${o.ref}.`
    );
    document.title = 'Waiting for Payment | Rio de Janeiro';

    root.innerHTML = `
      <div class="confirm-stack confirm-stack--narrow">
        <div class="confirm-banner is-pending" role="status">
          <span class="confirm-banner-icon confirm-spinner" aria-hidden="true"></span>
          <div>
            <strong id="pay-banner-title">${isProcessing ? 'USSD prompt re-sent — approve it on your phone' : 'Approve the payment prompt on your phone'}</strong>
            <span>Order reference <b>${esc(o.ref)}</b> · Status: <b id="pay-status-label">${isProcessing ? 'Processing' : 'Pending'}</b></span>
          </div>
        </div>

        ${o.stockException ? '' : `<p class="pay-hold-note">Your ${(o.items || []).reduce((n, it) => n + it.qty, 0)} ${ticketsWord((o.items || []).reduce((n, it) => n + it.qty, 0))} ${(o.items || []).reduce((n, it) => n + it.qty, 0) === 1 ? 'is' : 'are'} reserved for you until the payment request expires. Unpaid reservations are released automatically.</p>`}

        <div class="pay-panel">
          <div class="pay-amount-row">
            <div>
              <span class="pay-label">Amount to pay</span>
              <strong class="pay-amount">${fmtTZS(o.totalTZS)}</strong>
            </div>
            <div class="pay-timer">
              <span class="pay-label">Time remaining</span>
              <strong id="pay-countdown" aria-live="off">—</strong>
            </div>
          </div>
          <ol class="pay-steps">
            <li><b>Check your phone</b> for the mobile-money USSD prompt or PIN request sent to <strong>${esc(o.paymentPhone || o.customerPhone || '')}</strong>${net ? ` (${esc(net)})` : ''}.</li>
            <li><b>Enter your mobile-money PIN</b> on your phone to approve the payment of <strong>${fmtTZS(o.totalTZS)}</strong>.</li>
            <li><b>Wait on this page.</b> Tickets appear automatically the moment Snippe verifies your payment. Never close this page until you have downloaded your tickets.</li>
          </ol>
          <p class="pay-note">Didn’t get a prompt? You can resend the USSD prompt below. Only one payment request can be active at a time. Tickets are issued strictly after Snippe confirms your payment — never from a screenshot, SMS or verbal claim.</p>
          <div class="pay-actions">
            <button type="button" class="btn btn-gold" id="resend-push-btn">Resend USSD Prompt</button>
            <button type="button" class="btn btn-outline" id="refresh-status-btn">Refresh Status</button>
            <button type="button" class="btn btn-outline" id="copy-pending-link">Copy Order Link</button>
          </div>
          <p class="pay-action-status" id="pay-action-status" role="status"></p>
        </div>

        <div class="confirm-summary">
          <div class="confirm-summary-grid">
            <div><span>Event</span><strong>${esc(o.eventTitle)}</strong></div>
            <div><span>Date &amp; Time</span><strong>${esc(eventWhen(o))}</strong></div>
            <div><span>Ticket Holder</span><strong>${esc(fullName(o))}</strong></div>
            <div><span>Mobile Number</span><strong>${esc(o.paymentPhone || o.customerPhone || '')}</strong></div>
          </div>
          <ul class="confirm-items">
            ${(o.items || []).map((it) => `<li><span>${it.qty} × ${esc(it.categoryName)}</span><b>${fmtTZS(it.lineTotalTZS)}</b></li>`).join('')}
          </ul>
          <div class="review-total"><span>Total to pay</span><strong>${fmtTZS(o.totalTZS)}</strong></div>
        </div>
        <p class="pay-save-note">Save this order link (or keep this tab open). If you close the page you can return with the link to see your payment status and download your tickets.</p>
      </div>`;

    updateCountdown();
    clearInterval(countdownTimer);
    countdownTimer = setInterval(updateCountdown, 1000);

    document.getElementById('resend-push-btn')?.addEventListener('click', resendPush);
    document.getElementById('refresh-status-btn')?.addEventListener('click', async () => {
      setPayAction('Checking the latest status with the server…');
      await pollOnce();
    });
    document.getElementById('copy-pending-link')?.addEventListener('click', async () => {
      const ok = await copyText(orderLink());
      setPayAction(ok ? 'Order link copied. Keep it private.' : 'Could not copy automatically. Copy the page URL from your browser.', !ok);
    });
  }

  function setPayAction(message, isError) {
    const el = document.getElementById('pay-action-status');
    if (!el) return;
    el.textContent = message || '';
    el.classList.toggle('is-error', Boolean(isError));
  }

  async function resendPush() {
    if (pushing || !order) return;
    pushing = true;
    const btn = document.getElementById('resend-push-btn');
    if (btn) { btn.disabled = true; btn.textContent = 'Sending Prompt…'; }
    setPayAction('Asking Snippe to resend the USSD prompt…');
    try {
      const updated = await store.pushOrder(REF, TOKEN);
      order = updated;
      if (updated.status === 'pending' || updated.status === 'processing') {
        setPayAction('USSD prompt re-sent. Check your phone and enter your PIN to approve the payment.');
        const lbl = document.getElementById('pay-status-label');
        if (lbl) lbl.textContent = updated.status === 'processing' ? 'Processing' : 'Pending';
        const title = document.getElementById('pay-banner-title');
        if (title && updated.status === 'processing') title.textContent = 'USSD prompt re-sent — approve it on your phone';
      } else {
        handleOrder(updated);
      }
    } catch (err) {
      if (err.code === 'not_pending') {
        setPayAction('This payment is no longer pending. Refreshing your order…');
        await pollOnce();
      } else if (err.code === 'push_failed') {
        setPayAction(err.message || 'Your network did not accept a new USSD prompt. Please dial your mobile-money menu or wait for the original prompt.', true);
      } else if (err.status === 429) {
        setPayAction('Please wait a moment before requesting another prompt.', true);
      } else {
        setPayAction(err.message || 'Could not resend the prompt. Please try again.', true);
      }
    } finally {
      pushing = false;
      const b = document.getElementById('resend-push-btn');
      if (b) { b.disabled = false; b.textContent = 'Resend USSD Prompt'; }
    }
  }

  /* -------------------------------------------------- FAILED / CANCELLED ETC. */
  function renderUnsuccessful(o) {
    hideRioLoader();
    const status = o.status;
    const meta = {
      failed: {
        eyebrow: 'Payment Failed',
        title: 'Payment <em>not completed.</em>',
        lead: o.failureReason || 'The mobile-money payment did not go through. No tickets were issued and any reserved tickets have been released.',
        label: 'Payment failed',
      },
      cancelled: {
        eyebrow: 'Payment Cancelled',
        title: 'Payment <em>cancelled.</em>',
        lead: o.failureReason || 'The payment request was cancelled or expired before it was approved. No tickets were issued and any reserved tickets have been released.',
        label: 'Payment cancelled',
      },
      expired: {
        eyebrow: 'Reservation Expired',
        title: 'Payment <em>expired.</em>',
        lead: 'The payment was not confirmed before the reservation time limit, so the reserved tickets were released. No money was taken by this order and no tickets were issued.',
        label: 'Reservation expired',
      },
      reversed: {
        eyebrow: 'Payment Reversed',
        title: 'Payment <em>reversed.</em>',
        lead: o.failureReason || 'This payment was reversed by the payment provider. Its tickets have been cancelled and are not valid for entry.',
        label: 'Payment reversed',
      },
    }[status] || { eyebrow: 'Order Update', title: 'Order <em>not completed.</em>', lead: o.failureReason || 'This order is not completed.', label: status };

    setHero(meta.eyebrow, meta.title, meta.lead);
    document.title = `${meta.eyebrow} | Rio de Janeiro`;
    const retryHref = `event.html?id=${encodeURIComponent(o.eventId)}`;

    root.innerHTML = `
      <div class="confirm-stack confirm-stack--narrow">
        <div class="confirm-banner is-error" role="alert">
          <span class="confirm-banner-icon" aria-hidden="true">
            <svg viewBox="0 0 24 24" fill="none"><circle cx="12" cy="12" r="10" stroke="currentColor" stroke-width="1.6"/><path d="m8 8 8 8M16 8l-8 8" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/></svg>
          </span>
          <div>
            <strong>${esc(meta.label)} · No tickets issued</strong>
            <span>${esc(o.failureReason || meta.lead)}</span>
          </div>
        </div>

        <div class="confirm-summary">
          <div class="confirm-summary-grid">
            <div><span>Order Reference</span><strong>${esc(o.ref)}</strong></div>
            <div><span>Event</span><strong>${esc(o.eventTitle)}</strong></div>
            <div><span>Date &amp; Time</span><strong>${esc(eventWhen(o))}</strong></div>
            <div><span>Ticket Holder</span><strong>${esc(fullName(o))}</strong></div>
            <div><span>Amount</span><strong>${fmtTZS(o.totalTZS)}</strong></div>
            <div><span>Status</span><strong>${esc(meta.label)}</strong></div>
          </div>
          <ul class="confirm-items">
            ${(o.items || []).map((it) => `<li><span>${it.qty} × ${esc(it.categoryName)}</span><b>${fmtTZS(it.lineTotalTZS)}</b></li>`).join('')}
          </ul>
        </div>

        <div class="confirm-actions">
          ${status !== 'reversed' ? `<a class="btn btn-gold" href="${esc(retryHref)}">Try Again</a>` : ''}
          <a class="btn btn-outline" href="events.html">View Events</a>
          <a class="btn btn-outline" href="${esc(waUrl(`Hello Rio de Janeiro, I need help with my ticket order ${o.ref} for ${o.eventTitle} (status: ${status}).`))}" target="_blank" rel="noopener noreferrer">WhatsApp Support</a>
        </div>
        <p class="pay-save-note">If your mobile-money balance was debited but this page shows a failed or cancelled payment, contact Rio de Janeiro on WhatsApp with order reference <b>${esc(o.ref)}</b> before trying again. Tickets are only issued after Snippe verifies a completed payment.</p>
      </div>`;
  }

  /* ---------------------------------------------------------------- ROUTING */
  function renderNotFound(message) {
    hideRioLoader();
    setHero('Order Not Found', 'We could not find <em>that order.</em>', '');
    document.title = 'Order Not Found | Rio de Janeiro';
    root.innerHTML = `
      <div class="confirm-stack confirm-stack--narrow">
        <div class="confirm-banner is-error" role="alert">
          <span class="confirm-banner-icon" aria-hidden="true">
            <svg viewBox="0 0 24 24" fill="none"><circle cx="12" cy="12" r="10" stroke="currentColor" stroke-width="1.6"/><path d="m8 8 8 8M16 8l-8 8" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/></svg>
          </span>
          <div><strong>Order unavailable</strong><span>${esc(message || 'This order link is invalid, incomplete or has expired. Please use the full link from your checkout.')}</span></div>
        </div>
        <div class="confirm-actions">
          <a class="btn btn-gold" href="events.html">Browse Events</a>
          <a class="btn btn-outline" href="${esc(waUrl('Hello Rio de Janeiro, I need help finding my ticket order.'))}" target="_blank" rel="noopener noreferrer">WhatsApp Us</a>
        </div>
      </div>`;
  }

  function handleOrder(o) {
    order = o;
    const previous = lastStatus;
    lastStatus = o.status;
    clearTimers();
    if (o.status === 'completed') {
      try {
        const saved = JSON.parse(sessionStorage.getItem(PENDING_KEY) || 'null');
        if (saved && saved.ref === o.ref) sessionStorage.removeItem(PENDING_KEY);
      } catch (_) { /* ignore */ }
      renderCompleted(o);
      return;
    }
    if (o.status === 'pending' || o.status === 'processing') {
      renderPending(o);
      pollTimer = setTimeout(pollOnce, 3000);
      return;
    }
    renderUnsuccessful(o);
    // Snippe can deliver a late payment.completed after a failed, cancelled or
    // locally expired payment. Keep checking quietly for a while so the page
    // flips to the tickets as soon as the server has verified that payment.
    if (LATE_WATCHABLE.includes(o.status) && Date.now() < watchDeadline) {
      pollTimer = setTimeout(pollOnce, LATE_POLL_MS);
    }
    void previous;
  }

  async function pollOnce() {
    if (!REF || !TOKEN) return;
    clearTimeout(pollTimer);
    try {
      const fresh = await store.getOrder(REF, TOKEN);
      const freshStatus = fresh.status;
      if (order && freshStatus === order.status && ['pending', 'processing'].includes(freshStatus)) {
        // Same open status: update data in place so the page does not flicker
        // and any message / focused button stays intact.
        order = fresh;
        pollTimer = setTimeout(pollOnce, 3000);
        return;
      }
      if (order && freshStatus === order.status && LATE_WATCHABLE.includes(freshStatus)) {
        // Still unsuccessful: keep watching quietly for a late verified payment.
        order = fresh;
        if (Date.now() < watchDeadline) pollTimer = setTimeout(pollOnce, LATE_POLL_MS);
        return;
      }
      // Completed, a different state, or a late payment arriving: render it.
      handleOrder(fresh);
    } catch (err) {
      if (err.status === 404) {
        clearTimers();
        renderNotFound(err.message);
        return;
      }
      setPayAction('Connection problem while checking status. Retrying…', true);
      const st = order && order.status;
      if (!st || ['pending', 'processing'].includes(st) || (LATE_WATCHABLE.includes(st) && Date.now() < watchDeadline)) {
        pollTimer = setTimeout(pollOnce, 5000);
      }
    }
  }

  async function init() {
    if (!REF || !TOKEN || !/^RJ-[A-Z0-9]{4,16}$/i.test(REF)) {
      renderNotFound();
      return;
    }
    watchDeadline = Date.now() + LATE_WATCH_MS;
    try {
      await store.ready();
      const fresh = await store.getOrder(REF, TOKEN);
      handleOrder(fresh);
    } catch (err) {
      if (err.status === 404) renderNotFound(err.message);
      else renderNotFound(err.message || 'Could not load this order right now. Please try again.');
    }
  }

  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState !== 'visible' || !order) return;
    const st = order.status;
    if (['pending', 'processing'].includes(st) || (LATE_WATCHABLE.includes(st) && Date.now() < watchDeadline)) {
      clearTimeout(pollTimer);
      pollOnce();
    }
  });

  init();
})();
