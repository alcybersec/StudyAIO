export interface Course {
  id: string
  code: string
  name: string | null
  term: string | null
  created_at: string
  updated_at: string
}

export interface CourseListItem extends Course {
  weeks_covered: number
  total_artifacts: number
  last_updated: string | null
}

export interface WeekSummaryRow {
  week: number
  titles: string[]
  artifact_count: number
  summary_status: string
  summary_id: string | null
  flashcard_count: number
  quiz_count: number
}

export interface CourseDetail {
  course: Course
  weeks: WeekSummaryRow[]
}

export interface Artifact {
  id: string
  course_id: string | null
  week: number | null
  title: string | null
  original_filename: string
  file_type: string
  sha256: string
  file_size_bytes: number
  status: string
  created_at: string
}

export interface SummaryData {
  id: string
  course_id: string
  week: number
  content_md: string
  version: number
  source_artifacts: string[] | null
  created_at: string
  updated_at: string
}

export interface ReviewItem {
  id: string
  review_type: string
  entity_type: string
  entity_id: string
  payload_json: Record<string, unknown>
  suggested_values: Record<string, unknown>
  status: string
  resolution_json: Record<string, unknown> | null
  created_at: string
  resolved_at: string | null
}

export interface ActivityItem {
  pipeline_run_id: string
  artifact_id: string
  filename: string | null
  stage: string
  status: string
  started_at: string | null
  completed_at: string | null
  duration_ms: number | null
}

export interface CourseDueCount {
  course_code: string
  due_count: number
}

export interface DashboardStudyStats {
  total: number
  due_today: number
  mastered: number
  learning: number
  new: number
  per_course: CourseDueCount[]
}

export interface DashboardData {
  pending_review_count: number
  recent_activity: ActivityItem[]
  courses: CourseListItem[]
  study_stats: DashboardStudyStats | null
  active_exams: DashboardExamSummary[]
  streak: StreakInfo | null
  upcoming_deadlines: UpcomingDeadline[]
  gamification: DashboardGamificationSummary | null
}

export interface UploadResult {
  artifact_id: string
  filename: string
  status: string
  pipeline_task_id: string | null
}

export interface PipelineEvent {
  artifact_id: string
  stage: string
  status: string
  message: string | null
  /** Client-side receipt stamp (ms epoch), added by usePipelineEvents for stage timings. */
  receivedAt?: number
}

export interface ReclassifyResponse {
  artifact_id: string
  course_code: string
  week: number
  summaries_enqueued: number
}

export interface RetryResponse {
  artifact_id: string
  status: string
  retrying_from_stage: string
}

export interface PipelineRun {
  id: string
  artifact_id: string
  stage: string
  status: string
  error_message: string | null
  started_at: string
  completed_at: string | null
  duration_ms: number | null
}

export interface WeekDetail {
  course: Course
  week: number
  summary: SummaryData | null
  artifacts: Artifact[]
}

export interface QARequest {
  question: string
  course_code?: string
  week?: number
  top_k?: number
}

export interface Citation {
  ref: number
  chunk_id: string
  text_snippet: string
  course_code: string | null
  /** Null when the chunk has no week (e.g. a course document). */
  week: number | null
  /** Null when the source has no page concept. */
  page_ref: number | null
  artifact_id: string | null
}

export interface QAResponse {
  answer: string
  citations: Citation[]
  chunks_searched: number
}

/**
 * Settings as the API returns them. Credentials are write-only: the server
 * sends `*_configured` booleans and never a value, for any account.
 */
export interface Settings {
  claude_code_path: string
  claude_model: string
  agent_backend: string
  /** False when this server cannot run the Claude Code CLI backend (M34-S2-SEC-006). */
  claude_code_available: boolean
  /** Why it is unavailable; server-written, shown as-is. Null when available. */
  claude_code_unavailable_reason: string | null
  anthropic_api_key_configured: boolean
  claude_cli_credentials_configured: boolean
  openai_api_key_configured: boolean
  zai_api_key_configured: boolean
  openai_model: string
  zai_model: string
  zai_base_url: string
  ollama_base_url: string
  ollama_model: string
  classification_confidence_threshold: number
  flashcard_count_per_week: number
  quiz_question_count_per_week: number
  chunk_size_tokens: number
  chunk_overlap_tokens: number
  /** Interface language as a BCP-47 short tag. */
  language: string
  /** Whether `language` also applies to AI-generated study material. */
  content_language: boolean
  /** IANA zone defining the user's calendar day; "UTC" until set. */
  timezone: string
  dashboard_layout: Record<string, unknown> | null
  /** Appear on other users' leaderboard. Opt-in; false by default. */
  leaderboard_opt_in: boolean
}

/** Credentials travel one way only — up. Empty means "leave unchanged". */
export interface SettingsSecretsUpdate {
  anthropic_api_key?: string
  claude_cli_credentials?: string
  openai_api_key?: string
  zai_api_key?: string
  /** Names of credentials to delete; the only way to remove a stored one. */
  clear_secrets?: string[]
}

export interface TestAIResponse {
  status: string
  backend: string
  message: string
}

export type SettingsUpdate = Partial<Settings> & SettingsSecretsUpdate

export interface Flashcard {
  id: string
  course_id: string
  week: number
  front: string
  back: string
  tags: string[]
  source_artifact_id: string
  source_page_ref: number
  generation_version: number
  /** `targeted` for practice generated from the student's own weak spots (ADR 0007). */
  origin?: ItemOrigin
  created_at: string
}

export interface QuizQuestion {
  id: string
  course_id: string
  week: number
  question_type: 'multiple_choice' | 'short_answer'
  question: string
  options_json: string[] | null
  correct_answer: string
  explanation: string
  source_artifact_id: string
  source_page_ref: number
  generation_version: number
  origin?: ItemOrigin
  created_at: string
}

export interface FlashcardCreate {
  course_code: string
  week: number
  front: string
  back: string
  tags?: string[]
}

export interface FlashcardPatch {
  front?: string
  back?: string
  tags?: string[]
}

export interface QuizQuestionCreate {
  course_code: string
  week: number
  question_type: 'multiple_choice' | 'short_answer'
  question: string
  options?: string[]
  correct_answer: string
  explanation?: string
}

export interface QuizQuestionPatch {
  question?: string
  options?: string[]
  correct_answer?: string
  explanation?: string
}

/** Optional explicit placement for an upload; both fields or neither. */
export interface UploadPlacement {
  course_code: string
  week: number
}

export type ItemOrigin = 'pipeline' | 'targeted' | 'user'

// ── Exams ───────────────────────────────────────────────────────

export interface Exam {
  id: string
  course_id: string
  title: string
  exam_date: string
  weeks_scope: number[]
  target_mastery_pct: number
  status: string
  created_at: string
  updated_at: string
}

export interface ExamProgress {
  exam_id: string
  title: string
  course_id: string
  exam_date: string
  status: string
  days_remaining: number
  mastery_pct: number
  target_mastery_pct: number
  quiz_accuracy: number
  quiz_total: number
  quiz_correct: number
  flashcard_total: number
  flashcard_mastered: number
  weak_weeks: number[]
  session_count: number
  weeks_scope: number[]
}

export interface WeakTopic {
  week: number
  quiz_accuracy: number | null
  quiz_attempts: number
  avg_ease: number | null
  reasons: string[]
  weakness_score: number
}

export interface DailyPlan {
  date: string
  days_until_exam: number
  priority: string
  card_target: number
  quiz_target: number
  focus_weeks: number[]
}

export interface StreakInfo {
  current_streak: number
  longest_streak: number
  last_study_date: string | null
}

export interface QuizAttemptRequest {
  quiz_question_id: string
  selected_answer: string
  is_correct: boolean
  exam_id?: string
  time_spent_ms?: number
}

export interface DashboardExamSummary {
  exam_id: string
  title: string
  course_id: string
  course_code: string
  exam_date: string
  days_remaining: number
  mastery_pct: number
  target_mastery_pct: number
}

export interface StudyHistoryDay {
  date: string
  cards_reviewed: number
  quiz_answered: number
  quiz_correct: number
  duration_seconds: number
  session_count: number
}

// ── Timed Study ─────────────────────────────────────────────────

export interface TimedPlanRequest {
  minutes: number
  course_code?: string
  exam_id?: string
}

export interface TimedSessionPlan {
  total_minutes: number
  card_ids: string[]
  quiz_ids: string[]
  estimated_card_minutes: number
  estimated_quiz_minutes: number
  course_code: string | null
  exam_id: string | null
}

// ── Batch Upload ────────────────────────────────────────────────

export interface BatchUploadFileResult {
  filename: string
  status: 'processing' | 'duplicate' | 'error'
  artifact_id: string | null
  error: string | null
}

export interface BatchUploadResponse {
  total: number
  succeeded: number
  duplicates: number
  failed: number
  results: BatchUploadFileResult[]
}

// ── Study / SRS ──────────────────────────────────────────────────

export interface StudyStats {
  total: number
  due_today: number
  mastered: number
  learning: number
  new: number
}

// ── CourseOps ──────────────────────────────────────────────────

export interface CourseDocument {
  id: string
  course_id: string
  assessment_id?: string | null
  document_type: string
  title: string | null
  original_filename: string
  file_type: string
  sha256: string
  file_size_bytes: number
  status: string
  created_at: string
  updated_at: string
}

export interface Assessment {
  id: string
  course_id: string
  source_document_id: string | null
  title: string
  assessment_type: string
  weight_pct: number | null
  description: string | null
  weeks_relevant: number[] | null
  created_at: string
  updated_at: string
}

export interface Deadline {
  id: string
  course_id: string
  assessment_id: string | null
  source_document_id: string | null
  title: string
  due_date: string
  deadline_type: string
  description: string | null
  is_confirmed: boolean
  created_at: string
  updated_at: string
}

export interface DeadlineUpdate {
  title?: string
  due_date?: string
  deadline_type?: string
  description?: string
  is_confirmed?: boolean
}

export interface DeadlineCreate {
  title: string
  due_date: string
  deadline_type?: string
  description?: string | null
}

export interface AssessmentCreate {
  title: string
  assessment_type?: string
  weight_pct?: number | null
  description?: string | null
  weeks_relevant?: number[] | null
}

export type AssessmentUpdate = Partial<AssessmentCreate>

export interface UpcomingDeadline {
  id: string
  title: string
  due_date: string
  deadline_type: string
  course_code: string
  is_confirmed: boolean
}

// ── Auth ──────────────────────────────────────────────────────────

export interface AuthConfig {
  self_hosted: boolean
  registration_enabled: boolean
  oauth_providers: string[]
  demo_enabled: boolean
  registration_mode: 'open' | 'invite' | 'closed'
  invite_required: boolean
}

export interface AuthUser {
  id: string
  email: string
  username: string
  role: string
  tier: string
  is_active: boolean
  email_verified: boolean
  mfa_enabled: boolean
  avatar_url: string | null
  last_login_at: string | null
  created_at: string
  /** False for OAuth-only accounts, which have no password to re-enter. */
  has_password: boolean
  /** True until the user accepts the AI-processing disclosure (api.ai-consent v1). */
  ai_consent_required?: boolean
  /** Current disclosure wording version, when the server reports it. */
  ai_consent_version?: number
  /**
   * Set only on a sign-in that spent an MFA backup code, and absent on every
   * other response — it is not account state to poll. 0 is a real value, so
   * test against null/undefined rather than truthiness or the last remaining
   * code reports nothing.
   */
  backup_codes_remaining?: number | null
}

export interface LoginRequest {
  email: string
  password: string
  totp_code?: string
  /**
   * An MFA backup code, submitted *instead of* `totp_code` by a user who has
   * lost their authenticator. Consumed on use. Sent as typed: the server
   * normalises dashes, case and the Crockford-base32 letter folds
   * (I/L -> 1, O -> 0), so the client must not pre-chew it.
   */
  backup_code?: string
}

/**
 * Second factor for an OAuth sign-in the callback stopped to challenge.
 * The first factor was the provider, proved by the pending-MFA cookie rather
 * than by anything in this body — so there is no password field here.
 */
export interface OAuthMFARequest {
  totp_code?: string
  backup_code?: string
}

export interface RegisterRequest {
  email: string
  username: string
  password: string
  /** Required only when the server reports invite_required. */
  invite_code?: string
}

export interface AccountDeleteRequest {
  password?: string
  confirm_username?: string
}

export interface AccountDeletedResponse {
  detail: string
  rows_deleted: number
}

export interface UserDataExport {
  exported_at: string
  user_id: string
  tables: Record<string, Record<string, unknown>[]>
}

export interface ChangePasswordRequest {
  old_password: string
  new_password: string
}

/** Returned by actions that revoke every session, the caller's included. */
export interface SessionEndedResponse {
  detail: string
  session_ended: boolean
}

export interface ForgotPasswordRequest {
  email: string
}

export interface ResetPasswordRequest {
  token: string
  new_password: string
}

export interface VerifyEmailRequest {
  token: string
}

export interface UpdateProfileRequest {
  username?: string
  avatar_url?: string
}

export interface MFASetupResponse {
  secret: string
  qr_code_base64: string
  provisioning_uri: string
}

export interface MFAVerifyRequest {
  totp_code: string
  secret: string
}

export interface MFAVerifyResponse {
  detail: string
  backup_codes: string[]
}

export interface ReviewRequest {
  flashcard_id: string
  quality: number
}

export interface ReviewResponse {
  id: string
  flashcard_id: string
  ease_factor: number
  interval_days: number
  repetition_count: number
  next_review_at: string
  last_reviewed_at: string | null
}

// ── Chat ──────────────────────────────────────────────────────

export interface ChatSession {
  id: string
  title: string
  course_id: string | null
  message_count: number
  created_at: string
  updated_at: string
}

/** Server-suggested follow-up rendered under an assistant message. */
export interface ChatAction {
  type: 'open_quiz_builder'
  course_code: string | null
  course_id: string | null
  week: number | null
}

export interface ChatMessage {
  id: string
  session_id: string
  role: 'user' | 'assistant'
  content: string
  citations_json: Record<string, unknown>[] | null
  action?: ChatAction | null
  created_at: string
}

export interface CreateSessionRequest {
  title?: string
  course_code?: string
}

export interface SendMessageRequest {
  content: string
  course_code?: string | null
  week?: number | null
}

/** Per-message RAG scope (chips on the Ask composer). */
export interface MessageScope {
  courseCode?: string | null
  week?: number | null
}

export interface SendMessageResponse {
  user_message: ChatMessage
  assistant_message: ChatMessage
}

// ── Gamification ──────────────────────────────────────────────

export interface XPEvent {
  id: string
  event_type: string
  xp_amount: number
  created_at: string
}

export interface XPSummary {
  total_xp: number
  level: number
  progress_pct: number
  current_threshold: number
  next_threshold: number | null
  recent_events: XPEvent[]
}

export interface Achievement {
  id: string
  code: string
  title: string
  description: string
  icon: string
  category: string
  xp_reward: number
  earned: boolean
  earned_at: string | null
}

export interface AchievementsList {
  total: number
  earned: number
  achievements: Achievement[]
}

export interface DailyChallengeData {
  challenge_id: string
  challenge_date: string
  challenge_type: string
  target: number
  description: string
  xp_reward: number
  progress: number
  completed: boolean
  completed_at: string | null
}

export interface LeaderboardEntry {
  user_id: string
  username: string
  total_xp: number
  level: number
  rank: number
}

export interface Leaderboard {
  entries: LeaderboardEntry[]
}

export interface UnnotifiedAchievement {
  user_achievement_id: string
  code: string
  title: string
  description: string
  icon: string
  xp_reward: number
  earned_at: string
}

export interface DashboardGamificationSummary {
  total_xp: number
  level: number
  progress_pct: number
  next_threshold: number | null
  daily_challenge_description: string | null
  daily_challenge_progress: number
  daily_challenge_target: number
  daily_challenge_completed: boolean
  unnotified_achievement_count: number
}

// ── Knowledge Graph / Concepts ──────────────────────────────────

export interface ConceptNode {
  id: string
  name: string
  description: string
  category: string
  mention_count: number
  source_weeks: number[]
  course_id: string
  created_at: string | null
}

export interface ConceptEdge {
  id: string
  source: string
  target: string
  relation_type: string
  confidence: number
}

export interface ConceptGraph {
  nodes: ConceptNode[]
  edges: ConceptEdge[]
}

export interface ConceptRelationItem {
  id: string
  concept_id: string
  concept_name: string
  relation_type: string
  confidence: number
}

export interface ConceptDetail {
  id: string
  name: string
  description: string
  category: string
  mention_count: number
  source_artifact_ids: string[]
  source_weeks: number[]
  course_id: string
  outgoing_relations: ConceptRelationItem[]
  incoming_relations: ConceptRelationItem[]
  created_at: string | null
  updated_at: string | null
}

export interface SimilarConcept {
  id: string
  name: string
  description: string
  category: string
  course_id: string
  similarity: number
}

export interface ConceptExtractionResult {
  artifact_id: string
  concept_count: number
  relation_count: number
}

// ── Billing ──────────────────────────────────────────────────

export interface Subscription {
  plan: string
  status: string
  current_period_start: string | null
  current_period_end: string | null
  cancel_at_period_end: boolean
}

export interface UsageSummary {
  ai_calls_today: number
  ai_calls_limit: number | null
  uploads_this_month: number
  uploads_limit: number | null
  courses_count: number
  courses_limit: number | null
}

export interface BillingOverview {
  subscription: Subscription
  usage: UsageSummary
}

export interface CheckoutRequest {
  success_url: string
  cancel_url: string
}

export interface CheckoutResponse {
  checkout_url: string
}

export interface PortalResponse {
  portal_url: string
}

export interface QuotaError {
  detail: string
  resource: string
  limit: number
  period: string
}

// ── Analytics ──────────────────────────────────────────────────

export interface AnalyticsOverview {
  total_study_hours: number
  total_cards_reviewed: number
  total_sessions: number
  mastery_pct: number
  total_flashcards: number
  mastered_flashcards: number
  active_courses: number
}

export interface HeatmapDay {
  date: string
  minutes: number
  cards: number
  sessions: number
}

export interface RetentionPoint {
  interval_bucket: number
  retention_pct: number
  card_count: number
}

export interface MasteryWeek {
  course_code: string
  week: number
  total: number
  mastered: number
  learning: number
  new: number
  mastery_pct: number
}

// Notification types
export interface NotificationPreferenceItem {
  channel: string
  event_type: string
  enabled: boolean
}

export interface NotificationPreferencesResponse {
  preferences: NotificationPreferenceItem[]
}

export interface TelegramLinkResponse {
  link_token: string
  bot_username: string
  deep_link: string
}

export interface TelegramStatusResponse {
  linked: boolean
  username: string | null
  verified: boolean
}

export interface TestNotificationResponse {
  success: boolean
  channel: string
  message: string
}

// ── Admin ──────────────────────────────────────────────────────

/**
 * Where invited testers stop, derived from data the app already records.
 *
 * Admins are excluded by default — on an instance with a handful of testers the
 * operator's own account moves every percentage. `excluded_admins` and
 * `excluded_demo` are returned so these steps reconcile against
 * `SystemMetrics.total_users`, which counts everybody.
 */
/** What a reporter says a piece of feedback is. */
export type FeedbackKind = 'bug' | 'idea' | 'confusing'

/** Triage state; `new` until somebody looks at it. */
export type FeedbackStatus = 'new' | 'triaged' | 'closed'

export interface Feedback {
  id: string
  kind: FeedbackKind
  message: string
  /** The route the reporter was on, so a report can be reproduced. */
  route: string | null
  /** Commit SHA of their build, so a fixed bug reads differently to a live one. */
  app_version: string | null
  status: FeedbackStatus
  created_at: string | null
  /** Admin listings only; absent on the reporter's own acknowledgement. */
  user_email?: string | null
}

export interface FeedbackRequest {
  kind: FeedbackKind
  message: string
  route?: string | null
  app_version?: string | null
}

export interface FeedbackList {
  items: Feedback[]
  total: number
  offset: number
  limit: number
  /** Per-status totals, so the admin UI can badge unread without a second call. */
  counts: Record<FeedbackStatus, number>
}

export interface BetaFunnel {
  invites_issued: number
  invites_redeemed: number
  registered: number
  verified: number
  uploaded: number
  processed: number
  returned: number
  active_7d: number
  /** Registered and never uploaded. The most actionable number here. */
  stalled_after_registering: number
  excluded_admins: number
  excluded_demo: number
  include_admins: boolean
}

export interface AdminUser {
  id: string
  email: string
  username: string | null
  role: string
  tier: string
  is_active: boolean
  /** Whether TOTP is configured. Never the secret or the backup codes. */
  mfa_enabled: boolean
  created_at: string | null
  last_login_at: string | null
}

/**
 * A PATCH result, which knows something a list row cannot.
 *
 * `sessions_revoked` is the server's answer rather than our guess. The toast
 * used to be derived from the change we *asked for*, which is accurate only
 * while our copy of the row is fresh — a stale row made it overstate what
 * happened.
 */
export interface AdminUserUpdated extends AdminUser {
  sessions_revoked: boolean
}

export interface AdminUserList {
  users: AdminUser[]
  total: number
  offset: number
  limit: number
}

export interface AdminUserUpdate {
  role?: string
  tier?: string
  is_active?: boolean
  /**
   * Repointing the login address. Destructive: the server revokes the user's
   * sessions, unlinks every OAuth identity, voids unused magic links and clears
   * `email_verified`. Only ever sent from `ChangeEmailDialog`, which states all
   * of that first — never from an inline control that commits on change.
   */
  email?: string
}

export interface SystemMetrics {
  total_users: number
  total_artifacts: number
  total_courses: number
  pipeline_runs_24h: number
  total_storage_bytes: number
  total_storage_mb: number
}

// ── Admin User Detail ─────────────────────────────────────────

export interface AdminUserProfile {
  id: string
  email: string
  username: string | null
  role: string
  tier: string
  is_active: boolean
  email_verified: boolean
  mfa_enabled: boolean
  /**
   * Providers linked to this account, e.g. `['google']`.
   *
   * `[]` means nothing is linked — the change-email dialog can drop its unlink
   * warning entirely. `null` means the lookup failed and the answer is unknown,
   * which is deliberately distinct: treating that as `[]` would promise that a
   * destructive action breaks no links, on no evidence.
   */
  oauth_providers: string[] | null
  avatar_url: string | null
  last_login_at: string | null
  created_at: string | null
}

export interface AdminSubscriptionSection {
  plan: string
  status: string
  current_period_start: string | null
  current_period_end: string | null
  cancel_at_period_end: boolean
}

export interface AdminStorageSection {
  total_bytes: number
  total_mb: number
  total_files: number
  status_breakdown: Record<string, number>
}

export interface AdminUsagePeriod {
  ai_calls: number
  tokens_input: number
  tokens_output: number
  uploads: number
}

export interface AdminUsageSection {
  today: AdminUsagePeriod
  last_30_days: AdminUsagePeriod
}

export interface AdminPipelineStage {
  stage: string
  total: number
  success: number
  failed: number
}

export interface AdminPipelineFailure {
  stage: string
  error_message: string | null
  started_at: string | null
}

export interface AdminPipelineSection {
  total_runs: number
  success_count: number
  failed_count: number
  avg_duration_ms: number
  stages: AdminPipelineStage[]
  recent_failures: AdminPipelineFailure[]
}

export interface AdminStudySection {
  total_sessions: number
  cards_reviewed: number
  quiz_questions_answered: number
  quiz_correct: number
  quiz_accuracy_pct: number
  total_study_hours: number
}

export interface AdminCourseBreakdown {
  code: string
  name: string | null
  artifact_count: number
}

export interface AdminContentSection {
  courses_count: number
  artifacts_count: number
  exams_count: number
  per_course: AdminCourseBreakdown[]
}

export interface AdminGamificationSection {
  total_xp: number
  level: number
  achievements_count: number
}

export interface AdminChatSection {
  total_sessions: number
  total_messages: number
  total_tokens: number
}

export interface AdminUserDetail {
  profile: AdminUserProfile
  subscription: AdminSubscriptionSection | null
  storage: AdminStorageSection | null
  usage: AdminUsageSection | null
  pipeline: AdminPipelineSection | null
  study: AdminStudySection | null
  content: AdminContentSection | null
  gamification: AdminGamificationSection | null
  chat: AdminChatSection | null
}

// ── Calendar Sync ──────────────────────────────────────────────

export interface CalendarSyncInfo {
  id: string
  google_calendar_id: string
  sync_direction: string
  last_synced_at: string | null
  event_count: number
}

export interface CalendarSyncStatusResponse {
  calendars: CalendarSyncInfo[]
}

export interface CalendarConnectResponse {
  sync_id: string
  calendar_id: string
}

export interface CalendarSyncResult {
  pushed: number
  pulled: number
}

export interface ExamReadinessData {
  exam_id: string
  title: string
  readiness_score: number
  mastery_score: number
  quiz_score: number
  consistency_score: number
  days_remaining: number
  weak_weeks: number[]
  flashcard_total: number
  flashcard_mastered: number
  quiz_total: number
  quiz_correct: number
  study_days_last_week: number
}

// ── Readiness drill-down (GET /api/exams/{id}/readiness) ───────

export interface ReadinessTopic {
  topic: string
  week: number
  accuracy: number | null
  weight: number
  card_count: number
}

export interface ReadinessDetail {
  exam_id: string
  title: string
  overall: number
  topics: ReadinessTopic[]
}

// ── Weekly study plan ───────────────────────────────────────────

export interface StudyPlanItem {
  course_code: string
  kind: 'cards' | 'quiz' | 'mock'
  target: number
  done: number
}

export interface StudyPlanDay {
  /** ISO date (YYYY-MM-DD). */
  day: string
  items: StudyPlanItem[]
}

export interface WeekPlan {
  days: StudyPlanDay[]
}

// ── Course management (E7) ─────────────────────────────────────

export interface CourseUpdatePayload {
  new_code?: string
  name?: string
}

export interface CourseArchiveResult {
  code: string
  archived: boolean
}

export interface CourseDeleteResult {
  code: string
  deleted: boolean
  counts: Record<string, number>
}

/** What to do with a week summarized in both the source and target course. */
export type MergeConflictPolicy = 'regenerate' | 'keep_target' | 'keep_source'

export interface CourseMergeResult {
  moved_summaries: number
  conflict_weeks: number[]
  /** Echo of the policy the server applied. */
  conflict_resolution: MergeConflictPolicy
  /** Weeks being re-summarized in the background; only ever non-empty for 'regenerate'. */
  regenerated_weeks: number[]
}

// ── Global search (E1) ─────────────────────────────────────────────

export type GlobalSearchKind = 'course' | 'course_week' | 'flashcard' | 'chat_session'

export interface GlobalSearchResult {
  kind: GlobalSearchKind | string
  title: string
  snippet: string
  href_meta: Record<string, string | number>
}

export interface GlobalSearchResponse {
  query: string
  results: GlobalSearchResult[]
}

// ── Notification inbox (E2) ────────────────────────────────────────

export type InboxNotificationKind = 'pipeline' | 'review' | 'achievement' | 'deadline'

export interface InboxNotification {
  id: string
  kind: InboxNotificationKind | string
  title: string
  body: string | null
  href: string | null
  read_at: string | null
  created_at: string
}

export interface UnreadCountResponse {
  count: number
}

export interface MarkReadResponse {
  updated: number
}

// ── Quick capture (E4) ─────────────────────────────────────────────

export interface CaptureRequest {
  text?: string
  url?: string
  title?: string
}

// ── Admin: invite codes ───────────────────────────────────────────

export interface InviteCode {
  id: string
  code: string
  note: string | null
  /** Set only for email invites; null for shared codes. */
  email: string | null
  /** When the invite email actually went out. Null means it was never sent. */
  sent_at: string | null
  /** When it was first redeemed. */
  accepted_at: string | null
  max_uses: number
  used_count: number
  uses_remaining: number
  is_redeemable: boolean
  expires_at: string | null
  revoked_at: string | null
  created_at: string
}

export interface InviteSendRequest {
  email: string
  expires_in_days?: number | null
  note?: string | null
}

/**
 * The link is returned whether or not the email was delivered, so a broken
 * SMTP config never blocks onboarding — the admin can pass it on by hand.
 */
export interface InviteResendRequest {
  expires_in_days?: number | null
}

export interface InviteSendResult {
  invite: InviteCode
  invite_url: string
  email_sent: boolean
}

export interface InviteCodeList {
  invites: InviteCode[]
  total: number
}

export interface InviteCreateRequest {
  max_uses?: number
  expires_in_days?: number | null
  note?: string
}

// ── Admin: user provisioning ──────────────────────────────────────

export interface AdminUserCreateRequest {
  email: string
  username: string
  role?: string
  tier?: string
}

export interface AdminUserCreated {
  user: AdminUser
  /** Single-use set-password link; always returned so it can be relayed. */
  setup_url: string
  email_sent: boolean
}

export interface AdminUserLink {
  detail: string
  url: string
  email_sent: boolean
}

export interface AdminUserDeleted {
  detail: string
  rows_deleted: number
}

export interface AdminMfaCleared {
  detail: string
  /** False means MFA was already off and nothing changed — report that honestly. */
  mfa_was_enabled: boolean
}

// ── AI consent (api.ai-consent v1) ──────────────────────────────

export interface ConsentResponse {
  ai_consent_required: boolean
  ai_consent_version: number
}

// ── AI feedback (api.ai_feedback v1) ────────────────────────────

export type AIFeedbackTargetType = 'summary' | 'answer' | 'flashcard' | 'quiz_question' | 'chat_message'
export type AIFeedbackReason = 'inaccurate' | 'not_in_my_lectures' | 'unclear' | 'wrong_format' | 'other'

export interface AIFeedbackVote {
  target_type: AIFeedbackTargetType
  target_id: string
  rating: 1 | -1
  reason: AIFeedbackReason | null
  comment: string | null
  course_id?: string | null
  updated_at?: string
}

export interface AIFeedbackPut {
  target_type: AIFeedbackTargetType
  target_id: string
  rating: 1 | -1
  reason?: AIFeedbackReason
  comment?: string
}

export interface AIFeedbackSummary {
  total: number
  /** Votes per target type, split by direction (AdminAIFeedbackResponse). */
  by_target_type: Record<string, { up: number; down: number }>
  by_reason: Record<string, number>
  by_rating: Record<string, number>
  recent_negative: {
    target_type: string
    reason: string | null
    comment: string | null
    course_id: string | null
    created_at: string
  }[]
}

// ── Usage events (services.usage v1) ────────────────────────────

export interface RetentionCohort {
  week_start: string
  signups: number
  d1: number | null
  d7: number | null
  d30: number | null
}

export interface RetentionFeatureWeek {
  week_start: string
  event: string
  active_users: number
}

export interface RetentionReadout {
  cohorts: RetentionCohort[]
  features: RetentionFeatureWeek[]
}

// ── Weak-spot engine (api.weak-spots v1, ADR 0007) ──────────────

/** `shaky` is the ADR 0007 name of the middle band; `ok` is accepted as its alias. */
export type WeakSpotStatus = 'unknown' | 'weak' | 'shaky' | 'ok' | 'solid'

export interface WeakSpotEvidence {
  quiz_attempts: number
  quiz_accuracy: number | null
  cards_reviewed: number
  avg_ease: number | null
  lapsed_cards: number
  overdue_cards: number
}

export interface WeakSpotWeek {
  week: number
  status: WeakSpotStatus
  weakness: number | null
  confidence: number
  urgency: number
  priority: number
  evidence: WeakSpotEvidence
  next_exam: { exam_id: string; days_to_exam: number } | null
}

export interface WeakSpotCourse {
  course_id: string
  course_code: string
  weeks: WeakSpotWeek[]
}

export interface WeakSpotsResponse {
  local_date: string
  courses: WeakSpotCourse[]
}

export interface DiagnosticResponse {
  course_id: string
  week: number
  question_ids: string[]
  needs_generation: boolean
}

export type TargetedKind = 'quiz' | 'flashcards'
export type TargetedStatus = 'queued' | 'running' | 'completed' | 'failed'

export interface TargetedGeneration {
  id: string
  course_id: string
  week: number
  kind: TargetedKind
  status: TargetedStatus
  requested_count: number
  created_count: number
  dropped_duplicate_count: number
  dropped_uncited_count: number
  item_ids: string[]
  /** In the contract's prose ("only error_code") but not its field list, so optional. */
  error_code?: string | null
  created_at: string
  completed_at: string | null
}

export interface TonightItem {
  item_type: 'card' | 'quiz'
  item_id: string
  course_id: string
  course_code: string
  week: number
  reason: 'diagnostic' | 'missed' | 'review' | 'new' | 'targeted'
  minutes: number
  done: boolean
}

export interface TonightFocus {
  course_id: string
  course_code: string
  week: number
  status: WeakSpotStatus
  weakness: number | null
  priority: number
  days_to_exam: number | null
}

export interface TonightPlan {
  plan_date: string
  minutes: number
  version: number
  algorithm_version: number
  built_at: string
  total_minutes: number
  done_count: number
  items: TonightItem[]
  focus: TonightFocus[]
  diagnostic: { course_id: string; course_code: string; week: number } | null
}

// ── Onboarding (api.onboarding v1) ──

export type OnboardingPhase = 'new' | 'processing' | 'has_summary' | 'done'
export type OnboardingStepStatus = 'done' | 'active' | 'locked'
export type OnboardingChecklist = 'auto' | 'dismissed' | 'pinned'

export interface OnboardingStatus {
  phase: OnboardingPhase
  steps: { upload: OnboardingStepStatus; summary: OnboardingStepStatus; check_in: OnboardingStepStatus }
  summary_target: { course_id: string; course_code: string; week: number } | null
  checklist: OnboardingChecklist
  visible: boolean
}

// ── Open-beta waitlist (api.waitlist v1) ──────────────────────────

export interface WaitlistJoinRequest {
  email: string
  name?: string | null
  institution?: string | null
  field_of_study?: string | null
  /** Honeypot. Rendered hidden; a person never fills it. */
  website?: string | null
}

export interface WaitlistEntry {
  id: string
  email: string
  name: string | null
  institution: string | null
  field_of_study: string | null
  status: 'waiting' | 'invited'
  invite_id: string | null
  invited_at: string | null
  invite_accepted_at: string | null
  removal_requested_at: string | null
  created_at: string
}

export interface WaitlistList {
  entries: WaitlistEntry[]
  total: number
  offset: number
  limit: number
}

export interface WaitlistInviteResult {
  entry: WaitlistEntry
  invite: InviteCode
  invite_url: string
  email_sent: boolean
}
