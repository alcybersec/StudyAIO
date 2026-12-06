import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { WaitlistForm } from './WaitlistForm'

// The real API client runs; only the network edge is faked, so a 422/429/503
// takes the same classification path it does in the browser.
const fetchMock = vi.fn()

function reply(status: number, body: unknown) {
  fetchMock.mockImplementation(() =>
    Promise.resolve(
      new Response(JSON.stringify(body), {
        status,
        headers: { 'Content-Type': 'application/json' },
      }),
    ),
  )
}

function renderForm() {
  const client = new QueryClient({ defaultOptions: { mutations: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <WaitlistForm />
    </QueryClientProvider>,
  )
}

async function fillAndSubmit(user: ReturnType<typeof userEvent.setup>, email = 'sam@example.com') {
  await user.type(screen.getByLabelText(/^Email/), email)
  await user.click(screen.getByRole('button', { name: 'Join the waitlist' }))
}

beforeEach(() => {
  fetchMock.mockReset()
  vi.stubGlobal('fetch', fetchMock)
})
afterEach(() => vi.unstubAllGlobals())

describe('WaitlistForm', () => {
  it('renders the honeypot hidden, unreachable and empty', () => {
    renderForm()
    const hp = document.querySelector<HTMLInputElement>('input[name="website"]')!
    expect(hp).not.toBeNull()
    expect(hp.value).toBe('')
    expect(hp.tabIndex).toBe(-1)
    expect(hp.getAttribute('autocomplete')).toBe('off')
    expect(hp.closest('[aria-hidden="true"]')).not.toBeNull()
  })

  it('sends the trimmed fields and an empty honeypot, then shows one success message', async () => {
    reply(202, { status: 'received' })
    const user = userEvent.setup()
    renderForm()
    await user.type(screen.getByLabelText(/^Name/), '  Sam ')
    await fillAndSubmit(user, 'sam@example.com')

    expect(await screen.findByRole('status')).toHaveTextContent("You're on the list")
    const [url, init] = fetchMock.mock.calls[0]
    expect(url).toBe('/api/waitlist')
    expect(init.method).toBe('POST')
    expect(JSON.parse(init.body)).toEqual({
      email: 'sam@example.com',
      name: 'Sam',
      institution: null,
      field_of_study: null,
      website: '',
    })
    expect(screen.queryByText(/already/i)).toBeNull()
  })

  it('does not call the API for a missing or malformed email', async () => {
    const user = userEvent.setup()
    renderForm()
    await user.click(screen.getByRole('button', { name: 'Join the waitlist' }))
    expect(await screen.findByText('Enter your email address.')).toBeInTheDocument()
    await user.type(screen.getByLabelText(/^Email/), 'nope')
    await user.click(screen.getByRole('button', { name: 'Join the waitlist' }))
    expect(await screen.findByText('Enter a valid email address.')).toBeInTheDocument()
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('maps a 422 to a field error and a summary', async () => {
    reply(422, { detail: [{ loc: ['body', 'email'], msg: 'bad', type: 'value_error' }] })
    const user = userEvent.setup()
    renderForm()
    await fillAndSubmit(user)
    expect(await screen.findByText('Enter a valid email address.')).toBeInTheDocument()
    expect(screen.getByText(/check the highlighted fields/i)).toBeInTheDocument()
  })

  it.each([
    [429, { error: 'Rate limit exceeded: 5 per 1 minute' }, /lot of requests/i],
    [503, { detail: 'Service temporarily unavailable. Please retry shortly.' }, /briefly unavailable/i],
  ])('shows a friendly message for %i and keeps the form', async (status, body, text) => {
    reply(status, body)
    const user = userEvent.setup()
    renderForm()
    await fillAndSubmit(user)
    expect(await screen.findByText(text)).toBeInTheDocument()
    expect(screen.getByLabelText(/^Email/)).toHaveValue('sam@example.com')
  })
})
