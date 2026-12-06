import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { RemovalRequestForm } from './RemovalRequestForm'

const fetchMock = vi.fn()

function reply(status: number, body: unknown) {
  fetchMock.mockImplementation(() =>
    Promise.resolve(
      new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } }),
    ),
  )
}

function renderForm() {
  const client = new QueryClient({ defaultOptions: { mutations: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <RemovalRequestForm />
    </QueryClientProvider>,
  )
}

async function submit(user: ReturnType<typeof userEvent.setup>, email = 'sam@example.com') {
  await user.type(screen.getByLabelText(/^Email/), email)
  await user.click(screen.getByRole('button', { name: 'Request removal' }))
}

beforeEach(() => {
  fetchMock.mockReset()
  vi.stubGlobal('fetch', fetchMock)
})
afterEach(() => vi.unstubAllGlobals())

describe('RemovalRequestForm', () => {
  it('has a hidden, unreachable, empty honeypot and no mailto', () => {
    const { container } = renderForm()
    const hp = container.querySelector<HTMLInputElement>('input[name="website"]')!
    expect(hp.value).toBe('')
    expect(hp.tabIndex).toBe(-1)
    expect(hp.getAttribute('autocomplete')).toBe('off')
    expect(hp.closest('[aria-hidden="true"]')).not.toBeNull()
    expect(container.querySelector('a[href^="mailto:"]')).toBeNull()
  })

  it('posts email and empty honeypot, then shows the one fixed message', async () => {
    reply(202, { status: 'received' })
    const user = userEvent.setup()
    renderForm()
    await submit(user)
    expect(await screen.findByRole('status')).toHaveTextContent(
      'If that address is on the waitlist, it will be removed.',
    )
    const [url, init] = fetchMock.mock.calls[0]
    expect(url).toBe('/api/waitlist/removal-requests')
    expect(JSON.parse(init.body)).toEqual({ email: 'sam@example.com', website: '' })
  })

  it('does not call the API for a malformed email', async () => {
    const user = userEvent.setup()
    renderForm()
    await submit(user, 'nope')
    expect(await screen.findByText('Enter a valid email address.')).toBeInTheDocument()
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('maps a 422 to a field error', async () => {
    reply(422, { detail: [{ loc: ['body', 'email'], msg: 'bad', type: 'value_error' }] })
    const user = userEvent.setup()
    renderForm()
    await submit(user)
    expect(await screen.findByText(/check the highlighted fields/i)).toBeInTheDocument()
    expect(screen.getByText('Enter a valid email address.')).toBeInTheDocument()
  })

  it.each([
    [429, { error: 'Rate limit exceeded: 3 per 1 minute' }, "We're getting a lot of requests right now. Please try again later."],
    [503, { detail: 'Service temporarily unavailable.' }, /briefly unavailable/i],
  ])('shows a friendly message for %i', async (status, body, text) => {
    reply(status, body)
    const user = userEvent.setup()
    renderForm()
    await submit(user)
    expect(await screen.findByText(text)).toBeInTheDocument()
    expect(screen.getByLabelText(/^Email/)).toHaveValue('sam@example.com')
  })
})
