import { useState } from 'react'
import Button from '../../components/Button'
import { defaults } from './preferences'
import { saveProfile, saveTripPreferences, inheritPreferences } from './preferencesApi'
import PreferenceSelector, { LoadStatus, RememberChoice } from './PreferenceSelector'
import { usePreferences } from './usePreferences'

export default function PreferenceEditor({ tripId }) {
  const { data, setData, loadError, retry } = usePreferences(tripId)
  const [draft, setDraft] = useState(null)
  const [remember, setRemember] = useState(false)
  const [saving, setSaving] = useState(false)
  const [message, setMessage] = useState('')
  if (!data) return <LoadStatus failed={loadError} retry={retry} />

  const value = draft ?? (tripId ? data.effective_preferences : data)
  async function save(restore = false) {
    if (saving) return
    setSaving(true)
    setMessage('')
    try {
      let result
      if (restore) result = await inheritPreferences(tripId)
      else if (tripId) result = await saveTripPreferences(tripId, value, remember)
      else result = await saveProfile(value)
      setData(result)
      setDraft(null)
      setRemember(false)
      setMessage('Preferences saved.')
    } catch {
      setMessage('Couldn’t save preferences. Please try again.')
    } finally {
      setSaving(false)
    }
  }
  return <fieldset disabled={saving} className="space-y-4">
    {tripId ? <>
      <p className="text-sm font-medium">{data.trip_preferences === null ? 'Using account preferences' : 'Using custom trip preferences'}</p>
      <p className="text-sm text-ink-muted">Changes apply to the next itinerary you generate and future recommendations. Your current itinerary stays as planned.</p>
    </> : <p className="text-sm text-ink-muted">These choices apply to future trips and trips that use your account preferences.</p>}
    <PreferenceSelector value={value} onChange={next => { setDraft(next); setMessage('') }} />
    {tripId && <RememberChoice checked={remember} onChange={setRemember} />}
    <div className="flex flex-wrap gap-2">
      <Button onClick={() => save()}>{saving ? 'Saving…' : tripId ? 'Save trip preferences' : 'Save preferences'}</Button>
      {tripId ? data.trip_preferences !== null && <Button variant="secondary" onClick={() => save(true)}>Use account preferences</Button>
        : <Button variant="ghost" onClick={() => { setDraft(defaults); setMessage('Defaults selected. Save to apply.') }}>Reset to defaults</Button>}
    </div>
    <p role="status" className="text-sm text-ink-muted">{message}</p>
  </fieldset>
}
