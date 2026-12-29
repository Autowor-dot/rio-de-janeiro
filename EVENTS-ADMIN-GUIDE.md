# Rio de Janeiro — Event Management & Digital Event Links

This guide covers the admin/event system and the ticketing dashboard built on
top of the existing Rio de Janeiro Bukoba website. The six original public
pages, branding, logo, colours, fonts, navigation and footer are unchanged
apart from the subtle **Admin** link at the very bottom of the footer.

> **Ticketing, payments, server setup and Snippe configuration are documented
> in [`TICKETING-SETUP.md`](TICKETING-SETUP.md).** This file focuses on event
> management and the admin dashboard.

## 1. Running locally

There is no build step. The site is now served by the ticketing server so the
public pages, admin dashboard and API share one database (a plain static HTTP
server is no longer enough).

```powershell
# from the project folder — local demo with a fake Snippe (no account, no real money)
python server/dev_mock.py
```

Then open `http://127.0.0.1:8080/`. The launcher prints the admin login (or
uses `ADMIN_EMAIL` / `ADMIN_PASSWORD` if set). To run the real server with
your own environment variables use `python server/app.py`; see
`TICKETING-SETUP.md` for every setting. Opening the HTML files directly with
`file://` does not work: the pages need the API.

## 2. Admin access

- Login page: `admin-login.html` (also reachable from the footer **Admin** link).
- Credentials are set by the server environment variables `ADMIN_EMAIL` and
  `ADMIN_PASSWORD`. There is **no default password** in the code. On each start
  the stored admin account is created/updated from those variables; if both are
  missing and no admin exists yet, admin login is disabled and the server warns.
- Credentials are verified on the server (PBKDF2 hash). The session is an
  HttpOnly cookie (`rio_admin`, 8 hours), not readable by page scripts; Logout
  or changing `ADMIN_PASSWORD` ends it. Repeated failed logins are throttled
  (8 failures per 10 minutes per IP).
- Dashboard: `admin-dashboard.html` with **Overview, Manage Events, Create
  Event, Ticket Categories, Orders, Manual Order, Event Links & QR Codes,
  Staff Check-In, Settings, Logout**.

## 3. Creating and publishing an event

1. **Create Event** — title, description, poster image (JPG/PNG/WebP, max 8 MB,
   resized in the browser), date, start/end time, venue, category, save-as status.
2. **Ticket categories** — Normal / VIP / VVIP are editable starting rows only.
   Rename, remove or add rows; every row has a name, description, price in TZS,
   available quantity and optional sales-closing date. No price is hard-coded.
   After saving, prices and totals can also be edited in **Ticket Categories**
   (see section 4).
3. **Payment information** — optional per event, still available for manual /
   WhatsApp enquiries. Leave *"I have verified payment details…"* unchecked and
   no manual payment block is shown. When checked with all four fields filled,
   the public page shows an **Other Payment Instructions** panel below the
   online checkout, with the disclaimer that tickets are issued only through the
   verified online checkout above (or by Rio staff). Online mobile-money
   payments on the checkout are handled by Snippe and configured on the server —
   they are not per-event settings.
4. **Save as Draft** keeps the event private. **Save & Publish** (or Publish later)
   makes it public. In edit mode the neutral button becomes **Save Changes** and keeps
   the selected status, so a live event is never unpublished by accident.
   An event that already has orders or tickets cannot be deleted (refused with a
   clear message); unpublish it instead.
5. After saving, **Event Links & QR Codes** opens with the event selected:
   unique URL (`https://<your-domain>/event.html?id=<event-id>`), Copy URL,
   Open Event, Share, Download QR (PNG, ~900 px), Print QR sheet, and the official
   logo displayed separately beside the QR. The QR opens the event's **booking
   page**. It is not a ticket: tickets are issued only after a verified payment
   (or as complimentary tickets from Manual Order), and each ticket has its own
   QR code on the confirmation page. No logo is placed inside the QR matrix, to
   protect scannability.

## 4. The admin dashboard

- **Overview** — verified revenue (completed online/manual-paid payments only;
  complimentary tickets never count as revenue), paid orders, complimentary
  orders, pending payments, tickets sold, tickets reserved, tickets remaining,
  checked in, recent orders, and a system notice showing whether online
  payments and the webhook secret are configured.
- **Manage Events** — all events (drafts, published, archived) with Edit,
  Publish/Unpublish and Delete.
- **Ticket Categories** — live inventory per event and category: price,
  total available, **sold / reserved / remaining**, revenue. Add categories,
  edit price and total, hide/show a category (`Hidden` — not purchasable on the
  public page), remove a category only when it has never been used. The total
  cannot be lowered below sold + reserved; a name cannot be duplicated.
- **Orders** — every online and manual order: order reference, event, customer
  name, phone, e-mail, categories + quantities, total, payment provider
  (Snippe), payment reference, payment status, order date. Search by customer,
  reference, phone, e-mail or payment reference; filter by payment status or
  kind (paid / complimentary); open an order to see its items, payment details,
  notification rows, its individual tickets (with QR codes) and, for a pending
  payment, **Resend USSD Prompt** and **Copy Customer Link**. Pending/processing
  orders refresh automatically while the modal is open.
- **Manual Order** — place an order for a customer from the front desk:
  - *Complimentary* — free tickets issued immediately, recorded separately
    from paid orders, marked `COMPLIMENTARY` on the ticket, price TZS 0, no
    payment record and no revenue; stock is still deducted and every ticket has
    its own QR code.
  - *Payment-Required* — reserves stock and triggers the normal Snippe USSD
    prompt on the customer's phone. It stays **pending** until Snippe verifies
    the payment (the admin creating it never marks it paid); tickets appear
    when the verified payment arrives.
- **Event Links & QR Codes** — booking-page link and QR for each event.
- **Staff Check-In** — opens `verify.html` (see section 5).
- **Settings** — confirmed business defaults, manual-payment announcement
  placeholder, and a read-only system panel: Snippe mode (sandbox/live), whether
  the server key and webhook secret are configured, webhook endpoint URL, hold
  duration, and delivery status (email/WhatsApp are not configured).

## 5. Staff ticket verification (`verify.html`)

Staff must be signed in to the admin. Enter the ticket code printed under the
QR, paste the full ticket link, or scan the QR with a phone camera (the built-in
camera scanner only appears where the browser supports it):

- **VALID TICKET** — not yet used; press **Check In Ticket** to admit the guest.
- **CHECKED IN — ADMIT GUEST** — this action succeeded.
- **ALREADY USED — DUPLICATE ENTRY REFUSED** — no second check-in is possible.
- **CANCELLED TICKET** — e.g. after a payment reversal; do not admit.
- **INVALID TICKET** — unknown or malformed code.

Complimentary tickets are labelled in the lookup result. The QR on a ticket
encodes an opaque random token (`verify.html?t=<token>`), never customer or
event data.

## 6. Public pages

- `event.html?id=<event-id>` loads the published event; drafts, unpublished and
  unknown IDs show a professional not-found page. The page includes the official
  logo, poster, title, description, date/time, venue, live ticket categories
  with TZS prices and remaining quantities, the booking form (quantity pickers,
  full name, WhatsApp/mobile number, e-mail, mobile-money network hint,
  itemised review + total, **Pay with Mobile Money**), WhatsApp enquiry,
  Instagram, phone, Google Maps directions and a copy-link button. If online
  payments are not configured on the server, the checkout is replaced by a
  clear notice and a WhatsApp enquiry button — no payment can be taken.
- `confirmation.html?ref=<ref>&t=<token>` is the customer's order page: waiting
  for payment (USSD steps, countdown, resend prompt), payment confirmed (each
  ticket card + QR, **DOWNLOAD MY TICKETS**), or failed / cancelled / expired /
  reversed (no tickets shown).
- `events.html` shows published upcoming events under **Upcoming Events** and past
  events under **Past Events** (date before today, or tick *"Archive as a Past Event"*
  in the event form). Drafts never appear. Each card has poster, title, date, short
  description and a **View Event** button to the booking page.
- `index.html` shows the first three published upcoming events in the homepage
  *Featured Events* section.
- `assets/js/content.js` remains the single source of confirmed business details for
  the static site. `assets/js/event-bridge.js` merges events from the server
  (`/api/events`) with the static `RIO_CONTENT.events` lists (empty by default).
- **Manual events (no dashboard needed):** events can also be pasted by hand into the
  `<template id="manual-events">` block in `events.html`. They appear in the same
  Upcoming/Featured listings with their own gold **GET TICKETS** button (exact URL
  pasted, never generated) and are merged chronologically with admin events. See
  **`MANUAL-EVENTS-GUIDE.md`** for the template, the ticket-link rules and the
  troubleshooting checklist.

## 7. Storage and honest limitations

- Events, poster images, ticket categories, orders, payments, tickets, webhook
  records, notification rows and settings are stored in the server's **SQLite**
  database (`server/data/rio.sqlite3` by default, WAL mode) through the single
  data-access layer `server/service.py`. The browser talks to it only through
  `assets/js/rio-store.js` (`window.RIO_STORE`).
- The database is **shared**: an event created in the admin is visible to every
  visitor on every device, inventory is live, and two customers cannot buy the
  same last ticket (stock is reserved atomically in a database transaction).
- **Secrets are only in server environment variables** (`ADMIN_EMAIL`,
  `ADMIN_PASSWORD`, `SNIPPE_API_KEY`, `SNIPPE_WEBHOOK_SECRET`, …). Nothing in
  `assets/` or any HTML file contains credentials.
- **Backups are your job:** back up `server/data/rio.sqlite3` (and keep it on
  persistent disk in production). Clearing browser data no longer removes
  events, but deleting the database file does. Settings has **Restore Confirmed
  Defaults**.
- Uploaded posters are resized in the browser (max 1200×1500, WebP/JPEG data
  URL) and stored in the database, so very large posters are compressed rather
  than kept at original quality.
- **Payments:** online mobile-money payments go through **Snippe** and are
  enabled only when the server has a Snippe key; tickets are issued only from a
  verified payment confirmation. **No real Snippe account has been connected or
  tested in this project yet** — all payment testing so far used the local mock
  in `server/mock_snippe.py`. See `TICKETING-SETUP.md`.
- **Ticket delivery:** email/WhatsApp delivery services are not configured; no
  invitation, receipt or ticket is e-mailed or messaged. Customers download their
  tickets from the confirmation page. The `notifications` rows shown in the
  admin order view are placeholders (`not_configured`).
- **Single admin account:** there are no per-staff roles; anyone with the admin
  login can manage events, orders and check-ins. Changing `ADMIN_PASSWORD`
  signs everyone out.
- Public pages other than `event.html` use `RIO_CONTENT` for contact details;
  official overrides saved in Settings only apply after ticking the confirmation
  box.
- Settings *listing name* is displayed but not stored as an override; the
  confirmed `RIO_CONTENT` values remain authoritative for the static pages.

## 8. Files added / changed

**Server (Python standard library only)**

- `server/app.py` — HTTP entry point: serves the static site, the public/admin
  JSON API, the Snippe webhook and `/healthz`.
- `server/service.py` — business logic: events, inventory, checkout,
  reservations, payment state machine, webhook verification, tickets, check-in,
  manual orders, admin sessions, settings.
- `server/db.py` — SQLite schema, connections, transactions, time helpers.
- `server/snippe.py` — Snippe API client (create payment, get payment, push)
  and webhook signature verification.
- `server/config.py` — environment-only configuration.
- `server/mock_snippe.py` — local Snippe-compatible fake used by tests/local dev.
- `server/dev_mock.py` — one-command local demo launcher (app + fake Snippe).
- `server/tests/test_ticketing.py` — 23 automated backend tests.

**Frontend**

- `admin-login.html`, `admin-dashboard.html`, `event.html`, `confirmation.html`,
  `verify.html`
- `assets/js/rio-store.js` — API-backed data layer (`window.RIO_STORE`).
- `assets/js/rio-auth.js` — server-session admin auth (`window.RIO_AUTH`).
- `assets/js/rio-qr.js` + `assets/vendor/qrcode-generator.js` (MIT, vendored locally)
- `assets/js/admin-login.js`, `assets/js/admin.js` — login page and dashboard.
- `assets/js/event-page.js` — public event page + booking widget.
- `assets/js/order-page.js` — confirmation, tickets, download, verify-QR drawing.
- `assets/js/verify.js` — staff verification and check-in.
- `assets/js/event-bridge.js` — merges server events with static/manual events.
- `assets/js/manual-events.js` — reads/validates manual event cards pasted in `events.html`
- `assets/css/admin.css` — dashboard + ticketing UI styles (imported by the
  public pages as well).
- `assets/images/logo.png`, `assets/images/favicon.png` (converted from the official logo)
- `MANUAL-EVENTS-GUIDE.md` — how to add events by copy/pasting HTML in `events.html`
- `TICKETING-SETUP.md` — architecture, running, Snippe setup, production checklist
- `.gitignore` — keeps runtime data/secrets (`server/data/`, `.env`) out of git

**Changed**

- `index.html`, `events.html` — load `rio-store.js` + `event-bridge.js`; removed
  duplicated Past Events markup from `events.html`
- `assets/js/layout.js` — subtle Admin link in the footer bottom
- `assets/js/main.js` — public render hooks (`window.RIO_PUBLIC`), View Event
  buttons, dynamic archive cards, uncropped dynamic posters
- `assets/css/pages.css` — footer Admin link and dynamic card styles
- `assets/js/content.js` — unchanged (official business info)

## 9. Vendor

`assets/vendor/qrcode-generator.js` is
[`qrcode-generator`](https://www.npmjs.com/package/qrcode-generator) v1.4.4 by
Kazuhiko Arase, MIT licence. QR generation runs entirely in the browser; no external
QR API or network request is used. Ticket QRs are drawn in the browser from the
opaque verification URL returned by the server; the downloaded ticket sheet
contains inline SVG QR codes and no scripts or external resources.
