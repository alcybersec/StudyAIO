import { useTranslation } from 'react-i18next'
import { Badge } from '../ui'
import {
  BookOpenText,
  GraduationCap,
  Layers,
  ListChecks,
  MessagesSquare,
  Network,
  ChevronDown,
  type LucideIcon,
} from 'lucide-react'

//: Keys, not display text — translated at the render site below.
const STEPS: { title: string; body: string }[] = [
  {
    title: 'Upload your lectures',
    body: 'Drop in PDF, DOCX or PPTX files. Nothing to rename or sort by hand.',
  },
  {
    title: 'It sorts them by course and week',
    body: 'StudyAIO works out which course and week each file belongs to, and asks you when it is not sure.',
  },
  {
    title: 'Get summaries, flashcards and quizzes',
    body: 'Each week gets a summary in the same structure, plus flashcards and quiz questions.',
  },
  {
    title: 'Ask questions about your own lectures',
    body: 'Search and ask across everything you uploaded. Answers point back to the pages they came from.',
  },
]

const FEATURES: { icon: LucideIcon; title: string; body: string }[] = [
  {
    icon: BookOpenText,
    title: 'Weekly summaries',
    body: 'The same clear structure every week.',
  },
  {
    icon: Layers,
    title: 'Flashcards with spaced review',
    body: 'Hard cards come back sooner.',
  },
  {
    icon: ListChecks,
    title: 'Quizzes',
    body: 'Questions drawn from the same material.',
  },
  {
    icon: MessagesSquare,
    title: 'Ask your lectures',
    body: 'Answers with page citations from your own files.',
  },
  {
    icon: Network,
    title: 'Knowledge graph',
    body: 'See how concepts connect across weeks.',
  },
  {
    icon: GraduationCap,
    title: 'Study tonight',
    body: "A quick plan for tonight's session.",
  },
]

//: Keys, not display text. `closed` answers only make sense during the closed beta.
const FAQ: { title: string; body: string; closed?: boolean }[] = [
  {
    title: 'What does closed beta mean?',
    body: 'StudyAIO is invite-only for now, and features may change as we learn from testers.',
    closed: true,
  },
  {
    title: 'How do I get in?',
    body: 'Join the waitlist. Invites go out in batches, and we will email you when yours is ready.',
    closed: true,
  },
  {
    title: 'What files work?',
    body: 'PDF, DOCX and PPTX lecture files.',
  },
  {
    title: 'Who can see my files?',
    body: 'Only your account. Your uploads and study materials are kept separate from every other user.',
  },
  {
    title: 'When does the open beta start?',
    body: 'There is no date yet. Join the waitlist and we will email you when it starts.',
    closed: true,
  },
]

/** The four-step journey from raw files to study materials. */
export function HowItWorks() {
  const { t } = useTranslation()
  return (
    <section aria-labelledby="how-heading" className="mx-auto max-w-5xl px-4 py-12 sm:px-6">
      <h2 id="how-heading" className="text-2xl font-semibold text-text">
        {t('How it works')}
      </h2>
      <ol className="mt-6 grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        {STEPS.map((step, i) => (
          <li key={step.title} className="rounded-xl border border-border bg-surface-1 p-4">
            <span className="font-mono text-xs text-sage-fg" aria-hidden>
              {String(i + 1).padStart(2, '0')}
            </span>
            <h3 className="mt-1 text-sm font-semibold text-text">{t(step.title)}</h3>
            <p className="mt-1.5 text-sm text-text-muted">{t(step.body)}</p>
          </li>
        ))}
      </ol>
    </section>
  )
}

/** What the app does today. Closed beta, so the list is a snapshot, not a promise. */
export function Features({ closedBeta }: { closedBeta: boolean }) {
  const { t } = useTranslation()
  return (
    <section aria-labelledby="features-heading" className="border-y border-border bg-surface-1">
      <div className="mx-auto max-w-5xl px-4 py-12 sm:px-6">
        <h2 id="features-heading" className="text-2xl font-semibold text-text">
          {t('What you get')}
        </h2>
        {closedBeta && (
          <p className="mt-2 text-sm text-text-muted">
            {t('StudyAIO is in closed beta, so features may change as we learn from testers.')}
          </p>
        )}
        <ul className="mt-6 grid grid-cols-1 gap-3 min-[420px]:grid-cols-2 lg:grid-cols-3 lg:gap-4">
          {FEATURES.map(({ icon: Icon, title, body }) => (
            <li
              key={title}
              className="flex items-start gap-3 rounded-xl border border-border bg-surface-0 p-4"
            >
              <span className="mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-sage-soft text-sage-fg">
                <Icon size={16} aria-hidden />
              </span>
              <div>
                <h3 className="text-sm font-semibold text-text">{t(title)}</h3>
                <p className="mt-0.5 text-sm text-text-muted">{t(body)}</p>
              </div>
            </li>
          ))}
        </ul>
      </div>
    </section>
  )
}

/** Short answers, each one true of the product today. Native disclosure: keyboard and screen-reader friendly. */
export function Faq({ closedBeta }: { closedBeta: boolean }) {
  const { t } = useTranslation()
  const items = FAQ.filter((item) => closedBeta || !item.closed)
  return (
    <section aria-labelledby="faq-heading" className="mx-auto max-w-3xl px-4 py-12 sm:px-6">
      <h2 id="faq-heading" className="text-2xl font-semibold text-text">
        {t('Questions')}
      </h2>
      <div className="mt-6 divide-y divide-border rounded-xl border border-border bg-surface-1">
        {items.map(({ title, body }) => (
          <details key={title} className="group">
            <summary className="flex min-h-11 cursor-pointer list-none items-center justify-between gap-3 rounded-xl px-4 py-3 text-sm font-medium text-text hover:bg-surface-2 focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-peri [&::-webkit-details-marker]:hidden">
              {t(title)}
              <ChevronDown
                size={16}
                className="shrink-0 text-text-muted transition-transform group-open:rotate-180"
                aria-hidden
              />
            </summary>
            <p className="px-4 pb-4 text-sm text-text-muted">{t(body)}</p>
          </details>
        ))}
      </div>
    </section>
  )
}

/**
 * A static, invented sample of what a weekly summary and a flashcard look
 * like. Purely presentational: hidden from assistive tech and never built from
 * real user content.
 */
export function ProductPreview() {
  const { t } = useTranslation()
  return (
    <div aria-hidden="true" className="relative mx-auto w-full max-w-md select-none">
      <div className="rounded-2xl border border-border bg-surface-1 p-5 shadow-lg">
        <div className="flex items-center justify-between gap-2">
          <Badge variant="info">{t('Example')}</Badge>
          <span className="text-xs text-text-faint">{t('Week 3')}</span>
        </div>
        <p className="mt-3 text-base font-semibold text-text">
          {t('Operating Systems — Week 3: Scheduling')}
        </p>
        <p className="mt-4 text-xs font-semibold uppercase tracking-wide text-sage-fg">
          {t('Key Concepts')}
        </p>
        <ul className="mt-2 space-y-1.5 text-sm text-text-muted">
          <li className="flex gap-2">
            <span className="text-sage-fg">&#8226;</span>
            {t('First-come, first-served runs processes in arrival order.')}
          </li>
          <li className="flex gap-2">
            <span className="text-sage-fg">&#8226;</span>
            {t('Round robin gives each process a fixed time slice.')}
          </li>
          <li className="flex gap-2">
            <span className="text-sage-fg">&#8226;</span>
            {t('Shortest job first minimises average waiting time.')}
          </li>
        </ul>
        <div className="mt-4 flex gap-1.5">
          <span className="rounded-md bg-surface-2 px-2 py-0.5 text-xs text-text-muted">
            {t('Definitions')}
          </span>
          <span className="rounded-md bg-surface-2 px-2 py-0.5 text-xs text-text-muted">
            {t('Key Takeaways')}
          </span>
        </div>
      </div>
      <div className="-mt-4 ml-8 rounded-2xl border border-sage bg-sage-soft p-4 shadow-md">
        <span className="text-xs font-medium text-sage-fg">{t('Flashcard')}</span>
        <p className="mt-1 text-sm font-medium text-text">
          {t('What problem does round robin scheduling avoid?')}
        </p>
        <p className="mt-2 text-sm text-text-muted">
          {t('One long process keeping the CPU while others wait.')}
        </p>
      </div>
    </div>
  )
}
