import { fireEvent, render, screen, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { beforeEach, describe, expect, it, vi } from 'vitest'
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

describe('LandingPage polish', () => {
  beforeEach(() => {
    window.HTMLElement.prototype.scrollIntoView = vi.fn()
    window.matchMedia = vi.fn().mockReturnValue({
      matches: false,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    }) as unknown as typeof window.matchMedia
  })

  it('has a quick hero form and the full form with distinct names', () => {
    renderLanding('invite')
    expect(screen.getByRole('form', { name: 'Join the waitlist (quick)' })).toBeInTheDocument()
    expect(screen.getByRole('form', { name: 'Open-beta waitlist' })).toBeInTheDocument()
    expect(document.querySelectorAll('input[name="website"]').length).toBeGreaterThanOrEqual(3)
  })

  it('marks the product preview decorative', () => {
    renderLanding('invite')
    const preview = screen.getByText('Operating Systems — Week 3: Scheduling').closest('[aria-hidden="true"]')
    expect(preview).not.toBeNull()
  })

  it('renders the FAQ as disclosures, with beta questions only while closed', () => {
    const { unmount } = renderLanding('invite')
    const faq = screen.getByRole('region', { name: 'Questions' })
    expect(faq.querySelectorAll('details')).toHaveLength(5)
    expect(within(faq).getByText('What files work?')).toBeInTheDocument()
    unmount()
    renderLanding('open')
    expect(
      screen.getByRole('region', { name: 'Questions' }).querySelectorAll('details'),
    ).toHaveLength(2)
  })

  it('folds the removal form away until the footer link opens it', () => {
    renderLanding('invite')
    const details = document.querySelector<HTMLDetailsElement>('details#remove')!
    expect(details.open).toBe(false)
    const footer = screen.getByRole('contentinfo')
    fireEvent.click(within(footer).getByRole('link', { name: 'Remove me from the waitlist' }))
    expect(details.open).toBe(true)
    expect(screen.getByRole('form', { name: 'Remove me from the waitlist' })).toBeInTheDocument()
  })
})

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
