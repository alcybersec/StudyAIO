import { useTranslation } from 'react-i18next'
import { Link } from 'react-router-dom'
import { isMfaRequiredError } from '../../api/errors'
import { ErrorState } from '../ui'

interface AdminQueryErrorProps {
  error: unknown
  title: string
  onRetry?: () => void
}

/**
 * Error block for an admin query. When the server refused because the admin
 * has no MFA enrolled, retrying cannot help, so say so and link to where MFA
 * is set up (the Two-Factor Authentication card on the Profile page).
 */
export function AdminQueryError({ error, title, onRetry }: AdminQueryErrorProps) {
  const { t } = useTranslation()

  if (!isMfaRequiredError(error)) {
    return <ErrorState compact title={title} onRetry={onRetry} />
  }

  return (
    <div
      role="alert"
      className="border border-red/30 bg-red-soft rounded-xl p-3 flex flex-col items-start gap-2"
    >
      <p className="text-sm font-medium text-text">{t('Two-factor authentication is required for admin features')}</p>
      <p className="text-xs text-text-muted">
        {t('Turn on two-factor authentication for your account, then reload this page.')}
      </p>
      <Link
        to="/profile"
        className="text-xs text-text underline underline-offset-2 hover:text-text-muted"
      >
        {t('Set up two-factor authentication')}
      </Link>
    </div>
  )
}
