import { render, screen } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ProtectedRoute } from './ProtectedRoute'

const auth = vi.hoisted(() => ({ value: {} as Record<string, unknown> }))
vi.mock('../../hooks/useAuth', () => ({ useAuth: () => auth.value }))

function setAuth(over: Record<string, unknown>) {
  auth.value = {
    isAuthenticated: false,
    isLoading: false,
    isSelfHosted: false,
    authConfig: { registration_mode: 'invite', invite_required: true, self_hosted: false },
    ...over,
  }
}

function renderAt(path: string) {
  return render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route element={<ProtectedRoute />}>
            <Route path="/" element={<h1>Dashboard</h1>} />
            <Route path="/courses" element={<h1>Courses</h1>} />
          </Route>
          <Route path="/login" element={<h1>Login page</h1>} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

beforeEach(() => setAuth({}))

describe('ProtectedRoute and the public landing page', () => {
  it('shows the landing page with the closed-beta marker at / when logged out', async () => {
    renderAt('/')
    expect(
      await screen.findByRole('heading', { level: 1, name: /Turn lecture files/ }),
    ).toBeInTheDocument()
    expect(screen.getByText('Closed beta')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Join the open-beta waitlist' })).toBeInTheDocument()
    expect(screen.queryByText('Dashboard')).toBeNull()
  })

  it('shows the dashboard at / when logged in', () => {
    setAuth({ isAuthenticated: true })
    renderAt('/')
    expect(screen.getByRole('heading', { name: 'Dashboard' })).toBeInTheDocument()
    expect(screen.queryByText('Closed beta')).toBeNull()
  })

  it('shows neither while auth is loading, so there is no flash of the landing page', () => {
    setAuth({ isLoading: true, isAuthenticated: false })
    renderAt('/')
    expect(screen.queryByText('Closed beta')).toBeNull()
    expect(screen.queryByRole('heading', { name: 'Dashboard' })).toBeNull()
  })

  it('still sends a logged-out deep link to /login', () => {
    renderAt('/courses')
    expect(screen.getByRole('heading', { name: 'Login page' })).toBeInTheDocument()
  })

  it('renders the app for a self-hosted install', () => {
    setAuth({ isSelfHosted: true, isAuthenticated: true })
    renderAt('/')
    expect(screen.getByRole('heading', { name: 'Dashboard' })).toBeInTheDocument()
  })
})
