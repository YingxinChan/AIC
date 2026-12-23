import api from '../../lib/api'

const tripUrl = id => `/api/trips/${id}/preferences`
export const getProfile = () => api.get('/api/preferences').then(r => r.data)
export const saveProfile = value => api.put('/api/preferences', value).then(r => r.data)
export const getTripPreferences = id => api.get(tripUrl(id)).then(r => r.data)
export const saveTripPreferences = (id, value, remember) =>
  api.put(tripUrl(id) + (remember ? '?save_to_profile=true' : ''), value).then(r => r.data)
export const inheritPreferences = id => api.delete(tripUrl(id)).then(r => r.data)
