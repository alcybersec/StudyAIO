import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { WaitlistPanel } from './WaitlistPanel'
import {
  useAdminWaitlist,
  useDeleteWaitlistEntry,
  useInviteWaitlistEntry,
} from '../../hooks/useApi'
import { classifyResponse } from '../../api/errors'

vi.mock('../../hooks/useApi', () => ({
  useAdminWaitlist: vi.fn(),
  useInviteWaitlistEntry: vi.fn(),
  useDeleteWaitlistEntry: vi.fn(),
}))

const toast = vi.hoisted(() => ({
  success: vi.fn(),
  error: vi.fn(),
  warning: vi.fn(),
  info: vi.fn(),
}))
vi.mock('sonner', () => ({ toast }))

const mockList = vi.mocked(useAdminWaitlist)
const mockInvite = vi.mocked(useInviteWaitlistEntry)
const mockDelete = vi.mocked(useDeleteWaitlistEntry)
const asResult = (q: object) => q as never

const entry = (over: Record<string, unknown> = {}) => ({
  id: 'w1',
  email: 'sam@example.com',
  name: 'Sam',
  institution: null,
  field_of_study: null,
  status: 'waiting',
  invite_id: null,
  invited_at: null,
  invite_accepted_at: null,
  removal_requested_at: null,
  created_at: '2026-12-01T10:00:00Z',
  ...over,
})

const inviteMutate = vi.fn()
const deleteMutate = vi.fn()

function withEntries(entries: ReturnType<typeof entry>[], total = entries.length) {
  mockList.mockReturnValue(
    asResult({ data: { entries, total, offset: 0, limit: 25 }, isLoading: false, isError: false, refetch: vi.fn() }),
  )
}

beforeEach(() => {
  vi.clearAllMocks()
  mockInvite.mockReturnValue(asResult({ mutate: inviteMutate, isPending: false }))
  mockDelete.mockReturnValue(asResult({ mutate: deleteMutate, isPending: false }))
})

describe('WaitlistPanel', () => {
  it('lists entries oldest-first as given, invite only on waiting rows', () => {
    withEntries([entry(), entry({ id: 'w2', email: 'kim@example.com', status: 'invited' })])
    render(<WaitlistPanel />)
    expect(screen.getByText('sam@example.com')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Invite sam@example.com' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Invite kim@example.com' })).toBeNull()
  })

  it('shows loading, error and empty states', () => {
    mockList.mockReturnValue(asResult({ data: undefined, isLoading: true, isError: false, refetch: vi.fn() }))
    const { rerender } = render(<WaitlistPanel />)
    expect(screen.getByText('Loading the waitlist…')).toBeInTheDocument()

    const refetch = vi.fn()
    mockList.mockReturnValue(asResult({ data: undefined, isLoading: false, isError: true, refetch }))
    rerender(<WaitlistPanel />)
    expect(screen.getByText("The waitlist couldn't load")).toBeInTheDocument()

    withEntries([])
    rerender(<WaitlistPanel />)
    expect(screen.getByText('Nobody on the waitlist yet')).toBeInTheDocument()
  })

  it('badges an entry with a removal request', () => {
    withEntries([
      entry({ removal_requested_at: '2026-12-03T10:00:00Z' }),
      entry({ id: 'w2', email: 'kim@example.com' }),
    ])
    render(<WaitlistPanel />)
    expect(screen.getAllByText(/^Removal requested /)).toHaveLength(1)
  })

  it.each([
    ['Removal requested', true],
    ['No removal request', false],
  ])('maps the "%s" filter to removal_requested=%s', async (label, expected) => {
    withEntries([entry()])
    const user = userEvent.setup()
    render(<WaitlistPanel />)
    await user.click(screen.getByLabelText('Removal filter'))
    await user.click(await screen.findByRole('menuitemradio', { name: label }))
    expect(mockList).toHaveBeenLastCalledWith(
      expect.objectContaining({ removal_requested: expected, offset: 0 }),
    )
  })

  it('leaves removal_requested unset by default', () => {
    withEntries([entry()])
    render(<WaitlistPanel />)
    expect(mockList.mock.calls[0][0]?.removal_requested).toBeUndefined()
  })

  it('requests the next page and the status filter', async () => {
    withEntries([entry()], 60)
    const user = userEvent.setup()
    render(<WaitlistPanel />)
    await user.click(screen.getByRole('button', { name: /Next/ }))
    expect(mockList).toHaveBeenLastCalledWith({ status: undefined, offset: 25, limit: 25 })

    await user.click(screen.getByLabelText('Status filter'))
    await user.click(await screen.findByRole('menuitemradio', { name: 'Invited' }))
    expect(mockList).toHaveBeenLastCalledWith({ status: 'invited', offset: 0, limit: 25 })
  })

  it('invites an entry and shows the link with a warning when the email failed', async () => {
    withEntries([entry()])
    inviteMutate.mockImplementation((_id, opts) =>
      opts.onSuccess({
        entry: entry({ status: 'invited' }),
        invite: { email: 'sam@example.com' },
        invite_url: 'https://app.example/register?invite=tok',
        email_sent: false,
      }),
    )
    const user = userEvent.setup()
    render(<WaitlistPanel />)
    await user.click(screen.getByRole('button', { name: 'Invite sam@example.com' }))
    expect(inviteMutate.mock.calls[0][0]).toBe('w1')
    expect(toast.warning).toHaveBeenCalled()
    expect(screen.getByText('https://app.example/register?invite=tok')).toBeInTheDocument()
    expect(screen.getByText(/could not be sent/)).toBeInTheDocument()
  })

  it('reports a successful send without a warning', async () => {
    withEntries([entry()])
    inviteMutate.mockImplementation((_id, opts) =>
      opts.onSuccess({ entry: entry(), invite: { email: 'sam@example.com' }, invite_url: 'u', email_sent: true }),
    )
    const user = userEvent.setup()
    render(<WaitlistPanel />)
    await user.click(screen.getByRole('button', { name: 'Invite sam@example.com' }))
    expect(toast.success).toHaveBeenCalled()
    expect(toast.warning).not.toHaveBeenCalled()
  })

  it('explains a 409 already-invited', async () => {
    withEntries([entry()])
    inviteMutate.mockImplementation((_id, opts) =>
      opts.onError(classifyResponse(409, { detail: 'x', code: 'waitlist_already_invited', invite_id: 'i' })),
    )
    const user = userEvent.setup()
    render(<WaitlistPanel />)
    await user.click(screen.getByRole('button', { name: 'Invite sam@example.com' }))
    expect(toast.error).toHaveBeenCalledWith(expect.stringMatching(/already invited/))
  })

  it('asks in an in-app dialog before deleting, and Cancel deletes nothing', async () => {
    withEntries([entry()])
    const confirm = vi.spyOn(window, 'confirm')
    const user = userEvent.setup()
    render(<WaitlistPanel />)
    await user.click(screen.getByRole('button', { name: 'Delete sam@example.com' }))
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText('Delete this waitlist entry?')).toBeInTheDocument()
    expect(deleteMutate).not.toHaveBeenCalled()
    await user.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(deleteMutate).not.toHaveBeenCalled()
    expect(confirm).not.toHaveBeenCalled()
  })

  it('deletes after confirmation', async () => {
    withEntries([entry()])
    deleteMutate.mockImplementation((_id, opts) => opts.onSuccess())
    const user = userEvent.setup()
    render(<WaitlistPanel />)
    await user.click(screen.getByRole('button', { name: 'Delete sam@example.com' }))
    const dialog = await screen.findByRole('dialog')
    await user.click(within(dialog).getByRole('button', { name: 'Delete entry' }))
    expect(deleteMutate.mock.calls[0][0]).toBe('w1')
    expect(toast.success).toHaveBeenCalled()
  })

  it('treats a 404 on delete as already gone', async () => {
    withEntries([entry()])
    deleteMutate.mockImplementation((_id, opts) => opts.onError(classifyResponse(404, { detail: 'nf' })))
    const user = userEvent.setup()
    render(<WaitlistPanel />)
    await user.click(screen.getByRole('button', { name: 'Delete sam@example.com' }))
    await user.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Delete entry' }))
    expect(toast.info).toHaveBeenCalled()
    expect(toast.error).not.toHaveBeenCalled()
  })
})
