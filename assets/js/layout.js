/* ==========================================================================
   Rio de Janeiro — Shared Header, Mobile Menu & Footer Components
   Lightweight, dependency-free; mounted into every HTML page.
   ========================================================================== */
(function () {
  'use strict';

  const config = window.RIO_CONTENT || {};
  const contact = config.contact || {};
  const brand = config.brand || {};
  const messages = config.whatsappMessages || {};

  const NAV = [
    { id: 'home', label: 'Home', href: 'index.html' },
    { id: 'events', label: 'Events', href: 'events.html' },
    { id: 'experience', label: 'Experience', href: 'experience.html' },
    { id: 'gallery', label: 'Gallery', href: 'gallery.html' },
    { id: 'about', label: 'About', href: 'about.html' },
    { id: 'contact', label: 'Contact', href: 'contact.html' },
  ];

  function waUrl(message) {
    const number = String(contact.whatsappNumber || '').replace(/\D/g, '');
    const text = encodeURIComponent(message || messages.general || 'Hello Rio de Janeiro');
    return (contact.whatsappBase && number ? `https://wa.me/${number}` : 'https://wa.me/') + `?text=${text}`;
  }

  window.RIO_UTILS = { waUrl, NAV };

  const page = document.body.dataset.page || 'home';

  if (page === 'contact' && contact.mapsEmbedUrl) {
    const slot = document.getElementById('map-slot');
    if (slot) {
      const iframe = document.createElement('iframe');
      iframe.src = contact.mapsEmbedUrl;
      iframe.title = 'Rio de Janeiro location map — Hamugembe, Bukoba';
      iframe.loading = 'lazy';
      iframe.referrerPolicy = 'no-referrer-when-downgrade';
      iframe.allowFullscreen = true;
      slot.appendChild(iframe);
      slot.classList.add('is-live');
    }
  }

  const headerMount = document.querySelector('[data-site-header]');
  if (headerMount) {
    const navLinks = NAV.map((item) =>
      `<a href="${item.href}" class="nav-link${item.id === page ? ' is-active' : ''}"${item.id === page ? ' aria-current="page"' : ''} data-nav="${item.id}">${item.label}</a>`
    ).join('');

    const mobileLinks = NAV.map((item, i) =>
      `<a href="${item.href}" class="mobile-nav-link${item.id === page ? ' is-active' : ''}"${item.id === page ? ' aria-current="page"' : ''} style="--i:${i}"><span class="mobile-nav-num">${String(i + 1).padStart(2, '0')}</span> ${item.label}</a>`
    ).join('');

    headerMount.innerHTML = `
      <header class="site-header" id="site-header">
        <div class="container header-inner">
          <a class="brand" href="index.html" aria-label="Rio de Janeiro — Home">
            <img class="brand-logo" src="assets/images/logo.png" alt="Rio de Janeiro" width="452" height="463" fetchpriority="high">
            <span class="brand-location" aria-hidden="true">Bukoba<span>Tanzania</span></span>
          </a>

          <nav class="desktop-nav" aria-label="Primary navigation">
            ${navLinks}
          </nav>

          <div class="header-actions">
            <a href="${waUrl(messages.reservations)}" class="btn btn-gold btn-reserve" target="_blank" rel="noopener noreferrer">
              <span class="label-full">Reservations</span>
              <span class="label-short">Book</span>
              <svg class="btn-arrow" viewBox="0 0 20 20" fill="none" aria-hidden="true"><path d="M4 10h11M11 5l5 5-5 5" stroke="currentColor" stroke-width="1.6" stroke-linecap="square"/></svg>
            </a>
            <button class="menu-toggle" id="menu-toggle" type="button" aria-label="Open menu" aria-expanded="false" aria-controls="mobile-menu">
              <span class="menu-line"></span>
              <span class="menu-line"></span>
              <span class="menu-line"></span>
            </button>
          </div>
        </div>
      </header>

      <div class="mobile-menu" id="mobile-menu" hidden>
        <nav class="mobile-nav" aria-label="Mobile navigation">
          <p class="mobile-nav-label">Navigate</p>
          ${mobileLinks}
          <a href="${waUrl(messages.reservations)}" class="btn btn-gold btn-block mobile-nav-cta" style="--i:6" target="_blank" rel="noopener noreferrer">
            Reserve on WhatsApp
            <svg class="btn-arrow" viewBox="0 0 20 20" fill="none" aria-hidden="true"><path d="M4 10h11M11 5l5 5-5 5" stroke="currentColor" stroke-width="1.6" stroke-linecap="square"/></svg>
          </a>
          <div class="mobile-nav-foot">
            <a href="${contact.phoneHref || 'tel:+255714948693'}">${contact.phoneDisplay || '+255 714 948 693'}</a>
            <span>Hamugembe · Bukoba · Tanzania</span>
          </div>
        </nav>
      </div>`;
  }

  const footerMount = document.querySelector('[data-site-footer]');
  if (footerMount) {
    footerMount.innerHTML = `
      <footer class="site-footer">
        <div class="container">
          <div class="footer-top">
            <div class="footer-brand">
              <a class="brand" href="index.html" aria-label="Rio de Janeiro — Home">
                <img class="brand-logo" src="assets/images/logo.png" alt="Rio de Janeiro" width="452" height="463" loading="lazy" decoding="async">
                <span class="brand-location" aria-hidden="true">Bukoba<span>Tanzania</span></span>
              </a>
              <p>Hotel, bar, restaurant and entertainment in Hamugembe, Bukoba, Kagera, Tanzania.</p>
              <p class="footer-listing">Also listed as ${brand.listingName || 'Rio De Jenairo Hotel, Bar'}</p>
            </div>

            <div class="footer-col">
              <h3>Explore</h3>
              ${NAV.map((item) => `<a href="${item.href}">${item.label}</a>`).join('')}
            </div>

            <div class="footer-col">
              <h3>Connect</h3>
              <a href="${contact.phoneHref || 'tel:+255714948693'}">${contact.phoneDisplay || '+255 714 948 693'}</a>
              <a href="${waUrl(messages.general)}" target="_blank" rel="noopener noreferrer">WhatsApp</a>
              <a href="${contact.instagramUrl || 'https://www.instagram.com/riodejaneirobukoba/'}" target="_blank" rel="noopener noreferrer">Instagram</a>
              <a href="${waUrl(messages.reservations)}" target="_blank" rel="noopener noreferrer">Reservations</a>
            </div>

            <div class="footer-col">
              <h3>Location</h3>
              <p>Hamugembe<br>Bukoba, Kagera<br>Tanzania</p>
              <p class="footer-plus-code">Plus Code: ${contact.plusCode || 'MRC4+GWP, Bukoba'}</p>
              <a class="footer-link-muted" href="${contact.mapsUrl || 'https://www.google.com/maps?q=-1.3286875,31.8073125'}" target="_blank" rel="noopener noreferrer">Open in Google Maps ↗</a>
            </div>
          </div>

          <div class="footer-wordmark" aria-hidden="true">RIO DE JANEIRO</div>

          <div class="footer-bottom">
            <p>© <span id="year">${new Date().getFullYear()}</span> Rio de Janeiro. All rights reserved.</p>
            <p class="footer-bottom-place">Hamugembe · Bukoba · Tanzania</p>
            <a href="admin-login.html" class="footer-admin-link" rel="nofollow">Admin</a>
            <a href="index.html" class="back-to-top" aria-label="Back to top">Top <span aria-hidden="true">↑</span></a>
          </div>
        </div>
      </footer>`;
  }
})();
