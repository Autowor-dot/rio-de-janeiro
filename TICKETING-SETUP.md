# Rio de Janeiro — Ticketing, Payments & Setup Guide

This document explains how the ticketing system works, how to run it, how to
connect **Snippe** mobile-money payments, and what still has to be configured
before real customers can buy tickets. Read the *Current status* section first:
the system is complete and tested, but it has **not** been connected to a real
Snippe account yet.

---

## 1. Current status (read this first)

**Working and tested**

- Shared backend (`server/`), SQLite database, live inventory, stock holds,
  order lifecycle, tickets + QR codes, staff check-in, admin **Orders** and
  **Manual Order** sections, server-side admin login.
- Customer booking on `event.html`, the confirmation/tickets page
  `confirmation.html`, downloadable ticket sheet, and the staff page
  `verify.html`.
- The complete payment lifecycle against a **local Snippe-compatible mock**
  (`server/mock_snippe.py`): pending → completed / failed / cancelled /
  expired / reversed, signed webhooks, replay/duplicate delivery, late
  completion after expiry, push resend, inventory release, and ticket
  cancellation on reversal.
- 23 automated backend tests (`server/tests/test_ticketing.py`).

**NOT done yet — required before going live**

- **No real Snippe API key or webhook signing secret exists in this project.**
  No call has been made to `https://api.snippe.sh`, sandbox or live. All
  payment testing used the local mock. Run the real Snippe **sandbox** first.
- **No public HTTPS URL / hosting** is configured. Webhooks cannot reach
  `127.0.0.1`.
- **Email and WhatsApp delivery are not configured.** No ticket email or
  WhatsApp message is sent. The confirmation page and the downloadable ticket
  sheet are the only delivery today (see section 9).
- Admin credentials must be set on the server; there is no default password.

---

## 2. Architecture

One Python process serves everything:

```
browser ──► server/app.py ──► static site (HTML/CSS/JS) + JSON API
                  │
                  ├──► SQLite  server/data/rio.sqlite3  (shared by all devices)
                  │
                  └──► Snippe API (https://api.snippe.sh)  create payment / check status / push
                           │
                           └──► POST /webhooks/snippe  (signed webhook → server verifies → tickets)
```

- **No build step, no third-party Python packages.** Standard library only
  (`http.server`, `sqlite3`, `hmac`, `hashlib`, `urllib`). Python 3.10+.
- The frontend is still the original static site (same design, pages, manual
  events). `window.RIO_STORE` (`assets/js/rio-store.js`) now talks to the
  server API instead of IndexedDB, so events, stock, orders and tickets are
  shared between browsers and devices.
- **Secrets only live in server environment variables.** Nothing secret is in
  any HTML, JS, CSS or committed file. `/server/*`, dotfiles, `*.py`, `*.md`,
  `*.sqlite3`, `*.db` are refused by the static file handler.

### Pages

| Page | Purpose |
|---|---|
| `event.html?id=<event-id>` | Public event page: poster, details, live ticket categories, quantity pickers, customer form, mobile-money network choice, review + total, **Pay** button. |
| `confirmation.html?ref=<ref>&t=<token>` | Customer order page. Pending: USSD instructions, countdown, resend prompt. Completed: **DOWNLOAD MY TICKETS**, one card + QR per ticket. Failed / cancelled / expired / reversed: honest message, no tickets. |
| `verify.html` | Staff ticket verification + check-in (admin login required). Accepts a raw ticket code, a `verify.html?t=…` URL or the `?t=` deep link. Camera scanning is optional (only where the browser supports `BarcodeDetector`). |
| `admin-login.html` / `admin-dashboard.html` | Server-authenticated admin: Overview, Events, Create/Edit Event, Ticket Inventory, Orders, Manual Order, Links & QR, Settings. |
| `events.html`, `index.html`, `event.html` | Public listings still merge **manual events** from the `<template id="manual-events">` block with published database events. Manual events keep their exact pasted GET TICKETS URL and are never turned into booking pages. |

### Order / payment states

`pending` → `processing` (USSD prompt re-sent) → `completed`, or → `failed`,
`cancelled`, `expired` (unpaid hold ran out). A completed payment can later
become `reversed`.

- **Tickets are issued only when the server has verified a completed payment**
  — from a valid signed Snippe webhook or an authenticated status check with
  Snippe. A browser redirect, screenshot, customer message or frontend state
  never issues tickets.
- Stock is **reserved** atomically when checkout starts, converted to **sold**
  only on verified completion, and released on failed / cancelled / expired.
  A reversal returns sold stock and cancels unused tickets (tickets already
  admitted stay recorded as used).
- A late `payment.completed` webhook after `failed` / `cancelled` / local expiry
  is honoured (Snippe documents that a payment can still complete late). The
  confirmation page keeps checking quietly for a while so it flips to the
  tickets when that happens.
- Duplicate webhooks are ignored by event id and by payment reference; tickets
  are issued at most once per order.
- Checkout is idempotent: retrying with the same checkout key returns the same
  order instead of creating a second one. Each Snippe payment uses the
  idempotency key `rio-<order-ref>`.

---

## 3. Quick start — try it locally with the fake Snippe (no account needed)

From the project folder:

```powershell
python server/dev_mock.py
```

This starts the real server on `http://127.0.0.1:8080` and a **local fake
Snippe** on `127.0.0.1:8099`, and prints an admin login (or uses
`ADMIN_EMAIL` / `ADMIN_PASSWORD` if you set them). Open
`http://127.0.0.1:8080/`, sign in at the footer **Admin** link, create and
publish an event, then buy a ticket.

In this local mode the fake gateway decides the result from the **last digit of
the Tanzanian phone number** you type (same convention as Snippe's sandbox):

| Phone ends with | Result |
|---|---|
| `0` | Failed — insufficient balance |
| `1` | No answer → payment expires after ~10 minutes → cancelled |
| `2` | Customer cancels → failed |
| `3` | Completed after ~30 s |
| `4`–`9` | Completed after ~5 s |

(Amounts over TZS 5,000,000 always fail; the minimum online payment is
TZS 500.) In the local mock the wait times are shorter. **This mode never
contacts Snippe and never takes real money.** Do not use `dev_mock.py` to
serve customers.

Useful `dev_mock.py` settings (environment variables): `RIO_PORT` (default
8080), `DEV_MOCK_PORT` (default 8099), `RIO_DB_PATH` (default
`server/data/rio-dev.sqlite3`), `ADMIN_EMAIL`, `ADMIN_PASSWORD`.

---

## 4. Running the real server

```powershell
# from the project folder, with environment variables set (see below)
python server/app.py
```

There is no `.env` loader: set real environment variables in the shell, a
service manager, or your host's dashboard. The server never invents
credentials; if `ADMIN_EMAIL` / `ADMIN_PASSWORD` are missing and no admin
exists yet, admin login is disabled and a warning is printed.

### Environment variables

| Variable | Default | Meaning |
|---|---|---|
| `RIO_HOST` | `127.0.0.1` | Bind address. Use `0.0.0.0` only behind a reverse proxy/firewall. |
| `RIO_PORT` | `8080` | Listen port. |
| `RIO_DB_PATH` | `server/data/rio.sqlite3` | SQLite database file. Put it on persistent disk and back it up. |
| `ADMIN_EMAIL` | *(none)* | Admin login e-mail. Required to create the admin. |
| `ADMIN_PASSWORD` | *(none)* | Admin password, at least 5 characters (use a long unique one). On each start the stored admin is synced from these two values; changing the password signs out existing sessions. |
| `SNIPPE_API_KEY` | *(none)* | Snippe secret key: `snp_test_…` for sandbox, `snp_…` for live. Needs `collection:create` and `collection:read`. |
| `SNIPPE_WEBHOOK_SECRET` | *(none)* | Webhook signing secret from the Snippe dashboard. Without it every webhook is rejected. |
| `SNIPPE_MODE` | derived | `sandbox` or `live`. A key starting with `snp_test_` is **always** treated as sandbox, even if `SNIPPE_MODE=live`. |
| `SNIPPE_BASE_URL` | `https://api.snippe.sh` | Override only for a local mock/test server. |
| `PUBLIC_BASE_URL` | *(from request Host)* | Public origin of the site, e.g. `https://tickets.yourdomain.com`. Used for the Snippe `webhook_url`, QR verify URLs, confirmation links and generated ticket files. **Set it in production.** |
| `RIO_TRUST_PROXY` | `0` | Set to `1` behind an HTTPS reverse proxy so `X-Forwarded-Proto` / `X-Forwarded-For` are honoured (HTTPS detection, `Secure` cookie, login-throttle IP). Do not enable if clients connect directly. |
| `RIO_ACCESS_LOG` | `0` | `1` prints one access-log line per request. |
| `PAYMENT_TTL_SECONDS` | `600` | Payment window (Snippe's own `expires_at` is used when returned; this is the fallback). |
| `RESERVATION_GRACE_SECONDS` | `120` | Extra time stock is held after the payment window before the order is expired locally. Total hold = `PAYMENT_TTL_SECONDS + RESERVATION_GRACE_SECONDS` (12 minutes by default; the admin Settings panel shows it). |
| `CLEANUP_INTERVAL_SECONDS` | `5` | How often the background worker reconciles pending orders with Snippe and expires lapsed holds. |
| `SNIPPE_TIMEOUT_SECONDS` | `20` | Timeout for calls to Snippe. |
| `EXPIRY_GRACE_SECONDS` | `60` | Accepted for compatibility; currently unused. |

If Snippe cannot be reached while an order is being expired, the hold is kept
up to 15 extra minutes before release so a late verified payment cannot
oversell stock.

---

## 5. Connecting Snippe

Snippe's official API version referenced by this implementation is
`2026-01-25`. Only documented request fields are sent:

```
POST https://api.snippe.sh/v1/payments
Authorization: Bearer <SNIPPE_API_KEY>
Content-Type: application/json
Idempotency-Key: rio-<order-ref>          (≤ 30 chars)

{"payment_type":"mobile",
 "details":{"amount":<integer TZS>,"currency":"TZS"},
 "phone_number":"2557XXXXXXXX",
 "customer":{"firstname":"…","lastname":"…","email":"…"},
 "webhook_url":"https://<public-host>/webhooks/snippe",
 "metadata":{"order_id":"RJ-XXXXXXXX"}}
```

The customer picks a network in the booking form (M-Pesa, Mixx by Yas, Airtel
Money, HaloPesa). **Snippe routes mobile money by the phone number and has no
provider/network request field**, so the choice is only a UI hint — it is never
sent to Snippe. The server normalises Tanzanian numbers (`07…`, `+2557…`,
`2557…`) to `2557XXXXXXXX` for the `255[67]` mobile range.

### Step by step: sandbox first

1. In the Snippe dashboard create/obtain a **sandbox** secret key (`snp_test_…`)
   with the `collection:create` and `collection:read` scopes.
2. Make the site reachable over **HTTPS** at a public URL (for example a
   tunnel during testing or a staging deployment). Set `PUBLIC_BASE_URL` to it.
3. Set on the server:
   `SNIPPE_API_KEY=snp_test_…`, `SNIPPE_WEBHOOK_SECRET=<sandbox signing secret>`,
   `SNIPPE_MODE=sandbox`, `PUBLIC_BASE_URL=https://<public-host>`,
   `ADMIN_EMAIL`, `ADMIN_PASSWORD`.
4. Register the webhook endpoint in the Snippe dashboard:
   `https://<public-host>/webhooks/snippe` — events `payment.completed`,
   `payment.failed`, `payment.cancelled`, `payment.reversed` — and copy its
   signing secret into `SNIPPE_WEBHOOK_SECRET`.
5. Check `GET /api/config` (`paymentsEnabled: true`, `snippeMode: "sandbox"`)
   and the admin **Settings** panel (it shows the Snippe mode, whether the
   server key and webhook secret are configured, and the exact webhook URL).
6. Create a test event and buy tickets with the sandbox phone endings from the
   table in section 3. Confirm in the admin **Orders** section that the order
   reaches `completed`, tickets appear, stock moves reserved → sold, and the
   order's notification rows are shown (`not_configured` until a delivery
   service is added). Verified webhook deliveries are stored in the
   `webhook_events` table (visible with any SQLite viewer).
7. Test a failed number (`…0`), a cancelled/expired number (`…1`), a paid
   number (`…3`/`…4`–`9`), then staff check-in on `verify.html` (valid →
   checked in → duplicate refused). If you can trigger a reversal from the
   Snippe dashboard, confirm the order becomes `reversed`, tickets are
   cancelled and the reserved/sold stock is returned.

### Switching to live

Only after the sandbox run is fully satisfactory:

1. Set `SNIPPE_API_KEY=snp_…`, `SNIPPE_WEBHOOK_SECRET=<live signing secret>`,
   `SNIPPE_MODE=live`, and keep `PUBLIC_BASE_URL=https://<your real domain>`.
2. Register the same webhook URL in live mode.
3. Restart the server, verify in **Settings** that the mode reads `live`, and
   make one small real purchase yourself to confirm the full flow.

How webhooks are checked: `X-Webhook-Signature` must equal
hex HMAC-SHA256 of `"{X-Webhook-Timestamp}.{raw body}"` with the signing
secret (constant-time compare, timestamp older/newer than 300 s rejected).
The envelope's `livemode` must match the server's mode, so sandbox events can
never mark a live order paid. Amount, currency, payment reference and order
metadata must match the stored order. Retries / duplicate deliveries are
acknowledged without side effects.

### What the server sends back to customers

- `POST /api/orders/<ref>/push` → Snippe `POST /v1/payments/{reference}/push`
  ("Resend USSD Prompt"). Some live networks refuse a second push
  (`PAY_001`); the page then tells the customer to use their mobile-money menu
  or wait for the original prompt. `VAL_002` (not pending any more) triggers a
  status refresh.
- Status checks use `GET /v1/payments/{reference}` so a missed webhook cannot
  leave a paid order without tickets or stock held forever.

---

## 6. Admin dashboard

- **Login** — `admin-login.html`. Credentials are checked on the server;
  session is an HttpOnly cookie (8 hours). Repeated failures are rate-limited
  (8 per 10 minutes per IP). Admin changes require the
  `X-Requested-With: rio-admin` header and a same-origin `Origin`.
- **Overview** — verified revenue (completed payments only; complimentary
  tickets are never counted as revenue), paid/complimentary orders, pending
  payments, tickets sold/reserved/remaining, checked in.
- **Manage Events** — create, edit, publish/unpublish, delete. An event with
  orders or tickets cannot be deleted.
- **Ticket Categories & Inventory** (sidebar *Ticket Categories*) — per category:
  price, total available, sold / reserved / remaining, revenue. You can add
  categories, edit price/total, hide/show a category, and remove it only when
  it has never been used. Total available cannot be set below sold + reserved.
- **Orders** — every order with reference, event, customer, phone, e-mail,
  categories + quantities, total, payment provider (Snippe), payment
  reference, payment status and date. Search, filter by status/kind, open an
  order to see its tickets and QR codes, resend a USSD prompt for a pending
  payment, copy the customer's confirmation link. Pending/processing orders
  refresh automatically while the modal is open.
- **Manual Order** — create an order for a customer on their behalf:
  - *Complimentary* — free tickets for guests/staff; recorded separately from
    paid orders, price TZS 0, no payment record, contributes no revenue; stock
    is still deducted and each ticket is clearly marked **COMPLIMENTARY** and
    has its own QR.
  - *Payment-required* — reserves stock and sends the customer the normal
    Snippe USSD prompt to their phone. It stays `pending` until Snippe verifies
    the payment; creating it never marks it paid.
- **Event Links & QR Codes** — booking page link + QR for each event.
- **Settings** — business defaults and a read-only system panel showing Snippe
  mode, whether the server key/webhook secret are configured, the webhook URL,
  the hold duration and delivery status.

### Staff verification (`verify.html`)

Staff must be signed in to the admin. The page reports **VALID TICKET**,
**ALREADY USED — DUPLICATE ENTRY REFUSED**, **CANCELLED TICKET** or **INVALID
TICKET**, and check-in is an explicit button (atomic on the server: two
simultaneous scans admit the guest once). Complimentary tickets are badged in
the lookup result. The QR on every ticket encodes an opaque random token URL
(`https://<host>/verify.html?t=<token>`), never order or event data.

---

## 7. Customer flow summary

1. `event.html?id=…` shows live remaining quantities. Choose quantities per
   category (sold-out categories cannot be selected), enter full name, WhatsApp
   number and e-mail, choose network, review the itemised total, press **Pay**.
2. Confirmation page shows the USSD steps and countdown, polls the server,
   and offers **Resend USSD Prompt** / **Refresh Status** / WhatsApp support.
3. Only when the server verifies payment does the page switch to **Payment
   confirmed**, showing the exact warning:

   > IMPORTANT: Download and save your tickets before leaving this page. Keep
   > your QR codes safe and present them at the event entrance.

   followed by one card per ticket (ticket ID, event, category, customer name,
   event date, verification status, QR) and a prominent **DOWNLOAD MY TICKETS**
   button. The downloaded file is a self-contained HTML ticket sheet with
   inline QR codes and a manual-entry ticket code under each QR.
4. Customers can also copy their private order link to reopen the page later.

Rules enforced by the server: max **20 tickets per order**, online totals must
be at least **TZS 500**, max quantity per category is the remaining stock,
prices always come from the database (never from the browser), and paying for
a hidden/unpublished category is refused.

---

## 8. Data & API overview

SQLite tables (created automatically on first start): `admins`,
`admin_sessions`, `events`, `ticket_categories`, `orders`, `order_items`,
`payments`, `tickets`, `webhook_events`, `notifications`, `settings`.

**Public API**

| Method + path | Purpose |
|---|---|
| `GET /api/config` | Public config: payments enabled, Snippe mode, networks, min amount, max tickets, hold seconds. No secrets. |
| `GET /api/events`, `GET /api/events/<id>` | Published events with live inventory. |
| `POST /api/checkout` | Create order + reserve stock + start Snippe payment. Header `X-Idempotency-Key` (or body `checkoutKey`). Returns `201`, or `200` with `replayed: true` for the same key. |
| `GET /api/orders/<ref>?t=<token>` | Customer order (reconciles with Snippe when pending). |
| `POST /api/orders/<ref>/push` | Resend USSD prompt (`{"t": "<token>"}`). |
| `POST /webhooks/snippe` | Snippe signed webhook. |

**Admin API** (session cookie required; mutations also need
`X-Requested-With: rio-admin` and same-origin `Origin`):
`POST /api/admin/login`, `POST /api/admin/logout`, `GET /api/admin/me`;
`GET /api/admin/overview`; `GET|POST /api/admin/events`,
`PUT|DELETE /api/admin/events/<id>`, `POST /api/admin/events/<id>/status`;
`GET|POST /api/admin/categories`, `PUT|DELETE /api/admin/categories/<id>`;
`GET /api/admin/orders`, `POST /api/admin/orders/manual`,
`GET /api/admin/orders/<ref>`, `POST /api/admin/orders/<ref>/push`;
`GET /api/admin/settings`, `PUT /api/admin/settings`,
`POST /api/admin/settings/reset`;
`GET /api/admin/tickets/lookup?token=…`, `POST /api/admin/tickets/check-in`.

`/healthz` returns `{"ok": true, ...}` for uptime checks.

---

## 9. Ticket delivery (email / WhatsApp) — not configured

There is **no email or WhatsApp sending service in this project**. When an
order completes, the server records what would be sent in the `notifications`
table (`email` and `whatsapp` rows with status `not_configured`); the admin
order view shows these rows, and the confirmation page tells the customer to
download their tickets. Nothing is claimed to have been sent.

To add delivery later: add a server-side integration (e.g. an e-mail provider
and/or the WhatsApp Business API) that reads the `notifications` rows or is
called when an order becomes `completed`, sends the customer's confirmation
link / ticket sheet, and updates the row status. The customer's confirmation
link (`confirmation.html?ref=…&t=…`, also visible in the admin order modal) is
the natural thing to send — it contains the QR tickets and the download button.

---

## 10. Production checklist

- [ ] Host `server/app.py` under a process manager (systemd, NSSM, Windows
      Service, Docker, or your platform's runner) with the environment variables
      from section 4. Example systemd unit is not included; any runner that
      sets env vars and restarts on failure works.
- [ ] Put an HTTPS reverse proxy (Caddy, nginx, etc.) in front, forward to
      `127.0.0.1:8080`, and set `RIO_TRUST_PROXY=1`. Do **not** expose the
      Python server directly to the internet without TLS.
- [ ] Set `PUBLIC_BASE_URL=https://<your-domain>` **before** registering the
      Snippe webhook; webhook URLs, QR verification URLs and ticket links are
      built from it.
- [ ] Put `server/data/rio.sqlite3` on persistent disk and back it up (copy
      the file, or use SQLite's online backup while the server runs). Run a
      single server process against it.
- [ ] Set strong `ADMIN_PASSWORD`; only share the admin login with staff.
      Consider a separate staff account later — the current system has a
      single admin account. Changing `ADMIN_PASSWORD` invalidates sessions.
- [ ] Run the real **Snippe sandbox** end-to-end (section 5) before switching
      to live keys.
- [ ] After go-live, make one small real purchase yourself and verify the
      order shows `completed` with a Snippe payment reference, tickets appear,
      and the webhook log has `payment.completed` with `livemode: true`.
- [ ] Add e-mail / WhatsApp delivery if customers should receive tickets
      without saving the page (section 9).
- [ ] Keep `server/mock_snippe.py`, `server/dev_mock.py` and `server/tests/`
      out of production use; the static handler never serves `/server/*`
      anyway.

---

## 11. Tests

Backend (starts its own in-process Snippe mock, no network, temp database):

```powershell
python -m py_compile server/app.py server/service.py server/db.py server/snippe.py server/config.py server/mock_snippe.py
python server/tests/test_ticketing.py
```

Expected: `Ran 23 tests … OK`. The suite covers configuration and key-mode
safety, admin auth and CSRF, event/category validation, checkout validation,
atomic stock reservation and the last-ticket race, idempotent checkout,
Snippe request shape (no provider field), the full state machine, webhook
signature/timestamp/livemode/amount checks and dedupe, late completion after
failure/expiry, reversals, push handling, manual complimentary and
payment-required orders, inventory conflicts, ticket uniqueness and check-in
(including concurrent duplicate check-in), and static file protection.

Browser end-to-end checks were run separately with headless Chrome against
the real server + local mock: booking flows, pending/completed/failed/
cancelled/expired/reversed pages, QR decoding, ticket download, staff
verification, admin overview/orders/inventory/manual orders, responsive
layouts (320–1440 px), and existing public/manual-event pages. Those browser
QA scripts are development tools and are not part of the shipped site.

---

## 12. Troubleshooting

| Symptom | Likely cause / fix |
|---|---|
| Event page shows "Online Checkout Not Active Yet" | `SNIPPE_API_KEY` missing or mode unconfigured. Set the key and mode, restart. |
| Admin login says "Incorrect email or password" / login disabled | `ADMIN_EMAIL` / `ADMIN_PASSWORD` not set (or wrong). Set them and restart the server; the first start creates the admin. |
| Order sits at `pending`, admin shows no webhook, tickets never appear | `SNIPPE_WEBHOOK_SECRET` missing/wrong, webhook URL not registered in Snippe, or the site is not reachable at `PUBLIC_BASE_URL`. Check server log and admin Settings panel; the background worker also polls Snippe status every few seconds, so a reachable provider still completes orders. |
| Webhook responses are `401 Invalid webhook signature` | Signing secret does not match the Snippe dashboard, or a proxy is rewriting the raw body. |
| Checkout returns `503 payments_unavailable` | Payments not enabled on the server (see first row). |
| "Resend USSD Prompt" fails with "network did not accept…" | Snippe returned `PAY_001`; common on live networks. Customer should use their mobile-money menu or wait for the original prompt. |
| "This payment is no longer pending" | The payment was completed/failed/cancelled in the meantime; the page refreshes automatically. |
| Confirmation page says "Order unavailable" | The order link is incomplete or the `t` token is wrong. Use the full link from checkout / admin order modal. |
| Static files work but API/JS behaves oddly behind a proxy | Set `PUBLIC_BASE_URL` and `RIO_TRUST_PROXY=1`; make sure the proxy forwards `/api/*` and `/webhooks/snippe` unchanged. |
