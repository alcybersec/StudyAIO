import { forwardRef, useImperativeHandle, useRef } from 'react'
import { useTranslation } from 'react-i18next'
import { ChevronDown } from 'lucide-react'
import { RemovalRequestForm } from './RemovalRequestForm'

/** Imperative handle so the footer link can open the disclosure from outside. */
export interface RemovalDisclosureHandle {
  open: () => void
}

/**
 * The removal form, folded away: leaving the list is rarer than joining it,
 * so it should not compete with signup. Opening it (here or from the footer)
 * reveals the form and moves focus to its email field.
 */
export const RemovalDisclosure = forwardRef<RemovalDisclosureHandle>(function RemovalDisclosure(
  _props,
  ref,
) {
  const { t } = useTranslation()
  const detailsRef = useRef<HTMLDetailsElement>(null)

  useImperativeHandle(ref, () => ({
    open() {
      const el = detailsRef.current
      if (!el) return
      el.open = true
      const reduce = window.matchMedia('(prefers-reduced-motion: reduce)').matches
      el.scrollIntoView({ behavior: reduce ? 'auto' : 'smooth', block: 'center' })
      el.querySelector<HTMLInputElement>('input[name="email"]')?.focus({ preventScroll: true })
    },
  }))

  return (
    <details ref={detailsRef} id="remove" className="group mt-3">
      <summary className="inline-flex min-h-11 cursor-pointer list-none items-center gap-1.5 text-xs font-medium text-text-muted underline underline-offset-2 hover:text-text focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-peri [&::-webkit-details-marker]:hidden">
        {t('Remove me from the waitlist')}
        <ChevronDown size={14} className="transition-transform group-open:rotate-180" aria-hidden />
      </summary>
      <div className="mt-2 rounded-xl border border-border bg-surface-1 p-4">
        <RemovalRequestForm />
      </div>
    </details>
  )
})
