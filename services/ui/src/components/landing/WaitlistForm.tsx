import { useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { CheckCircle2 } from 'lucide-react'
import { Button, Input } from '../ui'
import { useJoinWaitlist } from '../../hooks/useApi'
import { WAITLIST_MAX } from '../../api/waitlist'
import { AppApiError, RateLimitError, ValidationError } from '../../api/errors'

type FieldKey = 'email' | 'name' | 'institution' | 'field_of_study'

// Deliberately loose: the server owns the real check. This only catches the
// obvious slip before a round trip.
const EMAIL_SHAPE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/

/**
 * The one message the form shows for an accepted submission.
 *
 * The server answers 202 `{status: "received"}` for a new address, a duplicate
 * and a honeypot hit alike, so that nobody can probe who is listed. The page
 * must not undo that by saying anything that differs between them.
 */
function SuccessNotice() {
  const { t } = useTranslation()
  return (
    <div
      role="status"
      className="flex items-start gap-3 rounded-xl border border-sage bg-sage-soft p-4 text-sage-fg"
    >
      <CheckCircle2 size={20} className="mt-0.5 shrink-0" aria-hidden />
      <div>
        <p className="text-sm font-semibold">{t("You're on the list")}</p>
        <p className="mt-1 text-sm">
          {t("We'll email you when the open beta starts. You don't need to do anything else.")}
        </p>
      </div>
    </div>
  )
}

/** Map a failed submission to one sentence a visitor can act on. */
function submitErrorMessage(err: unknown, t: (key: string) => string): string {
  if (err instanceof RateLimitError || (err instanceof AppApiError && err.status === 429)) {
    return t("We're getting a lot of requests right now. Please try again later.")
  }
  if (err instanceof AppApiError && err.status === 503) {
    return t('The waitlist is briefly unavailable. Please try again in a few seconds.')
  }
  if (err instanceof ValidationError) {
    return t('Please check the highlighted fields and try again.')
  }
  return t("We couldn't reach the server. Check your connection and try again.")
}

/** Open-beta waitlist signup: email required, three optional profile fields. */
export function WaitlistForm() {
  const { t } = useTranslation()
  const join = useJoinWaitlist()

  const [values, setValues] = useState<Record<FieldKey, string>>({
    email: '',
    name: '',
    institution: '',
    field_of_study: '',
  })
  // The honeypot lives in the DOM, not in state: nothing here may ever write to it.
  const [errors, setErrors] = useState<Partial<Record<FieldKey, string>>>({})
  const [formError, setFormError] = useState<string | null>(null)
  const [done, setDone] = useState(false)

  const set = (key: FieldKey) => (e: React.ChangeEvent<HTMLInputElement>) =>
    setValues((v) => ({ ...v, [key]: e.target.value }))


  const onSubmit = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault()
    const next: Partial<Record<FieldKey, string>> = {}
    const email = values.email.trim()
    if (!email) next.email = t('Enter your email address.')
    else if (!EMAIL_SHAPE.test(email)) next.email = t('Enter a valid email address.')
    setErrors(next)
    setFormError(null)
    if (Object.keys(next).length > 0) return

    const form = e.currentTarget
    const honeypot = (form.elements.namedItem('website') as HTMLInputElement | null)?.value ?? ''

    join.mutate(
      {
        email,
        name: values.name.trim() || null,
        institution: values.institution.trim() || null,
        field_of_study: values.field_of_study.trim() || null,
        website: honeypot,
      },
      {
        onSuccess: () => setDone(true),
        onError: (err) => {
          if (err instanceof ValidationError) {
            const fromServer: Partial<Record<FieldKey, string>> = {}
            for (const key of Object.keys(err.fields)) {
              if (key === 'email') fromServer.email = t('Enter a valid email address.')
              else if (key === 'name' || key === 'institution' || key === 'field_of_study') {
                fromServer[key] = t('That is too long.')
              }
            }
            setErrors(fromServer)
          }
          setFormError(submitErrorMessage(err, t))
        },
      },
    )
  }

  if (done) return <SuccessNotice />

  return (
    <form onSubmit={onSubmit} noValidate className="space-y-4" aria-label={t('Open-beta waitlist')}>
      <Input
        id="waitlist-email"
        name="email"
        type="email"
        autoComplete="email"
        required
        maxLength={WAITLIST_MAX.email}
        label={t('Email (required)')}
        value={values.email}
        onChange={set('email')}
        error={errors.email}
        className="[&_input]:min-h-11"
      />
      <div className="grid gap-4 sm:grid-cols-2">
        <Input
          id="waitlist-name"
          name="name"
          autoComplete="name"
          label={t('Name (optional)')}
          maxLength={WAITLIST_MAX.name}
          value={values.name}
          onChange={set('name')}
          error={errors.name}
          className="[&_input]:min-h-11"
        />
        <Input
          id="waitlist-institution"
          name="institution"
          label={t('Institution (optional)')}
          maxLength={WAITLIST_MAX.institution}
          value={values.institution}
          onChange={set('institution')}
          error={errors.institution}
          className="[&_input]:min-h-11"
        />
      </div>
      <Input
        id="waitlist-field"
        name="field_of_study"
        label={t('Field of study (optional)')}
        maxLength={WAITLIST_MAX.field_of_study}
        value={values.field_of_study}
        onChange={set('field_of_study')}
        error={errors.field_of_study}
        className="[&_input]:min-h-11"
      />

      {/* Honeypot: invisible to people and to assistive tech, skipped by Tab,
          never autofilled. Anything in it means a bot; the server still
          answers 202, so a bot learns nothing. */}
      <div aria-hidden="true" className="absolute -left-[9999px] h-0 w-0 overflow-hidden">
        <label htmlFor="waitlist-website">{t('Website')}</label>
        <input
          id="waitlist-website"
          name="website"
          type="text"
          tabIndex={-1}
          autoComplete="off"
          defaultValue=""
        />
      </div>

      <div aria-live="polite" className={formError ? '' : 'sr-only'}>
        {formError && (
          <p role="alert" className="rounded-lg border border-red bg-red-soft p-3 text-sm text-red-fg">
            {formError}
          </p>
        )}
      </div>

      <Button type="submit" size="lg" className="min-h-11 w-full sm:w-auto" loading={join.isPending}>
        {join.isPending ? t('Joining…') : t('Join the waitlist')}
      </Button>
    </form>
  )
}
