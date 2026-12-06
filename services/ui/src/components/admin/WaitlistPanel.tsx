import { useState } from 'react'
import i18n from '../../i18n'
import { useTranslation } from 'react-i18next'
import { ChevronLeft, ChevronRight, Send, Trash2 } from 'lucide-react'
import { toast } from 'sonner'
import {
  Badge,
  Button,
  EmptyState,
  ErrorState,
  Select,
  Table,
  TBody,
  TCell,
  THead,
  TRow,
} from '../ui'
import {
  useAdminWaitlist,
  useDeleteWaitlistEntry,
  useInviteWaitlistEntry,
} from '../../hooks/useApi'
import { AppApiError } from '../../api/errors'
import { ConfirmAction } from './ConfirmAction'
import { InviteLinkNotice } from './InviteLinkNotice'
import type { WaitlistEntry, WaitlistInviteResult } from '../../types'

const PAGE_SIZE = 25

/** Open-beta waitlist: who asked to be invited, and the invite / delete actions. */
export function WaitlistPanel() {
  const { t } = useTranslation()

  const [status, setStatus] = useState<'all' | 'waiting' | 'invited'>('all')
  const [removal, setRemoval] = useState<'any' | 'requested' | 'none'>('any')
  const [page, setPage] = useState(0)
  const [pendingDelete, setPendingDelete] = useState<WaitlistEntry | null>(null)
  // The raw invite link exists only in this response; keep it on screen.
  const [lastInvite, setLastInvite] = useState<WaitlistInviteResult | null>(null)

  const { data, isLoading, isError, refetch } = useAdminWaitlist({
    status: status === 'all' ? undefined : status,
    removal_requested: removal === 'any' ? undefined : removal === 'requested',
    offset: page * PAGE_SIZE,
    limit: PAGE_SIZE,
  })
  const invite = useInviteWaitlistEntry()
  const remove = useDeleteWaitlistEntry()

  const totalPages = data ? Math.ceil(data.total / PAGE_SIZE) : 0

  const onInvite = (entry: WaitlistEntry) =>
    invite.mutate(entry.id, {
      onSuccess: (result) => {
        setLastInvite(result)
        if (!result.email_sent) {
          toast.warning(i18n.t('Invite created, but the email could not be sent. Copy the link below.'))
        } else {
          toast.success(i18n.t('Invite sent to {{email}}', { email: entry.email }))
        }
      },
      onError: (err) => {
        if (err instanceof AppApiError && err.code === 'waitlist_already_invited') {
          toast.error(i18n.t('This person was already invited. Use Resend in the invite codes list.'))
        } else {
          toast.error(i18n.t("Couldn't invite this person"))
        }
      },
    })

  const confirmDelete = () => {
    if (!pendingDelete) return
    remove.mutate(pendingDelete.id, {
      onSuccess: () => {
        toast.success(i18n.t('Waitlist entry deleted'))
        setPendingDelete(null)
      },
      onError: (err) => {
        // Gone already (a second admin, or a double click): the goal is met.
        if (err instanceof AppApiError && err.status === 404) {
          toast.info(i18n.t('That entry was already gone'))
          setPendingDelete(null)
        } else {
          toast.error(i18n.t("Couldn't delete this entry"))
        }
      },
    })
  }

  return (
    <div className="bg-surface-1 rounded-xl border border-border">
      <div className="flex flex-wrap items-end gap-3 p-4 border-b border-border">
        <h2 className="text-sm font-semibold text-text">{t('Open-beta waitlist')}</h2>
        {data && (
          <span className="text-[11px] text-text-faint">{t('{{count}} total', { count: data.total })}</span>
        )}
        <Select
          className="ml-auto w-40"
          label={t('Status filter')}
          options={[
            { value: 'all', label: t('All statuses') },
            { value: 'waiting', label: t('Waiting') },
            { value: 'invited', label: t('Invited') },
          ]}
          value={status}
          onValueChange={(v) => {
            setStatus(v as typeof status)
            setPage(0)
          }}
        />
        <Select
          className="w-44"
          label={t('Removal filter')}
          options={[
            { value: 'any', label: t('Any removal state') },
            { value: 'requested', label: t('Removal requested') },
            { value: 'none', label: t('No removal request') },
          ]}
          value={removal}
          onValueChange={(v) => {
            setRemoval(v as typeof removal)
            setPage(0)
          }}
        />
      </div>

      {lastInvite && (
        <div className="px-4 pt-3">
          <InviteLinkNotice result={lastInvite} />
        </div>
      )}

      {isLoading && !data ? (
        <p role="status" className="p-4 text-xs text-text-muted">
          {t('Loading the waitlist…')}
        </p>
      ) : isError && !data ? (
        <div className="p-4">
          <ErrorState compact title={t("The waitlist couldn't load")} onRetry={() => void refetch()} />
        </div>
      ) : data && data.entries.length > 0 ? (
        <div className="px-4 pb-3">
          <Table>
            <THead>
              <TCell header>{t('Email')}</TCell>
              <TCell header>{t('Name')}</TCell>
              <TCell header>{t('Institution')}</TCell>
              <TCell header>{t('Field of study')}</TCell>
              <TCell header>{t('Joined')}</TCell>
              <TCell header>{t('Status')}</TCell>
              <TCell header />
            </THead>
            <TBody>
              {data.entries.map((entry) => (
                <TRow key={entry.id}>
                  <TCell>{entry.email}</TCell>
                  <TCell>{entry.name ?? '—'}</TCell>
                  <TCell>{entry.institution ?? '—'}</TCell>
                  <TCell>{entry.field_of_study ?? '—'}</TCell>
                  <TCell>
                    <span className="text-xs text-text-faint">
                      {new Date(entry.created_at).toLocaleDateString()}
                    </span>
                  </TCell>
                  <TCell>
                    <Badge variant={entry.status === 'invited' ? 'success' : 'default'}>
                      {entry.status === 'invited' ? t('Invited') : t('Waiting')}
                    </Badge>
                    {entry.removal_requested_at && (
                      <div className="mt-1">
                        <Badge variant="warning">
                          {t('Removal requested {{date}}', {
                            date: new Date(entry.removal_requested_at).toLocaleDateString(),
                          })}
                        </Badge>
                      </div>
                    )}
                  </TCell>
                  <TCell>
                    <div className="flex items-center gap-1">
                      {entry.status === 'waiting' && (
                        <Button
                          variant="ghost"
                          size="sm"
                          disabled={invite.isPending}
                          aria-label={t('Invite {{email}}', { email: entry.email })}
                          onClick={() => onInvite(entry)}
                        >
                          <Send size={12} aria-hidden />
                          {t('Invite')}
                        </Button>
                      )}
                      <Button
                        variant="ghost"
                        size="sm"
                        aria-label={t('Delete {{email}}', { email: entry.email })}
                        onClick={() => setPendingDelete(entry)}
                      >
                        <Trash2 size={12} aria-hidden />
                        {t('Delete')}
                      </Button>
                    </div>
                  </TCell>
                </TRow>
              ))}
            </TBody>
          </Table>
          {totalPages > 1 && (
            <div className="flex items-center justify-between pt-3">
              <span className="text-xs text-text-faint">
                {t('Page {{page}} of {{pages}}', { page: page + 1, pages: totalPages })}
              </span>
              <div className="flex items-center gap-2">
                <Button variant="secondary" size="sm" onClick={() => setPage(page - 1)} disabled={page === 0}>
                  <ChevronLeft size={13} aria-hidden /> {t('Prev')}
                </Button>
                <Button
                  variant="secondary"
                  size="sm"
                  onClick={() => setPage(page + 1)}
                  disabled={page + 1 >= totalPages}
                >
                  {t('Next')} <ChevronRight size={13} aria-hidden />
                </Button>
              </div>
            </div>
          )}
        </div>
      ) : (
        <EmptyState
          compact
          title={t('Nobody on the waitlist yet')}
          description={t('Sign-ups from the landing page appear here.')}
        />
      )}

      <ConfirmAction
        open={pendingDelete !== null}
        onOpenChange={(open) => {
          if (!open) setPendingDelete(null)
        }}
        title={t('Delete this waitlist entry?')}
        consequences={[
          t('Removes {{email}} from the waitlist for good.', { email: pendingDelete?.email ?? '' }),
          t('Use this to meet a request to be removed.'),
        ]}
        confirmLabel={t('Delete entry')}
        onConfirm={confirmDelete}
        pending={remove.isPending}
      />
    </div>
  )
}
