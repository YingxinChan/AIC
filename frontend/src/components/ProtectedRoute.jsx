import { Navigate, Outlet } from 'react-router-dom'
import { useAuth } from '../features/auth/useAuth'
import PageLoader from './PageLoader'

// Guards both the traveller pages and, with `admin`, the admin page. Each kind of
// account is sent to its own home. This is only navigation: the server is what
// protects admin data (see require_admin in backend/core/security.py).
export default function ProtectedRoute({ admin = false }) {
  const { user, loading } = useAuth()
  if (loading) {
    // This is the single most-frequently-seen loading state in the app —
    // it gates every authenticated page on every cold load, before Nav or
    // AppLayout even mount — so it gets the same branded takeover as every
    // other whole-page load, not a bare "Loading..." string.
    return (
      <div className="min-h-screen flex items-center justify-center bg-surface">
        <PageLoader label="Loading…" />
      </div>
    )
  }
  if (!user) return <Navigate to="/login" replace />
  if (Boolean(user.is_admin) !== admin) return <Navigate to={user.is_admin ? '/admin' : '/dashboard'} replace />
  return <Outlet />
}
