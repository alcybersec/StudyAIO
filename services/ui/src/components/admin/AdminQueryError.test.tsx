import { MemoryRouter } from 'react-router-dom'
import { render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { classifyResponse, isMfaRequiredError } from '../../api/errors'
import { userErrorMessage } from '../../lib/userError'
import { AdminQueryError } from './AdminQueryError'

const mfaRequired = () =>
  classifyResponse(403, { detail: 'Enrol MFA to use admin features', code: 'mfa_required' })

function setup(error: unknown, onRetry?: () => void) {
  render(
    <MemoryRouter>
      <AdminQueryError error={error} title="Users couldn't load" onRetry={onRetry} />
    </MemoryRouter>,
  )
}

describe('AdminQueryError', () => {
  it('explains mfa_required and links to the MFA setup on the profile page', () => {
    setup(mfaRequired())

    expect(screen.getByRole('alert')).toHaveTextContent(/two-factor authentication is required/i)
    expect(screen.getByRole('link', { name: /set up two-factor/i })).toHaveAttribute('href', '/profile')
    expect(screen.queryByRole('button', { name: /retry/i })).not.toBeInTheDocument()
  })

  it('keeps the generic retryable error for other failures', () => {
    const onRetry = vi.fn()
    setup(classifyResponse(403, { detail: 'Forbidden' }), onRetry)

    expect(screen.getByText("Users couldn't load")).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /retry/i })).toBeInTheDocument()
    expect(screen.queryByRole('link')).not.toBeInTheDocument()
  })
})

describe('isMfaRequiredError', () => {
  it('matches only a 403 carrying the mfa_required code', () => {
    expect(isMfaRequiredError(mfaRequired())).toBe(true)
    expect(isMfaRequiredError(classifyResponse(403, { detail: 'nope' }))).toBe(false)
    expect(isMfaRequiredError(classifyResponse(401, { code: 'mfa_required' }))).toBe(false)
    expect(isMfaRequiredError(new Error('mfa_required'))).toBe(false)
  })

  it('gives toasts the MFA message instead of the generic permission one', () => {
    expect(userErrorMessage(mfaRequired())).toMatch(/two-factor authentication is required/i)
  })
})
