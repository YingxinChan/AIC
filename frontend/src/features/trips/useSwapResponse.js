import { useState } from 'react'
import { acceptSwap, rejectSwap, suggestAnotherSwap, reopenSwap, getItinerary } from './itineraryApi'

const REQUESTS = {
  accept: acceptSwap,
  reject: rejectSwap,
  another: suggestAnotherSwap,
  reopen: reopenSwap,
}

const SUCCESS_MESSAGES = {
  accept: 'Swap accepted — itinerary updated',
  reject: 'Keeping your original plan',
  another: 'Here’s another suggestion',
  reopen: 'Suggestion brought back',
}

// Everything a user can do with a suggested weather swap: accept, reject, ask
// for another (Claude picks a different venue), or bring a rejected one back.
// Like every other itinerary mutation, the endpoints return the full refreshed
// itinerary, so the card, the map pin and the type badge all update from one
// setItinerary.
export function useSwapResponse({ tripId, setItinerary, toast, setItineraryNotice }) {
  // Which activity has a request in flight, and which one — so every swap
  // button disables (a double-click can't send two requests) while only the
  // clicked one swaps its label for a loading message.
  const [respondingActivityId, setRespondingActivityId] = useState(null)
  const [respondingAction, setRespondingAction] = useState(null)

  const respondToSwap = async (activity, action) => {
    if (respondingActivityId !== null) return
    setRespondingActivityId(activity.id)
    setRespondingAction(action)
    try {
      const updated = await REQUESTS[action](tripId, activity.id)
      setItinerary(updated)
      toast.show(SUCCESS_MESSAGES[action])
    } catch (err) {
      setItineraryNotice(err.response?.data?.detail || 'That didn’t go through — try again.')
      // 404/409 means the suggestion is gone or already handled elsewhere
      // (another tab, a regenerate, an edit) — reload so the card shows the
      // truth instead of stale buttons. A 502 (Claude couldn't find another)
      // changes nothing, so the existing suggestion and buttons stay as they are.
      if ([404, 409].includes(err.response?.status)) {
        try {
          setItinerary(await getItinerary(tripId))
        } catch {
          // keep the notice above; the next page load will resync
        }
      }
    }
    setRespondingActivityId(null)
    setRespondingAction(null)
  }

  return {
    respondingActivityId,
    respondingAction,
    handleAcceptSwap: (activity) => respondToSwap(activity, 'accept'),
    handleRejectSwap: (activity) => respondToSwap(activity, 'reject'),
    handleSuggestAnother: (activity) => respondToSwap(activity, 'another'),
    handleReopenSwap: (activity) => respondToSwap(activity, 'reopen'),
  }
}
