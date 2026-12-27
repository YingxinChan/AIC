import PreferenceSelector, { LoadStatus, RememberChoice } from './PreferenceSelector'
import { usePreferences } from './usePreferences'

export default function NewTripPreferences({ draft, updateDraft }) {
  const { data, loadError, retry } = usePreferences()
  const custom = draft.preferences != null
  return <section className="space-y-3 border-t border-brand-100 pt-4">
    <h3 className="font-semibold">Travel preferences</h3>
    <p className="text-sm text-ink-muted">This trip uses your account preferences unless you customise them.</p>
    <label className="flex items-center gap-2 text-sm">
      <input type="checkbox" checked={custom} disabled={!custom && !data}
        onChange={e => updateDraft({ preferences: e.target.checked ? data : null, rememberPreferences: false })} />
      Customise for this trip
    </label>
    {custom ? <>
      <PreferenceSelector value={draft.preferences} onChange={preferences => updateDraft({ preferences })} />
      <RememberChoice checked={Boolean(draft.rememberPreferences)} onChange={rememberPreferences => updateDraft({ rememberPreferences })} />
    </> : !data && <LoadStatus failed={loadError} retry={retry} />}
  </section>
}
