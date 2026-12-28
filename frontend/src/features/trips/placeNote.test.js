// Test: npm test placenote
import { placeNote } from './placeNote'

test.each([
  [undefined],
  [null],
  [{}],
  [{ validation_status: '' }],
  [{ validation_status: 'verified', validation_note: 'Monday: 10:00 AM – 5:00 PM' }],
  [{ validation_status: 'something_new' }],
])('shows nothing for %j', (activity) => {
  expect(placeNote(activity)).toBeNull()
})

test.each([
  ['closed_that_day', 'This place looks closed on this day.'],
  ['permanently_closed', 'This place appears to be permanently closed.'],
  ['temporarily_closed', 'This place appears to be temporarily closed.'],
  ['not_found', "We couldn't confirm this place exists."],
])('%s gets its own plain message with no hours', (status, text) => {
  expect(placeNote({ validation_status: status, validation_note: 'Monday: Closed' })).toBe(text)
})

test('a time clash includes that day\'s hours when there are any', () => {
  expect(placeNote({ validation_status: 'closed_at_time', validation_note: 'Monday: 10:00 AM – 5:00 PM' }))
    .toBe('This place may be closed at this time (Monday: 10:00 AM – 5:00 PM).')
  expect(placeNote({ validation_status: 'partly_open', validation_note: 'Friday: 10:00 AM – 8:30 PM' }))
    .toBe('This place is only open for part of this time (Friday: 10:00 AM – 8:30 PM).')
  expect(placeNote({ validation_status: 'closed_at_time', validation_note: '' }))
    .toBe('This place may be closed at this time.')
})
