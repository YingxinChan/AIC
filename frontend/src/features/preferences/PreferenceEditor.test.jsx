import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { vi } from 'vitest'
import api from '../../lib/api'
import PreferenceEditor from './PreferenceEditor'
import { categoryLabel, defaults } from './preferences'

vi.mock('../../lib/api', () => ({ default: { get: vi.fn(), put: vi.fn(), delete: vi.fn() } }))
beforeEach(() => vi.resetAllMocks())

test('loads, edits and resets account preferences, retaining edits after a failed save', async () => {
  api.get.mockRejectedValueOnce(Error()).mockResolvedValueOnce({ data: defaults })
  render(<PreferenceEditor />)
  fireEvent.click(await screen.findByRole('button', { name: 'Try again' }))
  expect(await screen.findByLabelText('A mix of both')).toBeChecked()
  fireEvent.click(screen.getByLabelText('Architecture'))
  fireEvent.click(screen.getByLabelText('Shopping'))
  fireEvent.click(screen.getByLabelText('Outdoors'))
  const next = { interests: ['architecture', 'shopping'], environment_preference: 'outdoor' }
  api.put.mockRejectedValueOnce(Error()).mockResolvedValueOnce({ data: next }).mockResolvedValueOnce({ data: defaults })
  const save = screen.getByRole('button', { name: 'Save preferences' })
  fireEvent.click(save)
  await screen.findByText(/couldn’t save preferences/i)
  expect(screen.getByLabelText('Shopping')).toBeChecked()
  fireEvent.click(save)
  await screen.findByText('Preferences saved.')
  expect(api.put).toHaveBeenLastCalledWith('/api/preferences', next)
  fireEvent.click(screen.getByRole('button', { name: 'Reset to defaults' }))
  fireEvent.click(save)
  await waitFor(() => expect(api.put).toHaveBeenLastCalledWith('/api/preferences', defaults))
})

test('distinguishes inherited and explicitly empty preferences and restores inheritance via DELETE', async () => {
  const inherited = { trip_preferences: null, effective_preferences: defaults }
  api.get.mockResolvedValueOnce({ data: inherited })
  api.put.mockResolvedValueOnce({ data: { trip_preferences: defaults, effective_preferences: defaults } })
  api.delete.mockResolvedValueOnce({ data: inherited })
  render(<PreferenceEditor tripId="42" />)
  await screen.findByText('Using account preferences')
  expect(api.get).toHaveBeenCalledWith('/api/trips/42/preferences')
  fireEvent.click(screen.getByLabelText('Save these choices to my account'))
  fireEvent.click(screen.getByRole('button', { name: 'Save trip preferences' }))
  await screen.findByText('Using custom trip preferences')
  expect(api.put).toHaveBeenCalledWith('/api/trips/42/preferences?save_to_profile=true', defaults)
  fireEvent.click(screen.getByRole('button', { name: 'Use account preferences' }))
  await screen.findByText('Using account preferences')
  expect(api.delete).toHaveBeenCalledWith('/api/trips/42/preferences')
})

test('labels follow the displayed activity including unknown and empty alternatives', () => {
  const activity = { original_categories: ['food_drink'], alternate_categories: ['shopping'] }
  expect(categoryLabel(activity)).toBe('Food & Drink')
  expect(categoryLabel({ ...activity, is_swapped: true })).toBe('Shopping')
  for (const categories of [[], null, undefined]) {
    expect(categoryLabel({ ...activity, is_swapped: true, alternate_categories: categories })).toBe('')
  }
})
