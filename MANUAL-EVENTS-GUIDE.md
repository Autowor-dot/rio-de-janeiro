# Manual Events Guide — adding events by editing `events.html`

This guide explains how to add an event to the Rio de Janeiro website by copying
and pasting HTML. You do **not** need the admin dashboard, a login or any build
tool — only a text editor and the ability to upload the changed files to your
web host.

> Everything in this guide happens in **one file: `events.html`** (in the main
> website folder, next to `index.html`). Open it in any plain-text/code editor
> (VS Code, Notepad++, Sublime Text…). Do not edit it in Word.

---

## The short version

1. Upload your poster image to **`assets/images/`**.
2. Open **`events.html`** and find the comment that says
   **`MANUAL EVENTS · ADD YOUR OWN EVENTS HERE`** (inside the *Upcoming Events*
   section, about halfway down the file).
3. Copy the block that starts with `<!-- START MANUAL EVENT` and ends with
   `<!-- END MANUAL EVENT -->`.
4. Paste it **directly below that same block** (above the marker
   `▲▲▲ PASTE NEW EVENTS ABOVE THIS LINE ▲▲▲`).
5. In your **new copy**, replace the `PASTE …` placeholders with your own title,
   date, time, description, image path and ticket URL.
6. Save the file, upload it to your host, and reload the website.

That's it. The event appears automatically in **Upcoming Events** on
`events.html`, and the first three upcoming events also appear in **Featured
Events** on `index.html`.

---

## 1. Where to put an event photo

Put your poster or photograph inside the existing folder:

```
assets/images/
```

Then use a path **relative to the website folder** in the template, written
exactly like this (forward slashes, starting with `assets/images/`):

```html
<img src="assets/images/my-new-event.jpg" alt="Poster for New Year Celebration at Rio de Janeiro">
```

- **File name:** use lowercase letters, numbers and hyphens — e.g.
  `new-year-2026.jpg`. Avoid spaces and characters like `#`, `?`, `&`, `%`.
- **Do not** paste a path from your computer such as `C:\Users\...\poster.jpg`
  or a full website address. It must start with `assets/images/`.
- **Format:** `.jpg`, `.png` or `.webp` all work. Keep the file under about
  500 KB so the page loads quickly.
- **Shape:** posters of any shape are shown **whole — never stretched and never
  cropped** — inside a consistent 4:5 portrait card frame on a dark background.
  A portrait poster around **1080 × 1350 px (4:5)** fills the frame best.
  Landscape photos also work; they appear letterboxed inside the same frame.
- **Alt text:** in `alt="..."`, describe the poster in a few words (e.g.
  *"Poster for New Year Celebration at Rio de Janeiro"*). It is read by screen
  readers and helps search engines. If you leave the placeholder alt text, the
  event title is used instead.

---

## 2. Where to copy and paste the template

Open **`events.html`** and look for the *Upcoming Events* section. Under the
`<div id="upcoming-events-grid">` line you will see a large comment box that
looks like this:

```
<!-- ╔══════════════════════════════════════════════════════════════════════════════════╗
     ║   MANUAL EVENTS  ·  ADD YOUR OWN EVENTS HERE  (this editing block is hidden)        ║
     ╚══════════════════════════════════════════════════════════════════════════════════╝
     ...
-->

<template id="manual-events" class="manual-events-source">

  <!-- ▼▼▼▼▼▼▼▼▼▼▼▼▼▼▼▼▼▼▼▼▼  PASTE NEW EVENTS BELOW THIS LINE  ▼▼▼▼▼▼▼▼▼▼▼▼▼▼▼▼▼▼▼▼▼ -->

  <!-- START MANUAL EVENT · example template ... -->
  <article class="manual-event-card">
    ...
  </article>
  <!-- END MANUAL EVENT -->

  <!-- ▲▲▲▲▲▲▲▲▲▲▲▲▲▲▲▲▲▲▲▲▲  PASTE NEW EVENTS ABOVE THIS LINE  ▲▲▲▲▲▲▲▲▲▲▲▲▲▲▲▲▲▲▲▲▲ -->

</template>
```

- **Copy** everything from `<!-- START MANUAL EVENT` down to
  `<!-- END MANUAL EVENT -->` (inclusive).
- **Paste** it immediately **below** the existing block — that is, right above
  the line `<!-- ▲▲▲ PASTE NEW EVENTS ABOVE THIS LINE ▲▲▲ -->`.
- **Edit your new copy.** Leave the original example in place; it is only a
  template and is never displayed to visitors.

> **Important:** the `#manual-events` block is a `<template>` — an editing area
> that browsers never display and never load images from. The website's script
> (`assets/js/manual-events.js`) reads every
> `<article class="manual-event-card">` inside it and displays valid ones in
> the normal event grid above. Do not delete the `<template>` container, the
> marker comments or the class `manual-event-card`.

The template in `events.html` looks like this:

```html
<!-- START MANUAL EVENT -->
<article class="manual-event-card">
  <div class="event-poster">
    <img src="assets/images/PASTE-YOUR-POSTER-HERE.jpg" alt="Event poster for PASTE EVENT TITLE HERE" loading="lazy" decoding="async">
  </div>

  <div class="event-body manual-event-info">
    <div class="event-meta">
      <span class="event-tag">Event</span>
      <time datetime="YYYY-MM-DD">PASTE EVENT DATE HERE</time>
    </div>

    <h3>PASTE EVENT TITLE HERE</h3>

    <p class="event-time">PASTE EVENT TIME HERE</p>

    <p class="event-description">PASTE A SHORT EVENT DESCRIPTION HERE.</p>

    <a href="PASTE_TICKET_URL_HERE" class="btn btn-gold event-ticket-btn" target="_blank" rel="noopener noreferrer">GET TICKETS</a>
  </div>
</article>
<!-- END MANUAL EVENT -->
```

---

## 3. How to change the name, date, time and description

Replace each placeholder in **your pasted copy**. Keep the HTML tags exactly as
they are; only change the text between them.

| What | Where in your pasted copy | Example |
|---|---|---|
| **Poster image** | `src="assets/images/…"` | `src="assets/images/new-year-2026.jpg"` |
| **Image description (alt)** | `alt="…"` | `alt="Poster for the New Year Celebration at Rio de Janeiro"` |
| **Category label** (optional) | between `<span class="event-tag">` and `</span>` | `Event`, `Concert`, `Night`… (defaults to `Event`) |
| **Date shown on the card** | text between `<time …>` and `</time>` | `31 December 2026` |
| **Date used for ordering** | `datetime="YYYY-MM-DD"` | `datetime="2026-12-31"` |
| **Time** | between `<p class="event-time">` and `</p>` | `20:00 – 02:00` |
| **Event name / title** | between `<h3>` and `</h3>` | `New Year Celebration` |
| **Description** | between `<p class="event-description">` and `</p>` | `Celebrate the New Year with us at Rio de Janeiro.` |
| **Ticket button link** | `href="PASTE_TICKET_URL_HERE"` → your URL | see section 4 |

### Date fields — please update both

`<time datetime="2026-12-31">31 December 2026</time>` holds two things:

- **`31 December 2026`** (the visible text) is what visitors read on the card.
- **`datetime="2026-12-31"`** is the same date in `YYYY-MM-DD` form. It is
  invisible; the website uses it to sort *Upcoming Events* (earliest first) and
  to pick the three events featured on the homepage. If you leave it as
  `YYYY-MM-DD` (or forget it), the event still appears, but is placed **after**
  dated events in the order you pasted it.

### A complete filled-in example

```html
<!-- START MANUAL EVENT -->
<article class="manual-event-card">
  <div class="event-poster">
    <img src="assets/images/new-year-2026.jpg" alt="Poster for the New Year Celebration at Rio de Janeiro" loading="lazy" decoding="async">
  </div>

  <div class="event-body manual-event-info">
    <div class="event-meta">
      <span class="event-tag">Event</span>
      <time datetime="2026-12-31">31 December 2026</time>
    </div>

    <h3>New Year Celebration</h3>

    <p class="event-time">20:00 – 02:00</p>

    <p class="event-description">Celebrate the New Year with us at Rio de Janeiro.</p>

    <a href="https://tickets.example.com/new-year-2026" class="btn btn-gold event-ticket-btn" target="_blank" rel="noopener noreferrer">GET TICKETS</a>
  </div>
</article>
<!-- END MANUAL EVENT -->
```

> The event above is only an **example** — the image file and ticket address do
> not exist. Always replace them with your real poster and your real ticket link.

---

## 4. How to paste the ticket URL

Every manual event **must** have its own **GET TICKETS** button, and each
button must point to its own ticket URL.

Replace **`PASTE_TICKET_URL_HERE`** in `href="…"` of your pasted card with the
exact link you want visitors to reach, for example:

```html
<a href="https://tickets.example.com/new-year-2026" class="btn btn-gold event-ticket-btn" target="_blank" rel="noopener noreferrer">GET TICKETS</a>
```

Rules:

- **One URL per event.** Copy the correct link for *this* event; do not reuse
  another event's link unless both really go to the same page. The website
  never generates, guesses or shares ticket links.
- **External ticket pages** must start with `https://` (or `http://`), e.g.
  `https://webtickets.co.tz/…`, `https://wa.me/…`. The button opens the link in
  a new tab (`target="_blank"`); keep `target="_blank" rel="noopener noreferrer"`
  as written.
- **Internal pages on this website** also work, e.g.
  `event.html?id=your-event-id` (the public page of an admin-created event) —
  paste it exactly as written, without `https://…`.
- **Do not** leave `PASTE_TICKET_URL_HERE`, `#`, an empty `href=""`, a
  `javascript:` link or a bare `www.…` address (it must start with `https://`).
  Such cards are **not displayed** — a ticket button is compulsory.
- Keep the button text **`GET TICKETS`** as it is.

---

## 5. How to add another event (and how to remove one)

**To add another event — never delete existing events:**

1. Copy the whole `<!-- START MANUAL EVENT … <!-- END MANUAL EVENT -->` block
   again (either the original template or one of your finished events).
2. Paste it **below the last event card**, just above
   `<!-- ▲▲▲ PASTE NEW EVENTS ABOVE THIS LINE ▲▲▲ -->`.
3. Give the new copy its own title, date, time, description, poster and ticket
   URL. Make sure no `PASTE …` placeholder is left in it.

You can repeat this as many times as you like. Each event sits in its own
`START MANUAL EVENT … END MANUAL EVENT` block, so it is easy to find and edit
them later.

**To edit an event:** change the text in its block and save the file.

**To remove an event:** delete only that event's block — from its
`<!-- START MANUAL EVENT` line through its `<!-- END MANUAL EVENT -->` line.
Do not delete the marker comments or other events.

**To hide an event temporarily:** delete its `href` URL (or set it to
`PASTE_TICKET_URL_HERE`). Without a valid ticket URL the event is not shown,
and you can restore the link later.

After every change: save `events.html`, upload it to your host (together with
any new images) and refresh the page. If your host or browser caches files
aggressively, press **Ctrl + F5** (hard refresh) or open a private window.

---

## How manual events behave on the website

- **Events page (`events.html`):** all valid manual events appear in
  **Upcoming Events**, merged with admin-published upcoming events and sorted
  by date (earliest first). Manual events always carry a gold **GET TICKETS**
  button that opens the exact URL you entered in a new tab.
- **Homepage (`index.html`):** the first three upcoming events (manual and
  admin-published together, earliest first) appear under **Featured Events**.
  The **View All Events** button below that section opens `events.html`.
- **Design:** manual cards reuse the website's existing event-card design
  (obsidian, burgundy and gold palette, Syne/Manrope typography) and its
  responsive grid — 1 column on phones, 2 on tablets/small laptops, 3 on
  desktop. Posters keep a consistent 4:5 frame and are shown whole.
- **Admin dashboard:** manual events live only in `events.html`; they are not
  stored in the shared ticketing database and do not appear in the admin
  dashboard. Admin-created events, their `event.html` booking pages and their QR
  codes keep working as described in `EVENTS-ADMIN-GUIDE.md`. Deleting or
  unpublishing an admin event does not affect manual events.
- **Order when an admin event and a manual event share the same date:** the
  manual event is listed first, then the admin event.
- **Not included:** manual events do not get their own `event.html` page or QR
  code; the GET TICKETS button is their call-to-action. They always stay in
  *Upcoming Events* until you delete them (even after the date has passed), so
  remember to remove old ones yourself. They are not added to *Past Events*.

---

## If an event does not appear — quick checklist

1. **Did you paste it inside `#manual-events`, between the PASTE BELOW and
   PASTE ABOVE markers?** Cards pasted anywhere else in the file are ignored.
2. **Does the card still start with `<article class="manual-event-card">`?**
   The class name must be exact.
3. **Is every placeholder replaced?** Title, date, time, description, image
   path and `href` must all be real values. Cards containing `PASTE …` are
   skipped.
4. **Is the ticket link valid?** It must not be `#`, empty, `PASTE_TICKET_URL_HERE`
   or `javascript:`; external links need `https://`.
5. **Does the image open on its own?** Visit
   `https://your-site/assets/images/your-file.jpg` in a browser. If it does
   not load, the path or file name is wrong. Check lower/upper case and
   extension (`.jpg` vs `.jpeg` vs `.webp`).
6. **No apostrophes problem:** plain text inside `<h3>`/`<p>` is fine. If you
   paste an apostrophe and the page breaks, make sure you have not pasted
   "smart quotes" into an HTML attribute (`src="…"`, `href="…"`).
7. **Still stuck?** Open the browser's developer console (F12) on the Events
   page. Any skipped card is explained there as
   `[Rio manual events] manual event card #… was not shown — fix: …`.
8. **Homepage shows no manual event:** the homepage reads `events.html`, so
   the Events page must be uploaded/working first; otherwise the homepage shows
   only admin-published events (or its normal empty state). Hard-refresh the
   homepage after changing `events.html`.

---

## Technical notes (for whoever maintains the site)

- `events.html` — inert `<template id="manual-events">` editing block with the template.
- `assets/js/manual-events.js` — reads and validates the pasted cards; exposes
  `window.RIO_MANUAL_EVENTS` (`items`, `skipped`, `ready`). On `index.html` it
  fetches `events.html` and parses the same block. No link is ever generated.
- `assets/js/main.js` — renders the cards (escaped) with the GET TICKETS
  button; `assets/js/event-bridge.js` merges manual + admin + static events
  chronologically for both pages.
- `assets/css/pages.css` — manual-card poster and button rules.
- Manual events are part of the static HTML, so visitors on **any** device see
  them as soon as you upload the edited `events.html` — unlike admin-created
  events, which are stored only in the admin's browser (see
  `EVENTS-ADMIN-GUIDE.md`).
