/* ==========================================================================
   Rio de Janeiro — Staff Ticket Verification & Check-In
   --------------------------------------------------------------------------
   Requires an authenticated administrator session (server-side cookie).
   The ticket's opaque token (from its QR code: /verify.html?t=<token>) is
   looked up on the server. Only an explicit "Check In Ticket" action marks
   the ticket as used, and the server does that atomically so the same ticket
   can never be admitted twice.

   Read-only lookups: already_used / cancelled / invalid / valid.
   Check-in outcomes: checked_in (200) or an explanatory conflict.
   ========================================================================== */
(function () {
  'use strict';

  const auth = window.RIO_AUTH;
  const store = window.RIO_STORE;
  const $ = (s) => document.querySelector(s);

  const form = $('#verify-form');
  const input = $('#verify-token');
  const submitBtn = $('#verify-submit');
  const resultEl = $('#verify-result');
  const cameraWrap = $('#verify-camera-wrap');
  const cameraBtn = $('#verify-camera-btn');
  const video = $('#verify-video');

  let currentToken = '';
  let lastLookup = null;
  let busy = false;
  let scanning = false;
  let scanStream = null;
  let scanTimer = null;

  function esc(str) {
    return String(str ?? '').replace(/[&<>"']/g, (ch) => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[ch]));
  }

  function fmtDate(iso) {
    return store.formatDateLabel(iso) || 'To be announced';
  }

  function fmtDateTime(iso) {
    if (!iso) return '—';
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso);
    return d.toLocaleString('en-GB', { day: '2-digit', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit' });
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

  /** Accepts a raw token, a full verification URL, or a full URL with extra params. */
  function extractToken(raw) {
    let value = String(raw || '').trim();
    if (!value) return '';
    if (/^https?:\/\//i.test(value) || value.includes('verify.html')) {
      try {
        const url = new URL(value, window.location.href);
        const t = url.searchParams.get('t');
        if (t) return t.trim();
      } catch (_) { /* fall through to raw value */ }
    }
    if (value.includes('?')) {
      try {
        const t = new URLSearchParams(value.slice(value.indexOf('?') + 1)).get('t');
        if (t) return t.trim();
      } catch (_) { /* ignore */ }
    }
    return value;
  }

  function ticketDetailsHTML(t, opts) {
    const o = opts || {};
    return `
      <dl class="verify-ticket-dl">
        <div><dt>Event</dt><dd>${esc(t.eventTitle)}</dd></div>
        <div><dt>Ticket Holder</dt><dd>${esc(t.customerName)}</dd></div>
        <div><dt>Ticket Category</dt><dd>${esc(t.categoryName)}${t.complimentary ? ' <span class="ticket-comp-badge">Complimentary</span>' : ''}${t.isTest ? ' <span class="ticket-comp-badge">TEST TICKET</span>' : ''}</dd></div>
        <div><dt>Ticket Type</dt><dd>${t.isTest ? '<b>TEST — demonstration only (not real admission)</b>' : 'Real ticket'}</dd></div>
        <div><dt>Event Date</dt><dd>${esc(fmtDate(t.eventDate))}${t.eventStartTime ? ` · ${esc(t.eventStartTime)}` : ''}</dd></div>
        <div><dt>Venue</dt><dd>${esc(t.eventVenue || 'Rio de Janeiro, Bukoba')}</dd></div>
        <div><dt>Ticket ID</dt><dd>${esc(t.id)}</dd></div>
        <div><dt>Order Reference</dt><dd>${esc(t.orderRef)}</dd></div>
        <div><dt>Ticket Status</dt><dd>${esc(String(t.status || '').toUpperCase())}</dd></div>
        ${o.checkInNote ? `<div><dt>Check-In</dt><dd>${esc(o.checkInNote)}</dd></div>` : ''}
        ${t.usedAt ? `<div><dt>Checked In At</dt><dd>${esc(fmtDateTime(t.usedAt))}</dd></div>` : ''}
        ${t.usedBy ? `<div><dt>Checked In By</dt><dd>${esc(t.usedBy)}</dd></div>` : ''}
        ${t.cancelledAt ? `<div><dt>Cancelled At</dt><dd>${esc(fmtDateTime(t.cancelledAt))}</dd></div>` : ''}
      </dl>`;
  }

  function renderIdle() {
    resultEl.innerHTML = `<div class="verify-state verify-state--idle">
      <strong>Ready to verify</strong>
      <p>Waiting for a ticket code. Nothing is checked in until you press <b>Check In Ticket</b> on a valid ticket.</p>
    </div>`;
  }

  function renderLookup(data) {
    lastLookup = data;
    const t = data.ticket;
    const isTest = !!(data.isTest || (t && t.isTest));
    if (data.status === 'valid' || data.status === 'valid_test') {
      resultEl.innerHTML = `
        <div class="verify-state verify-state--valid">
          <div class="verify-state-head">
            <span class="verify-mark" aria-hidden="true">✓</span>
            <div><strong>${isTest ? 'VALID TEST TICKET' : 'VALID TICKET'}</strong><span>${isTest ? 'Demonstration only — not real admission. Ready for test check-in.' : 'Not yet used — ready for check-in.'}</span></div>
          </div>
          ${ticketDetailsHTML(t)}
          <div class="verify-state-actions">
            <button type="button" class="adm-btn adm-btn--gold verify-checkin-btn" id="checkin-btn">Check In Ticket</button>
            <button type="button" class="adm-btn adm-btn--outline" id="scan-next-btn">Scan Next Ticket</button>
          </div>
          <p class="verify-warn">Press <b>Check In Ticket</b> only when this guest is entering. Check-in can be performed once.${isTest ? ' This records a <b>test</b> check-in only — it never admits a real guest.' : ''}</p>
        </div>`;
      $('#checkin-btn')?.addEventListener('click', checkInCurrent);
      $('#scan-next-btn')?.addEventListener('click', scanNext);
    } else if (data.status === 'already_used') {
      resultEl.innerHTML = `
        <div class="verify-state verify-state--used">
          <div class="verify-state-head">
            <span class="verify-mark" aria-hidden="true">!</span>
            <div><strong>ALREADY USED — DUPLICATE ENTRY REFUSED</strong><span>${isTest ? 'This TEST ticket has already been checked in and cannot be used again.' : 'This ticket has already been checked in and cannot be admitted again.'}</span></div>
          </div>
          ${ticketDetailsHTML(t, { checkInNote: 'Already used — do not admit' })}
          <div class="verify-state-actions">
            <button type="button" class="adm-btn adm-btn--outline" id="scan-next-btn">Scan Next Ticket</button>
          </div>
        </div>`;
      $('#scan-next-btn')?.addEventListener('click', scanNext);
    } else if (data.status === 'cancelled') {
      resultEl.innerHTML = `
        <div class="verify-state verify-state--cancelled">
          <div class="verify-state-head">
            <span class="verify-mark" aria-hidden="true">×</span>
            <div><strong>CANCELLED TICKET</strong><span>This ticket was cancelled (for example after a reversed payment). Do not admit.</span></div>
          </div>
          ${ticketDetailsHTML(t, { checkInNote: 'Cancelled — not valid for entry' })}
          <div class="verify-state-actions">
            <button type="button" class="adm-btn adm-btn--outline" id="scan-next-btn">Scan Next Ticket</button>
          </div>
        </div>`;
      $('#scan-next-btn')?.addEventListener('click', scanNext);
    } else {
      resultEl.innerHTML = `
        <div class="verify-state verify-state--invalid">
          <div class="verify-state-head">
            <span class="verify-mark" aria-hidden="true">×</span>
            <div><strong>INVALID TICKET</strong><span>This code does not match any ticket issued by Rio de Janeiro. Do not admit.</span></div>
          </div>
          <p class="verify-invalid-code">Code checked: <code>${esc(String(data.token || '').slice(0, 80) || '(empty)')}</code></p>
          <div class="verify-state-actions">
            <button type="button" class="adm-btn adm-btn--outline" id="scan-next-btn">Scan Next Ticket</button>
          </div>
        </div>`;
      $('#scan-next-btn')?.addEventListener('click', scanNext);
    }
  }

  function renderCheckedIn(data) {
    const t = data.ticket;
    resultEl.innerHTML = `
      <div class="verify-state verify-state--checked">
        <div class="verify-state-head">
          <span class="verify-mark" aria-hidden="true">✓</span>
          <div><strong>${(data.isTest || t.isTest) ? 'TEST TICKET CHECKED IN' : 'CHECKED IN — ADMIT GUEST'}</strong><span>${(data.isTest || t.isTest) ? 'Demonstration check-in recorded. This test ticket cannot be used again and is not real admission.' : 'Ticket validated and marked as used just now. This ticket cannot be used again.'}</span></div>
        </div>
        ${ticketDetailsHTML(t, { checkInNote: 'Checked in successfully' })}
        <div class="verify-state-actions">
          <button type="button" class="adm-btn adm-btn--gold" id="scan-next-btn">Scan Next Ticket</button>
        </div>
      </div>`;
    $('#scan-next-btn')?.addEventListener('click', scanNext);
  }

  function renderError(message) {
    resultEl.innerHTML = `<div class="verify-state verify-state--invalid">
      <div class="verify-state-head"><span class="verify-mark" aria-hidden="true">×</span>
      <div><strong>COULD NOT VERIFY</strong><span>${esc(message || 'Please try again.')}</span></div></div>
    </div>`;
  }

  function setBusy(state) {
    busy = state;
    if (submitBtn) { submitBtn.disabled = state; submitBtn.textContent = state ? 'Checking…' : 'Verify Ticket'; }
  }

  async function runLookup(rawToken, opts) {
    const options = opts || {};
    const token = extractToken(rawToken);
    if (!token) {
      renderError('Enter or scan a ticket code first.');
      input?.focus();
      return;
    }
    currentToken = token;
    if (input && input.value.trim() !== token) input.value = token;
    if (busy) return;
    setBusy(true);
    resultEl.innerHTML = `<div class="verify-state verify-state--loading"><span class="confirm-spinner" aria-hidden="true"></span><strong>Verifying ticket…</strong></div>`;
    try {
      const data = await store.lookupTicket(token);
      renderLookup(data);
      if (options.conflictMessage) {
        const note = document.createElement('p');
        note.className = 'verify-conflict-note';
        note.setAttribute('role', 'alert');
        note.textContent = options.conflictMessage;
        resultEl.querySelector('.verify-state')?.prepend(note);
      }
    } catch (err) {
      if (err.status === 401) { auth.redirectToLogin('verify.html' + window.location.search); return; }
      renderError(err.message || 'The server could not verify this ticket.');
    } finally {
      setBusy(false);
    }
  }

  async function checkInCurrent() {
    if (!currentToken || busy) return;
    const btn = $('#checkin-btn');
    if (btn) { btn.disabled = true; btn.textContent = 'Checking In…'; }
    try {
      const data = await store.checkInTicket(currentToken);
      renderCheckedIn(data);
    } catch (err) {
      if (err.status === 401) { auth.redirectToLogin('verify.html' + window.location.search); return; }
      if (err.status === 409 && (err.code === 'already_used' || err.code === 'ticket_cancelled')) {
        const message = err.code === 'already_used'
          ? 'Check-in refused: this ticket was already used.'
          : 'Check-in refused: this ticket was cancelled.';
        await runLookup(currentToken, { conflictMessage: message });
      } else if (err.status === 404) {
        await runLookup(currentToken, { conflictMessage: 'Check-in refused: this ticket does not exist.' });
      } else {
        if (btn) { btn.disabled = false; btn.textContent = 'Check In Ticket'; }
        renderError(err.message || 'Check-in failed. Please try again.');
      }
    }
  }

  function scanNext() {
    currentToken = '';
    lastLookup = null;
    if (input) { input.value = ''; input.focus(); }
    renderIdle();
    updateUrlToken('');
  }

  function updateUrlToken(token) {
    try {
      const url = new URL(window.location.href);
      if (token) url.searchParams.set('t', token);
      else url.searchParams.delete('t');
      window.history.replaceState(null, '', url.pathname + (url.search || ''));
    } catch (_) { /* ignore */ }
  }

  /* ------------------------------------------------------------ camera scan */
  function stopCamera() {
    scanning = false;
    clearTimeout(scanTimer);
    if (scanStream) {
      try { scanStream.getTracks().forEach((tr) => tr.stop()); } catch (_) { /* ignore */ }
      scanStream = null;
    }
    if (video) { try { video.pause(); } catch (_) { /* ignore */ } video.hidden = true; }
    if (cameraBtn) cameraBtn.textContent = 'Scan With Camera';
  }

  async function startCamera() {
    if (!('BarcodeDetector' in window) || !navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      renderError('Camera QR scanning is not supported by this browser. Use a barcode scanner or paste the ticket code instead.');
      return;
    }
    let detector;
    try { detector = new window.BarcodeDetector({ formats: ['qr_code'] }); }
    catch (_) {
      try { detector = new window.BarcodeDetector(); }
      catch (e2) { renderError('Camera QR scanning is not available in this browser.'); return; }
    }
    try {
      scanStream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: 'environment' }, audio: false });
    } catch (err) {
      renderError(`Camera permission was not granted (${err.name || 'error'}). Use the text field instead.`);
      return;
    }
    video.srcObject = scanStream;
    video.hidden = false;
    cameraBtn.textContent = 'Stop Camera';
    try { await video.play(); } catch (_) { /* ignore */ }
    scanning = true;
    const tick = async () => {
      if (!scanning) return;
      try {
        if (video.readyState >= 2) {
          const codes = await detector.detect(video);
          if (codes && codes.length) {
            const raw = codes[0].rawValue || '';
            const token = extractToken(raw);
            if (token) {
              stopCamera();
              if (input) input.value = token;
              await runLookup(token);
              return;
            }
          }
        }
      } catch (_) { /* keep scanning */ }
      if (scanning) scanTimer = setTimeout(tick, 350);
    };
    tick();
  }

  /* ------------------------------------------------------------------- init */
  form?.addEventListener('submit', (e) => {
    e.preventDefault();
    runLookup(input ? input.value : '');
  });

  $('#verify-logout')?.addEventListener('click', async () => {
    stopCamera();
    await auth.logout();
    window.location.replace('admin-login.html');
  });

  // Only offer camera scanning when the browser actually exposes a barcode detector.
  if ('BarcodeDetector' in window && navigator.mediaDevices && navigator.mediaDevices.getUserMedia) {
    cameraWrap.hidden = false;
    cameraBtn?.addEventListener('click', () => { if (scanning) stopCamera(); else startCamera(); });
  }

  window.addEventListener('pagehide', stopCamera);

  (async () => {
    resultEl.innerHTML = `<div class="verify-state verify-state--loading"><span class="confirm-spinner" aria-hidden="true"></span><strong>Checking staff session…</strong></div>`;
    const next = 'verify.html' + window.location.search;
    const user = await auth.requireAuth(next);
    if (!user || !user.authenticated) { hideRioLoader(); return; }
    const staff = $('#staff-email');
    if (staff) staff.textContent = user.email || '';
    try { await store.ready(); } catch (_) { /* lookup will show its own error */ }
    const initial = extractToken(new URLSearchParams(window.location.search).get('t') || '');
    if (initial) {
      if (input) input.value = initial;
      await runLookup(initial);
    } else {
      renderIdle();
    }
    hideRioLoader();
  })();
})();
