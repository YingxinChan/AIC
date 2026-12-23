import { useEffect, useState } from 'react'
import { getProfile, getTripPreferences } from './preferencesApi'

export function usePreferences(tripId) {
  const [result, setResult] = useState(null)
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    let active = true
    setResult(null)
    const request = tripId ? getTripPreferences(tripId) : getProfile()
    request.then(data => {
      if (active) setResult({ tripId, attempt, data })
    }).catch(() => {
      if (active) setResult({ tripId, attempt, loadError: true })
    })
    return () => { active = false }
  }, [tripId, attempt])

  // Effects run after render. Only expose the response for this trip and attempt.
  const current = result?.tripId === tripId && result?.attempt === attempt
  function setData(data) {
    setResult(previous => previous?.tripId === tripId && previous?.attempt === attempt
      ? { tripId, attempt, data }
      : previous)
  }
  return {
    data: current ? result.data : null,
    loadError: current && Boolean(result.loadError),
    setData,
    retry: () => setAttempt(n => n + 1),
  }
}
