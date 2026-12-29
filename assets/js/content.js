/**
 * Rio de Janeiro — official site content & configuration.
 *
 * Confirmed business details are set below. Add real events and extra
 * photographs here as they become available; nothing is invented.
 */
window.RIO_CONTENT = {
  brand: {
    name: "Rio de Janeiro",
    listingName: "Rio De Jenairo Hotel, Bar", // Google business listing — identification only
    tagline: "Where the night belongs to Rio",
    locationShort: "Hamugembe · Bukoba · Tanzania",
  },

  contact: {
    phoneDisplay: "+255 714 948 693",
    phoneHref: "tel:+255714948693",
    whatsappNumber: "255714948693",
    whatsappBase: "https://wa.me/255714948693",
    instagramUrl: "https://www.instagram.com/riodejaneirobukoba/",
    mapsUrl: "https://www.google.com/maps?q=-1.3286875,31.8073125",
    mapsEmbedUrl: "https://maps.google.com/maps?q=-1.3286875,31.8073125&z=17&output=embed",
    plusCode: "MRC4+GWP, Bukoba",
    latitude: -1.3286875,
    longitude: 31.8073125,
    addressLines: ["Hamugembe", "Bukoba, Kagera", "Tanzania"],
  },

  whatsappMessages: {
    general: "Hello Rio de Janeiro, I have a general enquiry.",
    reservations: "Hello Rio de Janeiro, I would like to enquire about a reservation.",
    events: "Hello Rio de Janeiro, I would like to enquire about upcoming events.",
  },

  /**
   * Data-driven event archive.
   * Leave both arrays empty until events are officially confirmed.
   *
   * Upcoming event object:
   * {
   *   id: "event-01",
   *   title: "Event Title",
   *   date: "2026-12-31",          // ISO date for sorting / <time datetime>
   *   dateLabel: "31 Dec 2026",    // Display date
   *   time: "20:00",               // Do not invent times
   *   category: "NIGHT",
   *   poster: "assets/images/hero.webp",
   *   posterAlt: "Descriptive alt text",
   *   description: "Short description.",
   *   performers: "DJ / Artist name",
   *   reservationInfo: "Reservation details.",
   *   details: "Additional information for the details dialog."
   * }
   *
   * Past event object:
   * {
   *   id: "past-01",
   *   title: "Event Name",
   *   date: "2026-01-01",
   *   dateLabel: "01 Jan 2026",
   *   poster: "assets/images/hero.webp",
   *   posterAlt: "Descriptive alt text",
   *   description: "Short description.",
   *   gallery: [
   *     { src: "assets/images/gallery-5.webp", alt: "Photo description", caption: "The room" }
   *   ]
   * }
   */
  events: {
    upcoming: [],
    past: [],
  },

  /** Photography catalog — categories drive the filters on gallery.html. */
  gallery: [
    {
      src: "assets/images/hero.webp",
      alt: "Crowd illuminated by warm stage lights at a nightlife event",
      caption: "The Night in Motion",
      width: 2000,
      height: 1200,
      category: ["Events", "Entertainment"],
      shape: "landscape",
    },
    {
      src: "assets/images/gallery-1.webp",
      alt: "Dimly lit club interior glowing with warm tungsten light",
      caption: "After Midnight",
      width: 900,
      height: 1200,
      category: ["Venue"],
      shape: "portrait",
    },
    {
      src: "assets/images/gallery-2.webp",
      alt: "Signature cocktail in crystal glassware on a dark bar",
      caption: "The Bar",
      width: 900,
      height: 1200,
      category: ["Hospitality"],
      shape: "portrait",
    },
    {
      src: "assets/images/gallery-7.webp",
      alt: "Warm amber lighting across an atmospheric evening interior",
      caption: "Golden Hour, After Dark",
      width: 1200,
      height: 900,
      category: ["Venue"],
      shape: "landscape",
    },
    {
      src: "assets/images/gallery-3.webp",
      alt: "DJ equipment in a dark booth under warm stage lighting",
      caption: "Behind the Decks",
      width: 900,
      height: 1200,
      category: ["Entertainment"],
      shape: "portrait",
    },
    {
      src: "assets/images/gallery-4.webp",
      alt: "Warm golden light cutting through a dark entertainment space",
      caption: "Light & Sound",
      width: 900,
      height: 1200,
      category: ["Venue", "Entertainment"],
      shape: "portrait",
    },
    {
      src: "assets/images/gallery-8.webp",
      alt: "Low-lit lounge ambience with rich shadows and warm highlights",
      caption: "Atmosphere",
      width: 1200,
      height: 900,
      category: ["Venue"],
      shape: "landscape",
    },
    {
      src: "assets/images/experience-main.webp",
      alt: "Warm low-lit lounge interior with deep amber tones",
      caption: "The Room",
      width: 1000,
      height: 1250,
      category: ["Venue", "Hospitality"],
      shape: "portrait",
    },
    {
      src: "assets/images/experience-detail.webp",
      alt: "Close-up of a cocktail being prepared at the bar",
      caption: "The Ritual",
      width: 1000,
      height: 1250,
      category: ["Hospitality"],
      shape: "portrait",
    },
    {
      src: "assets/images/dj-band.webp",
      alt: "DJ performing under dramatic warm golden lighting",
      caption: "Sound of the Night",
      width: 2000,
      height: 1000,
      category: ["Events", "Entertainment"],
      shape: "landscape",
    },
    {
      src: "assets/images/vip.webp",
      alt: "Intimate lounge with deep burgundy velvet and warm gold accents",
      caption: "Hospitality",
      width: 1000,
      height: 1300,
      category: ["Hospitality", "Venue"],
      shape: "portrait",
    },
    {
      src: "assets/images/gallery-5.webp",
      alt: "Guests gathered under warm golden light inside a nightlife venue",
      caption: "The Room in Motion",
      width: 1200,
      height: 900,
      category: ["Events", "Venue"],
      shape: "landscape",
    },
    {
      src: "assets/images/about.webp",
      alt: "Refined dark interior with warm gold lighting and velvet seating",
      caption: "Rio de Janeiro · Bukoba",
      width: 1200,
      height: 900,
      category: ["Hospitality", "Venue"],
      shape: "landscape",
    },
  ],
};
