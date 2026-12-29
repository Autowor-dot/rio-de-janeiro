/* ==========================================================================
   Rio de Janeiro — Local QR Code Rendering
   --------------------------------------------------------------------------
   Wraps the locally vendored, MIT-licensed `qrcode-generator` library
   (assets/vendor/qrcode-generator.js). No external API or network needed.

   Used for two different kinds of QR codes:
   * Event link QR (admin dashboard): opens the public event page.
   * Ticket QR (confirmation page / downloaded tickets): encodes the opaque
     ticket verification URL (/verify.html?t=<token>) checked by staff. The QR
     is NOT proof by itself — the server decides valid / used / cancelled.

   No logo overlay is placed inside the QR matrix so scannability stays high;
   the official Rio de Janeiro logo is displayed separately alongside it.
   ========================================================================== */
(function () {
  'use strict';

  function makeQR(url) {
    if (typeof window.qrcode !== 'function') {
      throw new Error('Local QR library did not load (assets/vendor/qrcode-generator.js).');
    }
    const qr = window.qrcode(0, 'M'); // Auto version, medium error correction
    const bytes = new TextEncoder().encode(String(url));
    let binary = '';
    bytes.forEach((b) => { binary += String.fromCharCode(b); });
    qr.addData(binary, 'Byte');
    qr.make();
    return qr;
  }

  function draw(canvas, url, targetPx) {
    const qr = makeQR(url);
    const count = qr.getModuleCount();
    const quiet = 4;
    const modules = count + quiet * 2;
    const scale = Math.max(2, Math.floor((targetPx || 300) / modules));
    const size = modules * scale;

    canvas.width = size;
    canvas.height = size;
    const ctx = canvas.getContext('2d');
    ctx.fillStyle = '#ffffff';
    ctx.fillRect(0, 0, size, size);
    ctx.fillStyle = '#070608';
    for (let row = 0; row < count; row++) {
      for (let col = 0; col < count; col++) {
        if (qr.isDark(row, col)) {
          ctx.fillRect((col + quiet) * scale, (row + quiet) * scale, scale, scale);
        }
      }
    }
    return { size, version: count };
  }

  function toDataURL(url, targetPx) {
    const canvas = document.createElement('canvas');
    draw(canvas, url, targetPx || 720);
    return canvas.toDataURL('image/png');
  }

  /** Inline SVG string (no scripts, no external resources) for downloadable ticket files. */
  function toSVG(url, opts) {
    const options = opts || {};
    const qr = makeQR(url);
    const count = qr.getModuleCount();
    const quiet = 4;
    const size = count + quiet * 2;
    const px = Math.max(120, Math.round(Number(options.px) || size * 6));
    let d = '';
    for (let row = 0; row < count; row++) {
      for (let col = 0; col < count; col++) {
        if (qr.isDark(row, col)) {
          d += `M${col + quiet} ${row + quiet}h1v1h-1z`;
        }
      }
    }
    const label = String(options.label || 'QR code').replace(/[&<>"']/g, (ch) => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[ch]));
    return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${size} ${size}" width="${px}" height="${px}" shape-rendering="crispEdges" role="img" aria-label="${label}"><rect width="${size}" height="${size}" fill="#ffffff"/><path d="${d}" fill="#070608"/></svg>`;
  }

  function download(url, filename) {
    const dataUrl = toDataURL(url, 900);
    const a = document.createElement('a');
    a.href = dataUrl;
    a.download = filename || 'rio-de-janeiro-event-qr.png';
    document.body.appendChild(a);
    a.click();
    a.remove();
  }

  window.RIO_QR = { draw, toDataURL, toSVG, download, makeQR };
})();
