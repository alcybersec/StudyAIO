import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { describe, expect, it, vi } from 'vitest'
import { LandingPage } from './LandingPage'

const auth = vi.hoisted(() => ({ value: {} as Record<string, unknown> }))
vi.mock('../hooks/useAuth', () => ({ useAuth: () => auth.value }))

function renderLanding(mode: 'open' | 'invite' | 'closed') {
  auth.value = {
    authConfig: { registration_mode: mode, invite_required: mode === 'invite' },
  }
  return render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter>
        <LandingPage />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

describe('LandingPage', () => {
  it('has one h1, the landmarks, the waitlist form and a title', () => {
    renderLanding('invite')
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1)
    expect(screen.getByRole('banner')).toBeInTheDocument()
    expect(screen.getByRole('main')).toBeInTheDocument()
    expect(screen.getByRole('contentinfo')).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'Join the open-beta waitlist' })).toBeInTheDocument()
    expect(document.title).toMatch(/StudyAIO/)
    expect(screen.getAllByRole('link', { name: 'Log in' }).length).toBeGreaterThanOrEqual(2)
  })

  it('offers the invite link only when registration needs an invite', () => {
    const { unmount } = renderLanding('invite')
    expect(screen.getByText('Have an invite?')).toBeInTheDocument()
    unmount()
    renderLanding('closed')
    expect(screen.queryByText('Have an invite?')).toBeNull()
    expect(screen.getByText('Closed beta')).toBeInTheDocument()
  })

  it('drops the waitlist and offers sign-up when registration is open', () => {
    renderLanding('open')
    expect(screen.queryByText('Closed beta')).toBeNull()
    expect(screen.getByText('Open beta')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Create your account' })).toHaveAttribute('href', '/register')
    expect(screen.queryByLabelText(/^Email/)).toBeNull()
  })
})
