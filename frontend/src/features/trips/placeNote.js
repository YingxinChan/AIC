// The one-line warning shown on an activity card when the place check found a problem.
// A place Google confirmed, one we couldn't match (personal items like "Lunch with Mia")
// and anything never checked show nothing: there is nothing for the traveller to act on.
//
// Statuses come from the backend's services/activity_validation.py.

const MESSAGES = {
  closed_that_day: { text: 'This place looks closed on this day' },
  closed_at_time: { text: 'This place may be closed at this time', withHours: true },
  partly_open: { text: 'This place is only open for part of this time', withHours: true },
  permanently_closed: { text: 'This place appears to be permanently closed' },
  temporarily_closed: { text: 'This place appears to be temporarily closed' },
  not_found: { text: "We couldn't confirm this place exists" },
}

export function placeNote(activity) {
  const message = MESSAGES[activity?.validation_status]
  if (!message) return null
  const hours = message.withHours && activity.validation_note ? ` (${activity.validation_note})` : ''
  return `${message.text}${hours}.`
}
