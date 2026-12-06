import { useEffect, useRef } from 'react'
import { useTranslation } from 'react-i18next'
import { Link } from 'react-router-dom'
import { Badge, ThemeToggle } from '../components/ui'
import { WaitlistForm } from '../components/landing/WaitlistForm'
import { RemovalRequestForm } from '../components/landing/RemovalRequestForm'
import { Features, HowItWorks } from '../components/landing/LandingSections'
import { useAuth } from '../hooks/useAuth'

const CTA_BASE =
  'inline-flex min-h-11 items-center justify-center rounded-lg px-5 py-2.5 text-sm font-semibold transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-peri cursor-pointer'

/**
 * Public landing page, shown at `/` to visitors who are not signed in.
 *
 * Beta status comes from the existing public `/auth/config` (already in the
 * auth context): anything other than `registration_mode === 'open'` is the
 * closed beta, and the waitlist is for the open beta that follows it.
 */
export function LandingPage() {
  const { t } = useTranslation()
  const { authConfig } = useAuth()
  const waitlistRef = useRef<HTMLElement>(null)

  const isOpen = authConfig?.registration_mode === 'open'
  const hasInvites = authConfig?.registration_mode === 'invite' || !!authConfig?.invite_required

  useEffect(() => {
    const previous = document.title
    document.title = t('StudyAIO — turn lecture files into study materials')
    return () => {
      document.title = previous
    }
  }, [t])

  const goToWaitlist = () => {
    const el = waitlistRef.current
    if (!el) return
    const reduce = window.matchMedia('(prefers-reduced-motion: reduce)').matches
    el.scrollIntoView({ behavior: reduce ? 'auto' : 'smooth', block: 'start' })
    el.querySelector<HTMLInputElement>('input[name="email"]')?.focus({ preventScroll: true })
  }

  return (
    <div className="min-h-screen bg-surface-0 text-text">
      <header className="border-b border-border">
        <div className="mx-auto flex max-w-5xl items-center justify-between gap-3 px-4 py-3 sm:px-6">
          <span className="text-lg font-bold text-sage-fg">{t('StudyAIO')}</span>
          <nav aria-label={t('Account')} className="flex items-center gap-2">
            <ThemeToggle />
            <Link
              to="/login"
              className="inline-flex min-h-11 items-center rounded-lg px-3 text-sm font-medium text-text-muted hover:bg-surface-2 hover:text-text focus-visible:outline-2 focus-visible:outline-peri"
            >
              {t('Log in')}
            </Link>
          </nav>
        </div>
      </header>

      <main>
        <section aria-labelledby="hero-heading" className="mx-auto max-w-5xl px-4 py-12 sm:px-6 sm:py-20">
          <Badge variant={isOpen ? 'success' : 'warning'} size="md">
            {isOpen ? t('Open beta') : t('Closed beta')}
          </Badge>
          <h1 id="hero-heading" className="mt-4 max-w-3xl text-3xl font-bold tracking-tight sm:text-5xl">
            {t('Turn lecture files into study materials you can actually use')}
          </h1>
          <p className="mt-4 max-w-2xl text-base text-text-muted sm:text-lg">
            {t(
              'StudyAIO turns your raw lecture files (PDF, DOCX and PPTX) into organized, searchable, exam-ready summaries, flashcards and quizzes.',
            )}
          </p>
          {!isOpen && (
            <p className="mt-3 max-w-2xl text-sm text-text-muted">
              {t(
                'StudyAIO is currently in closed beta. Join the waitlist to hear when the open beta starts.',
              )}
            </p>
          )}
          <div className="mt-8 flex flex-col gap-3 sm:flex-row">
            {isOpen ? (
              <Link to="/register" className={`${CTA_BASE} bg-sage text-on-accent hover:bg-sage-hover`}>
                {t('Create your account')}
              </Link>
            ) : (
              <button
                type="button"
                onClick={goToWaitlist}
                className={`${CTA_BASE} bg-sage text-on-accent hover:bg-sage-hover`}
              >
                {t('Join the open-beta waitlist')}
              </button>
            )}
            <Link
              to="/login"
              className={`${CTA_BASE} border border-border bg-surface-1 text-text hover:bg-surface-2`}
            >
              {t('Log in')}
            </Link>
          </div>
          {hasInvites && (
            <p className="mt-4 text-sm text-text-muted">
              {t('Have an invite?')}{' '}
              <Link to="/register" className="font-medium text-sage-fg underline underline-offset-2">
                {t('Create your account')}
              </Link>
            </p>
          )}
        </section>

        <HowItWorks />
        <Features />

        {!isOpen && (
          <section
            id="waitlist"
            ref={waitlistRef}
            aria-labelledby="waitlist-heading"
            className="mx-auto max-w-2xl px-4 py-12 sm:px-6"
          >
            <h2 id="waitlist-heading" className="text-2xl font-semibold">
              {t('Join the open-beta waitlist')}
            </h2>
            <p className="mt-2 text-sm text-text-muted">
              {t(
                'The closed beta is invite-only. Leave your email and we will write to you when the open beta starts.',
              )}
            </p>
            <div className="mt-6 rounded-xl border border-border bg-surface-1 p-4 sm:p-6">
              <WaitlistForm />
            </div>
            <p className="mt-4 text-xs text-text-faint">
              {t(
                'The waitlist stores only what you enter here. Our server and proxy logs also record your IP address and the time of your request, to prevent abuse.',
              )}{' '}
              {t(
                'We use your details only to invite you to the open beta. To have your entry removed, use the form below.',
              )}
            </p>
            <RemovalRequestForm />
          </section>
        )}
      </main>

      <footer className="border-t border-border">
        <div className="mx-auto flex max-w-5xl flex-wrap items-center justify-between gap-3 px-4 py-6 text-sm text-text-muted sm:px-6">
          <span>{t('StudyAIO')}</span>
          <Link
            to="/login"
            className="inline-flex min-h-11 items-center font-medium hover:text-text focus-visible:outline-2 focus-visible:outline-peri"
          >
            {t('Log in')}
          </Link>
        </div>
      </footer>
    </div>
  )
}
