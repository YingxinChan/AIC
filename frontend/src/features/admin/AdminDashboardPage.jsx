import { useNavigate } from 'react-router-dom'
import { logout } from '../auth/authApi'
import { useAuth } from '../auth/useAuth'
import Button from '../../components/Button'

export default function AdminDashboardPage() {
  const { user, logout: clearUser } = useAuth()
  const navigate = useNavigate()

  async function handleLogout() {
    try {
      await logout()
    } catch {
      // the token is discarded either way (see authApi.logout)
    }
    clearUser()
    navigate('/login')
  }

  return (
    <main className="min-h-screen bg-surface max-w-4xl mx-auto px-4 sm:px-6 py-10">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="heading-1">Admin dashboard</h1>
          <p className="text-body-sm text-ink-muted mt-1.5">{user.email}</p>
        </div>
        <Button onClick={handleLogout}>Log out</Button>
      </div>
      <p className="text-body-sm text-ink-muted mt-10">Analytics will appear here.</p>
    </main>
  )
}
