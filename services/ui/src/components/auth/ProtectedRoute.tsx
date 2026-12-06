import { lazy, Suspense } from 'react'
import { Navigate, Outlet, useLocation } from 'react-router-dom'
import { useAuth } from '../../hooks/useAuth'

// Lazy, so a signed-in session never downloads the public page.
const LandingPage = lazy(() => import('../../pages/LandingPage').then((m) => ({ default: m.LandingPage })))

function FullScreenSpinner() {
  return (
    <div className="min-h-screen flex items-center justify-center">
      <div className="animate-spin rounded-full h-8 w-8 border-b-2 border-sage" />
    </div>
  )
}

export function ProtectedRoute() {
  const { isAuthenticated, isLoading, isSelfHosted } = useAuth()
  const { pathname } = useLocation()

  if (isSelfHosted && !isLoading) return <Outlet />

  // Auth state unresolved: neither the landing page nor the dashboard yet, so a
  // signed-in visitor never sees the public page flash by on a reload.
  if (isLoading) return <FullScreenSpinner />

  if (!isAuthenticated) {
    // `/` is the one path a signed-out visitor may see. Every other deep link
    // still bounces to /login exactly as before.
    if (pathname === '/') {
      return (
        <Suspense fallback={<FullScreenSpinner />}>
          <LandingPage />
        </Suspense>
      )
    }
    return <Navigate to="/login" replace />
  }

  return <Outlet />
}
