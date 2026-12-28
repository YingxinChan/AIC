import { render, screen } from '@testing-library/react'
import { MemoryRouter, Routes, Route } from 'react-router-dom'
import { vi } from 'vitest'
import ProtectedRoute from './ProtectedRoute'
import * as useAuthModule from '../features/auth/useAuth'

test('redirects to /login when not authenticated', () => {
  vi.spyOn(useAuthModule, 'useAuth').mockReturnValue({ user: null, loading: false, login: vi.fn(), logout: vi.fn() })
  render(
    <MemoryRouter initialEntries={['/dashboard']}>
      <Routes>
        <Route element={<ProtectedRoute />}>
          <Route path="/dashboard" element={<div>Protected</div>} />
        </Route>
        <Route path="/login" element={<div>Login page</div>} />
      </Routes>
    </MemoryRouter>
  )
  expect(screen.getByText('Login page')).toBeInTheDocument()
  expect(screen.queryByText('Protected')).not.toBeInTheDocument()
})

test('renders outlet when authenticated', () => {
  vi.spyOn(useAuthModule, 'useAuth').mockReturnValue({ user: { id: 1, email: 'test@example.com' }, loading: false, login: vi.fn(), logout: vi.fn() })
  render(
    <MemoryRouter initialEntries={['/dashboard']}>
      <Routes>
        <Route element={<ProtectedRoute />}>
          <Route path="/dashboard" element={<div>Protected</div>} />
        </Route>
        <Route path="/login" element={<div>Login page</div>} />
      </Routes>
    </MemoryRouter>
  )
  expect(screen.getByText('Protected')).toBeInTheDocument()
})

function renderAt(path, user) {
  vi.spyOn(useAuthModule, 'useAuth').mockReturnValue({ user, loading: false, login: vi.fn(), logout: vi.fn() })
  render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route element={<ProtectedRoute admin />}>
          <Route path="/admin" element={<div>Admin page</div>} />
        </Route>
        <Route element={<ProtectedRoute />}>
          <Route path="/dashboard" element={<div>User page</div>} />
        </Route>
      </Routes>
    </MemoryRouter>
  )
}

test('sends an admin who opens a user page to /admin', () => {
  renderAt('/dashboard', { id: 1, is_admin: true })
  expect(screen.getByText('Admin page')).toBeInTheDocument()
})

test('sends a normal user who opens /admin to /dashboard', () => {
  renderAt('/admin', { id: 1, is_admin: false })
  expect(screen.getByText('User page')).toBeInTheDocument()
})
