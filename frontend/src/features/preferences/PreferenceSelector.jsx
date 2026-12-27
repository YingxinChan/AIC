import { useId } from 'react'
import Button from '../../components/Button'
import { environments, interests } from './preferences'

export function LoadStatus({ failed, retry }) {
  if (failed) return <div role="alert" className="text-sm">Couldn’t load preferences. <Button size="sm" variant="ghost" onClick={retry}>Try again</Button></div>
  return <p role="status" className="text-sm text-ink-muted">Loading preferences…</p>
}

export function RememberChoice({ checked, onChange }) {
  return <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={checked} onChange={e => onChange(e.target.checked)} /> Save these choices to my account</label>
}

export default function PreferenceSelector({ value, onChange }) {
  const name = useId()
  return <div className="space-y-4">
    <p className="text-sm text-ink-muted">Your choices guide recommendations. Weather suitability takes priority.</p>
    {[
      ['Interests', interests, 'checkbox'],
      ['Preferred setting', environments, 'radio'],
    ].map(([legend, options, type]) => <fieldset key={legend}>
      <legend className="field-label">{legend}</legend>
      <div className="flex flex-wrap gap-2">
        {Object.entries(options).map(([id, label]) => {
          const multi = type === 'checkbox'
          const selected = multi ? value.interests.includes(id) : value.environment_preference === id
          function change() {
            if (!multi) return onChange({ ...value, environment_preference: id })
            const next = selected ? value.interests.filter(item => item !== id) : [...value.interests, id]
            onChange({ ...value, interests: next })
          }
          return <label key={id} className={`flex cursor-pointer items-center gap-2 rounded-full border px-3 py-2 text-sm focus-within:ring-2 focus-within:ring-brand-500 ${selected ? 'bg-brand-50 border-brand-600 text-brand-700' : 'border-brand-200 text-ink'}`}>
            <input type={type} name={multi ? undefined : name} checked={selected} onChange={change} className="accent-brand-600" />
            {label}
          </label>
        })}
      </div>
    </fieldset>)}
  </div>
}
