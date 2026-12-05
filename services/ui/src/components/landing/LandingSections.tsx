import { useTranslation } from 'react-i18next'
import {
  BookOpenText,
  CalendarClock,
  GraduationCap,
  Layers,
  ListChecks,
  MessagesSquare,
  Network,
  Trophy,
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
    body: 'Overview, key concepts, definitions, code, formulas and takeaways, laid out the same way every week.',
  },
  {
    icon: Layers,
    title: 'Flashcards with spaced review',
    body: 'Cards are generated from your lectures and scheduled for review so the hard ones come back sooner.',
  },
  {
    icon: ListChecks,
    title: 'Quizzes',
    body: 'Check what you remember with questions drawn from the same material.',
  },
  {
    icon: MessagesSquare,
    title: 'Ask your lectures',
    body: 'Ask in plain language and get answers with page citations from your own files.',
  },
  {
    icon: Network,
    title: 'Knowledge graph',
    body: 'See how concepts connect across weeks and courses.',
  },
  {
    icon: GraduationCap,
    title: 'Study tonight',
    body: "A quick plan for tonight's study session, built from your own lectures.",
  },
  {
    icon: CalendarClock,
    title: 'Course ops',
    body: 'Deadlines and assessments pulled from your course documents, in one place.',
  },
  {
    icon: Trophy,
    title: 'Progress and achievements',
    body: 'Track your streak and milestones as you study.',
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
export function Features() {
  const { t } = useTranslation()
  return (
    <section aria-labelledby="features-heading" className="border-y border-border bg-surface-1">
      <div className="mx-auto max-w-5xl px-4 py-12 sm:px-6">
        <h2 id="features-heading" className="text-2xl font-semibold text-text">
          {t('What you get')}
        </h2>
        <p className="mt-2 text-sm text-text-muted">
          {t('StudyAIO is in closed beta, so features may change as we learn from testers.')}
        </p>
        <ul className="mt-6 grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
          {FEATURES.map(({ icon: Icon, title, body }) => (
            <li key={title} className="rounded-xl border border-border bg-surface-0 p-4">
              <Icon size={18} className="text-sage-fg" aria-hidden />
              <h3 className="mt-2 text-sm font-semibold text-text">{t(title)}</h3>
              <p className="mt-1.5 text-sm text-text-muted">{t(body)}</p>
            </li>
          ))}
        </ul>
      </div>
    </section>
  )
}
