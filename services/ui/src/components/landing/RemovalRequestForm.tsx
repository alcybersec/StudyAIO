import { useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { Button, Input } from '../ui'
import { useRequestWaitlistRemoval } from '../../hooks/useApi'
import { WAITLIST_MAX } from '../../api/waitlist'
import { AppApiError, ValidationError } from '../../api/errors'

const EMAIL_SHAPE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/

/**
 * "Remove me from the waitlist". The server answers 202 whether or not the
 * address is listed, so the one fixed sentence below is shown for every
 * accepted request and must never vary by outcome.
 */
export function RemovalRequestForm() {
  const { t } = useTranslation()
  const removal = useRequestWaitlistRemoval()
  const [email, setEmail] = useState('')
  const [fieldError, setFieldError] = useState<string | undefined>()
  const [formError, setFormError] = useState<string | null>(null)
  const [done, setDone] = useState(false)

  const onSubmit = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault()
    const value = email.trim()
    setFormError(null)
    if (!value) return setFieldError(t('Enter your email address.'))
    if (!EMAIL_SHAPE.test(value)) return setFieldError(t('Enter a valid email address.'))
    setFieldError(undefined)

    const honeypot =
      (e.currentTarget.elements.namedItem('website') as HTMLInputElement | null)?.value ?? ''
    removal.mutate(
      { email: value, website: honeypot },
      {
        onSuccess: () => setDone(true),
        onError: (err) => {
          if (err instanceof ValidationError) {
            setFieldError(t('Enter a valid email address.'))
            setFormError(t('Please check the highlighted fields and try again.'))
          } else if (err instanceof AppApiError && err.status === 429) {
            setFormError(t("We're getting a lot of requests right now. Please try again later."))
          } else if (err instanceof AppApiError && err.status === 503) {
            setFormError(t('The waitlist is briefly unavailable. Please try again in a few seconds.'))
          } else {
            setFormError(t("We couldn't reach the server. Check your connection and try again."))
          }
        },
      },
    )
  }

  return (
    <div className="mt-8 border-t border-border pt-6">
      <h3 className="text-sm font-semibold text-text">{t('Remove me from the waitlist')}</h3>
      <p className="mt-1 text-xs text-text-muted">
        {t('Enter the address you signed up with and we will remove it.')}
      </p>
      {done ? (
        <p role="status" className="mt-3 text-sm text-sage-fg">
          {t('If that address is on the waitlist, it will be removed.')}
        </p>
      ) : (
        <form onSubmit={onSubmit} noValidate className="mt-3 space-y-3" aria-label={t('Remove me from the waitlist')}>
          <Input
            id="removal-email"
            name="email"
            type="email"
            autoComplete="email"
            required
            maxLength={WAITLIST_MAX.email}
            label={t('Email (required)')}
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            error={fieldError}
            className="[&_input]:min-h-11"
          />
          <div aria-hidden="true" className="absolute -left-[9999px] h-0 w-0 overflow-hidden">
            <label htmlFor="removal-website">{t('Website')}</label>
            <input id="removal-website" name="website" type="text" tabIndex={-1} autoComplete="off" defaultValue="" />
          </div>
          <div aria-live="polite" className={formError ? '' : 'sr-only'}>
            {formError && (
              <p role="alert" className="rounded-lg border border-red bg-red-soft p-3 text-sm text-red-fg">
                {formError}
              </p>
            )}
          </div>
          <Button type="submit" variant="secondary" className="min-h-11" loading={removal.isPending}>
            {removal.isPending ? t('Sending…') : t('Request removal')}
          </Button>
        </form>
      )}
    </div>
  )
}
