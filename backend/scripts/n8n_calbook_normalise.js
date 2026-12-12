// Cal.com booking -> Twenty sync: stage 1 — normalise bookings.
//
// Input : the raw Cal.com /v2/bookings payload (one item per booking).
// Output: one item per booking, carrying only what Twenty needs.
//
// Notes
// -----
// * The booking uid is the idempotency key. Twenty has no natural unique
//   constraint we can rely on across event + task, so the uid is stored in
//   the calendar event's iCalUid and used for the "already synced?" check
//   in the later stage.
// * We never trust Cal.com's title/description for anything factual about
//   the product; only meeting logistics come from Cal.com.
// * Attendee email is the join key back to a Twenty person.

const raw = $input.all();
const out = [];

for (const item of raw) {
  const payload = item.json || {};

  // Cal.com wraps the list in { status, data: [...], pagination }.
  const bookings = Array.isArray(payload.data)
    ? payload.data
    : Array.isArray(payload.bookings)
      ? payload.bookings
      : [];

  for (const booking of bookings) {
    const uid = String(booking.uid || booking.id || '').trim();
    if (!uid) continue;

    // Only accepted bookings become CRM events. Pending requests would
    // create a calendar event for a meeting that may never happen.
    const status = String(booking.status || '').toLowerCase();
    if (status && status !== 'accepted') continue;

    const attendees = Array.isArray(booking.attendees) ? booking.attendees : [];
    const attendee = attendees.find((a) => a && a.email) || {};
    const email = String(attendee.email || '').trim().toLowerCase();
    if (!email || !email.includes('@')) continue;

    const name = String(attendee.name || '').trim();
    const [firstName, ...restLast] = name.split(/\s+/);
    const lastName = restLast.join(' ');

    const start = booking.start || null;
    const end = booking.end || null;
    if (!start || !end) continue;

    const title = String(booking.title || 'Somwyn intro call').trim();

    // Cal.com returns the meeting location as a URL for video meetings and
    // as plain text for physical ones.
    const location = String(booking.location || '').trim();

    out.push({
      json: {
        calUid: uid,
        calTitle: title,
        calDescription: String(booking.description || '').trim(),
        attendeeEmail: email,
        attendeeName: name,
        firstName: firstName || '',
        lastName: lastName || '',
        startsAt: start,
        endsAt: end,
        location,
        eventTypeId: booking.eventTypeId || null,
        createdAt: booking.createdAt || null,
        bookingUrl: booking.bookingUrl || null,
      },
    });
  }
}

// Nothing to do is a valid outcome; the downstream stage handles an empty
// list without failing.
return out;
