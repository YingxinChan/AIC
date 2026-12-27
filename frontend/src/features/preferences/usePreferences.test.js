import { act, renderHook, waitFor } from '@testing-library/react'
import { vi } from 'vitest'
import { getTripPreferences } from './preferencesApi'
import { usePreferences } from './usePreferences'

vi.mock('./preferencesApi', () => ({ getTripPreferences: vi.fn() }))

test('changing trips hides previous data immediately and retry only restores the new trip', async () => {
  const first = { effective_preferences: { interests: ['shopping'] } }
  const second = { effective_preferences: { interests: [] } }
  let rejectSecond
  getTripPreferences.mockResolvedValueOnce(first)
    .mockReturnValueOnce(new Promise((_, reject) => { rejectSecond = reject }))
    .mockResolvedValueOnce(second)
  const renders = []
  const { result, rerender } = renderHook(id => {
    const state = usePreferences(id)
    renders.push({ id, data: state.data })
    return state
  }, { initialProps: '1' })
  await waitFor(() => expect(result.current.data).toBe(first))
  const previousSave = result.current.setData
  rerender('2')
  expect(renders.filter(render => render.id === '2').every(render => render.data == null)).toBe(true)
  await act(async () => rejectSecond(new Error('offline')))
  expect(result.current.loadError).toBe(true)
  act(() => result.current.retry())
  await waitFor(() => expect(result.current.data).toBe(second))
  act(() => previousSave(first))
  expect(result.current.data).toBe(second)
  expect(getTripPreferences.mock.calls).toEqual([['1'], ['2'], ['2']])
})
