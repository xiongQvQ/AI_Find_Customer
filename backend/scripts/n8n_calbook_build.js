// Cal.com booking -> Twenty sync: stage 2 — find the person and build the
// calendar event payload.
//
// Input : one normalised booking (see n8n_calbook_normalise.js) with the
//         Twenty person lookup result already merged in.
// Output: the booking plus the GraphQL request bodies for the writes.

const b = $input.first().json;

// ---- person lookup result -------------------------------------------------
// The Twenty query node returns { data: { people: { edges: [ { node: { id } } ] } } }.
const twentyResponse = b.twentyPeopleResponse || b.data || {};
const peopleEdges =
  (twentyResponse.people && twentyResponse.people.edges) || [];
const personId = peopleEdges.length ? peopleEdges[0].node.id : null;

// A booking from someone who is not in the CRM yet still deserves a record:
// we create the person first so the event and task have a real target.
// Only skip when we genuinely cannot identify the attendee.
if (!b.attendeeEmail) {
  return { json: { ...b, skipped: true, skipReason: 'no_attendee_email' } };
}

// ---- calendar event -------------------------------------------------------
const title = b.calTitle || 'Somwyn intro call';
const descriptionParts = [];
if (b.calDescription) descriptionParts.push(b.calDescription);
descriptionParts.push(
  'Booked via Cal.com.',
  `Cal.com booking id: ${b.calUid}`,
  `Attendee: ${b.attendeeName || b.attendeeEmail}`,
);
if (b.eventTypeId) descriptionParts.push(`Event type id: ${b.eventTypeId}`);

const eventInput = {
  title,
  description: descriptionParts.join('\n'),
  startsAt: b.startsAt,
  endsAt: b.endsAt,
  isFullDay: false,
  isCanceled: false,
  // iCalUid doubles as the idempotency key: Cal.com's booking uid is stable
  // and unique, so we can look the event up by it before creating one.
  iCalUid: `cal-${b.calUid}`,
};
if (b.location) eventInput.location = b.location;

// ---- task -----------------------------------------------------------------
// The task is the sales follow-up, which is the actual business object.
const taskInput = {
  title: `Follow up: ${title} (${b.attendeeName || b.attendeeEmail})`,
  bodyV2: {
    markdown: [
      `Cal.com booking: ${b.calUid}`,
      `Attendee: ${b.attendeeName || ''} <${b.attendeeEmail}>`,
      `When: ${b.startsAt} → ${b.endsAt}`,
      b.location ? `Location: ${b.location}` : '',
    ]
      .filter(Boolean)
      .join('\n'),
  },
  status: 'TODO',
  dueAt: b.startsAt,
};

return {
  json: {
    ...b,
    personId: personId || null,
    createEventBody: {
      query:
        'mutation E($data: CalendarEventCreateInput!) { createCalendarEvent(data: $data) { id title startsAt endsAt iCalUid } }',
      variables: { data: eventInput },
    },
    createParticipantBody: {
      query:
        'mutation P($data: CalendarEventParticipantCreateInput!) { createCalendarEventParticipant(data: $data) { id } }',
      variables: {
        data: {
          // personId is filled in by the next stage, once the calendar
          // event id is known.
          handle: b.attendeeEmail,
          displayName: b.attendeeName || b.attendeeEmail,
          isOrganizer: false,
          responseStatus: 'ACCEPTED',
          calendarEventId: '__EVENT_ID__',
          personId: personId || null,
        },
      },
    },
    createTargetBody: {
      query:
        'mutation T($data: CalendarEventTargetCreateInput!) { createCalendarEventTarget(data: $data) { id } }',
      variables: {
        data: {
          isAutomaticallyAssigned: true,
          isManuallyAssigned: false,
          calendarEventId: '__EVENT_ID__',
          targetPersonId: personId || null,
        },
      },
    },
    createTaskBody: {
      query:
        'mutation T($data: TaskCreateInput!) { createTask(data: $data) { id title status dueAt } }',
      variables: { data: taskInput },
    },
    createTaskTargetBody: {
      query:
        'mutation TT($data: TaskTargetCreateInput!) { createTaskTarget(data: $data) { id } }',
      variables: {
        data: {
          taskId: '__TASK_ID__',
          targetPersonId: personId || null,
        },
      },
    },
  },
};
