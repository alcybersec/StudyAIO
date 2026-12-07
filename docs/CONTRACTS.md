# Contracts

Every interface crossing a role boundary is recorded here **before** it is implemented: shape,
version, and what changed.

## Current

### agents.AgentAdapter v2

The single interface every AI call in StudyAIO goes through (floor 3, `docs/strategy.md` §6).
Provider: `ai` — `services/app/app/agents/base.py` (the ABC and its data types) and
`services/app/app/agents/factory.py` (`get_agent`, the only sanctioned way to obtain an instance).
Recorded as-built on 2026-10-04: v1 is the interface that already shipped with M1–M30, not a new
design. Decided in [ADR 0002](adr/0002-module-boundaries.md).

v2 (2026-10-15, additive): `generate_flashcards` and `generate_quiz` gain a trailing
`focus: GenerationFocus | None = None` keyword and the `GenerationFocus` data type is added, for
targeted generation ([ADR 0007](adr/0007-weak-spot-engine.md) Decision 5,
`pipeline.targeted_generation v1`). Every v1 caller is unaffected: `focus` defaults to `None`, and
`None` selects the same template and produces the same output as v1.

The block below is the contract. `services/app/tests/contracts/test_agent_adapter_contract.py`
parses it and compares it, signature by signature and field by field, against the source — so
changing either side without the other fails the suite. A change to anything in it is a version
bump here first.

```python
class AgentAdapter(ABC):
    # Abstract: every backend implements all seven.
    @abstractmethod
    async def classify_lecture(
        self, text_preview: str, filename: str, known_courses: list[str]
    ) -> ClassificationResult: ...

    @abstractmethod
    async def generate_summary(
        self, extraction: ExtractionData, existing_summary: str | None
    ) -> SummaryResult: ...

    @abstractmethod
    async def generate_flashcards(
        self,
        summary: str,
        extraction: ExtractionData,
        count: int,
        focus: GenerationFocus | None = None,
    ) -> list[FlashcardData]: ...

    @abstractmethod
    async def generate_quiz(
        self,
        summary: str,
        extraction: ExtractionData,
        count: int,
        focus: GenerationFocus | None = None,
    ) -> list[QuizQuestionData]: ...

    @abstractmethod
    async def answer_question(self, question: str, context_chunks: list[dict]) -> AnswerResult: ...

    @abstractmethod
    async def extract_course_ops(
        self, document_text: str, course_code: str, document_type: str
    ) -> CourseOpsResult: ...

    @abstractmethod
    async def extract_concepts(
        self, text: str, existing_concepts: list[str] | None = None
    ) -> ConceptExtractionResult: ...

    # Concrete: async generator; the default yields answer_question()'s answer whole.
    async def stream_answer(
        self, question: str, context_chunks: list[dict]
    ) -> AsyncIterator[str]: ...

    # Metering: consumers read `usage` after a call, then `reset_usage()`.
    @property
    def usage(self) -> "TokenUsage": ...

    def reset_usage(self) -> None: ...

    # Output language: set by get_agent; applied by content methods only.
    @property
    def output_language(self) -> str | None: ...

    def set_output_language(self, language: str | None) -> None: ...

    def language_directive(self) -> str: ...

    def with_language(self, prompt: str) -> str: ...


def get_agent(
    user_settings: dict[str, Any] | None = None,
    output_language: str | None = None,
) -> AgentAdapter: ...


@dataclass
class ClassificationResult:
    course_code: str
    week: int
    title: str
    confidence: float
    reasoning: str = ""


@dataclass
class SummaryResult:
    content_md: str
    embedded_images: list[str] = field(default_factory=list)


@dataclass
class FlashcardData:
    front: str
    back: str
    tags: list[str] = field(default_factory=list)
    source_page_ref: int = 1


@dataclass
class QuizQuestionData:
    question_type: str
    question: str
    options: list[str] | None = None
    correct_answer: str = ""
    explanation: str = ""
    source_page_ref: int = 1


@dataclass
class GenerationFocus:
    topics: list[str]
    missed_questions: list[str] = field(default_factory=list)
    avoid: list[str] = field(default_factory=list)
    page_refs: list[int] = field(default_factory=list)


@dataclass
class AnswerResult:
    answer: str
    citations: list[dict] = field(default_factory=list)


@dataclass
class ExtractionData:
    pages: list[dict]
    metadata: dict


@dataclass
class CourseOpsAssessment:
    title: str
    assessment_type: str
    weight_pct: float | None = None
    description: str = ""
    weeks_relevant: list[int] = field(default_factory=list)


@dataclass
class CourseOpsDeadline:
    title: str
    due_date: str
    deadline_type: str
    description: str = ""


@dataclass
class CourseOpsResult:
    assessments: list[CourseOpsAssessment] = field(default_factory=list)
    deadlines: list[CourseOpsDeadline] = field(default_factory=list)
    course_info: dict = field(default_factory=dict)
    confidence: float = 0.0


@dataclass
class ConceptData:
    name: str
    description: str
    category: str = "general"


@dataclass
class ConceptRelationData:
    source: str
    target: str
    relation_type: str = "related_to"
    confidence: float = 0.8


@dataclass
class ConceptExtractionResult:
    concepts: list[ConceptData] = field(default_factory=list)
    relations: list[ConceptRelationData] = field(default_factory=list)


@dataclass
class TokenUsage:
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
```

**Semantics the signatures do not carry**

- `get_agent` raises `ProviderCredentialError` when `user_settings` names a provider but holds no
  credential for it. It never falls back to the instance credential (issue #30).
- `classify_lecture`, `extract_course_ops` and `extract_concepts` return records the app parses, so
  they never apply the output-language directive. The four content methods do.
- Every override keeps the base signature exactly: same parameter names, order, annotations and
  defaults. Consumers call with keyword arguments (`text=`, `existing_concepts=`, …).
- `focus=None` is v1 behaviour exactly. A non-`None` focus selects the targeted template
  (`generate_targeted_quiz.txt` / `generate_targeted_flashcards.txt`); every backend honours it.
- `refreshed_credentials` is **not** part of v2. Only `ClaudeCodeAdapter` sets it, and consumers
  read it with `hasattr`. Promoting it to the ABC is a v3 change.

**Backends** — each one a concrete subclass, selected by `agent_backend`:

| `agent_backend` | Class | Module |
|---|---|---|
| `claude_code` | `ClaudeCodeAdapter` | `services/app/app/agents/claude_code.py` |
| `anthropic_api` | `AnthropicAPIAdapter` | `services/app/app/agents/anthropic_api.py` |
| `openai` | `OpenAIAdapter` | `services/app/app/agents/openai_adapter.py` |
| `zai` | `ZaiAdapter` | `services/app/app/agents/zai_adapter.py` |
| `ollama` | `OllamaAdapter` | `services/app/app/agents/ollama_adapter.py` |

Consumers: `ai`, `backend`. Every module outside `app/agents/` that imports this contract's
types or `get_agent`, or duck-types an adapter, is listed below. The contract test re-derives the
import-based part of this list from the source and fails on any module missing from it.

| Module | Owner | Uses |
|---|---|---|
| `services/app/app/pipeline/classify.py` | `ai` | `get_agent`, `classify_lecture`, `usage` |
| `services/app/app/pipeline/summarize.py` | `ai` | `get_agent`, `generate_summary`, `usage` |
| `services/app/app/pipeline/assets.py` | `ai` | `get_agent`, `generate_flashcards`, `generate_quiz`, `usage` |
| `services/app/app/pipeline/courseops_task.py` | `ai` | `get_agent`, `extract_course_ops`, `usage` |
| `services/app/app/pipeline/targeted_task.py` | `ai` | `get_agent`, `generate_flashcards`, `generate_quiz`, `GenerationFocus`, `ExtractionData`, `usage` |
| `services/app/app/services/concept_service.py` | `backend` | `get_agent`, `extract_concepts`, `ConceptExtractionResult` |
| `services/app/app/services/chat_service.py` | `backend` | `get_agent`, `answer_question`, `stream_answer` |
| `services/app/app/services/asset_service.py` | `backend` | `FlashcardData`, `QuizQuestionData` |
| `services/app/app/services/courseops_service.py` | `backend` | `CourseOpsResult` |
| `services/app/app/services/summary_service.py` | `backend` | `ExtractionData` |
| `services/app/app/services/billing_service.py` | `backend` | `usage`, `reset_usage` (duck-typed, no import) |
| `services/app/app/api/qa.py` | `backend` | `get_agent`, `answer_question` |
| `services/app/app/api/settings.py` | `backend` | `get_agent`, `classify_lecture` |

Indirect consumers, reaching the adapter through a service above:
`services/app/app/api/chat.py` (via `chat_service`), `services/app/app/api/concepts.py` and
`services/app/app/pipeline/concepts_task.py` (via `concept_service`).

**Floor 3.** Resolved by [ADR 0003](adr/0003-floor3-request-time-ai-calls.md) (Accepted
2026-10-04): every AI call goes through this contract via `get_agent`, and `get_agent` is called
only in `app/pipeline/**` and at five request-time call sites the ADR enumerates —
`api/qa.py` `ask_question`, `api/settings.py` `test_ai_connection`, `services/chat_service.py`
`send_message` and `stream_message`, and `services/concept_service.py`
`extract_and_save_concepts`. A new request-time call site amends that ADR; it is not a change to
this contract.

### core.clock v1

The only module that reads the host clock (ruling R-023). Provider: `backend` —
`services/app/app/core/clock.py`. Consumers: every layer (it is in `core`, ADR 0002); first users
are `app/services/**`, `app/api/**` and `app/pipeline/**`. Decided in
[ADR 0006](adr/0006-clock-policy.md), whose single `python` block **is** the contract: five
functions, `utc_now() -> datetime`, `utc_today() -> date`, `user_now(tz: str | None) -> datetime`,
`user_today(tz: str | None) -> date`, `valid_timezone(tz: str) -> bool`. `None` or an invalid zone
means UTC; results are aware. Not duplicated here, so there is one copy to keep in step.
`services/app/tests/contracts/test_clock_contract.py` compares that block with the source and bans
`date.today()`, `datetime.today()`, `datetime.utcnow()` and naive `datetime.now()` everywhere else
under `app/`. A new public member is a version bump here and an amendment of ADR 0006 first.

### api.ai-consent v1

AI-processing disclosure and consent (SEC-08, GL#38). Provider: `backend` —
`services/app/app/services/consent_service.py`, `app/api/deps.py` (`require_ai_consent`),
`app/api/auth.py`. Consumers: `frontend` (disclosure dialog), `safety` (floor 2 pin), `qa`.

- Storage: `users.ai_processing_consent_at` (timestamptz) and `users.ai_processing_consent_version`
  (smallint), both NULL until consented. Current wording version: `AI_CONSENT_VERSION` (int, default 1).
- `POST /api/auth/consent` (caller required). Optional body `{"version": int}`: a value other than
  the current version is refused 409 so a stale page cannot consent to wording it did not show.
  Records now and the current version. Response `{"ai_consent_required": false, "ai_consent_version": n}`.
- `GET /api/auth/me` (and every `UserProfileResponse`) gains `ai_consent_required: bool`: true when
  the timestamp or version is NULL, or the version is below the current one, and
  `ai_consent_version: int`, the CURRENT required disclosure version (`AI_CONSENT_VERSION`, not the
  user's stored one), so a client can echo it to `POST /api/auth/consent` on every path. The raw
  record is not exposed.
- Gate: every route that spends AI or enqueues AI pipeline work for the caller declares
  `dependencies=[Depends(require_ai_consent)]` and refuses **403** with body
  `{"detail": ..., "code": "ai_consent_required", "consent_version": n}` before any quota check, spend or
  enqueue. Routes: `POST /api/settings/test-ai`, `/api/chat/sessions/{id}/messages` and `.../messages/stream`,
  `/api/qa/ask`, `/api/concepts/extract/{id}`, `/api/uploads`, `/api/uploads/batch`,
  `/api/uploads/capture`, `/api/uploads/{id}/retry`, `/api/artifacts/{id}/reclassify`,
  `/api/review-items/{id}/resolve`, `/api/courses/{code}/merge`, `/api/courseops/documents`.
- Single-user mode: the operator is treated as consented (`ai_consent_required` is always false).
- Logging: no log line carries an email address. Call sites log `user_id`; the structlog processor
  `app.core.logging.redact_emails` and the stdlib `EmailRedactingFilter` redact any address-shaped
  value as defence in depth.

### api.ai_feedback v1

Per-item thumbs up/down on AI output (M33-S1-BACKEND-015, GL#36). Provider: `backend` —
`services/app/app/api/ai_feedback.py`, `services/app/app/services/ai_feedback_service.py`. Consumer:
`frontend`. Storage: `ai_feedback` (`AIFeedback`), unique on `(user_id, target_type, target_id)`;
the database enforces none of the value rules, the service does. Distinct from the app-bug
`POST /api/feedback`.

| Endpoint | Body / query | Result |
|---|---|---|
| `PUT /api/feedback` | `{target_type, target_id, rating, reason?, comment?}` | `200` `{target_type, target_id, rating, reason, comment, course_id, updated_at}`; replaces the caller's earlier vote |
| `DELETE /api/feedback/{target_type}/{target_id}` | none | `204`; removes the caller's own vote, `404` when there is none |
| `GET /api/feedback/mine` | `target_type`, repeated `target_ids` (max 100) | `200` `{items: [vote]}` — only the caller's votes |
| `GET /api/admin/ai-feedback` (admin) | `days` (1-365, default 30) | `200` `{total, by_target_type, by_reason, by_rating, recent_negative: [{target_type, reason, comment, course_id, created_at}]}` — no user ids or emails |

Rules: `target_type` in `AI_FEEDBACK_TARGET_TYPES`; `rating` is `1` or `-1`; `reason` in
`AI_FEEDBACK_REASONS` and only with `-1`; `comment` at most 1000 characters. A target that does not
exist **and** one owned by someone else both return `404` (no existence probe), resolved through the
owner-scoped getters (floor 1). `course_id` is inferred from the target, never taken from the
client. The admin route lives at `/admin/ai-feedback` because `/admin/feedback` is the app-bug
inbox. `answer` resolves to an assistant `chat_message`. Account deletion removes the rows
(`user_id` column).

**Study cards (M34-S3-BACKEND-012; no interface change, so no version bump).** The study surfaces
(Study hub review, timed and plan runs) rate a card with `flashcard` and a question with
`quiz_question`, the card's or question's own id, exactly as the week tabs do. That is `frontend`
work; the backend already serves it. The owner-scoped getters skip archived rows, so a vote on a
card or question archived after it was shown (`api.study-items`) is `404`; the control treats that
as "item gone", not as an error to retry.

`POST /api/qa/ask` answers are **not** rateable, by decision (2026-10-16): no UI calls that route,
so there is no `qa_answer` target type, no `qa_answers` table and no `answer_id` on `QAResponse`.
`AI_FEEDBACK_TARGET_TYPES` stays the five v1 types. Revisit only if a QA surface ships.

### services.usage v1

Per-feature usage events for retention (M33-S1-BACKEND-016, GL#37). Provider: `backend` —
`services/app/app/services/usage_service.py`, `services/app/app/api/usage.py`. Storage:
`usage_events` (`UsageEvent`), append-only.

`usage_service.record(session, user_id, event, *, course_id=None, properties=None) -> bool` — flushes
one row inside a savepoint and **never raises into the caller**: an unknown event, bad properties
or a database error is logged, counted (`studyaio_usage_events_total{outcome}`) and returns
`False`. The caller owns the commit. `event` is one of `USAGE_EVENTS`; `properties` has at most 8
keys from `ALLOWED_PROPERTY_KEYS`, values are `bool`, `int`, `float` or a short
`[a-z0-9_.-]` token (at most 40 characters). No free text, no content, no PII.

| Endpoint | Body / query | Result |
|---|---|---|
| `POST /api/usage-events` | `{event, course_id?}`; `event` in `summary_viewed`, `study_plan_viewed` only | `204`; rate limited; `course_id` must be the caller's (`404` otherwise) |
| `GET /api/admin/usage/retention` (admin) | `weeks` (1-26, default 8) | `200` `{cohorts: [{week_start, signups, d1, d7, d30}], features: [{week_start, event, active_users}]}` |

A cohort is the users who signed up in an ISO week (UTC, Monday). `dN` is the number of cohort
users with any event on day N after signup (calendar day offset from the signup date, UTC); a
cohort whose first possible signup day has not yet reached day N reports `null` for `dN`. Admin and demo accounts are excluded. Server
side events are emitted where the action happens: flashcard review, quiz answer, study session,
chat send, upload accepted, AI feedback. Account deletion removes the rows (`user_id` column).

**Pending additive change (M33-S2, [ADR 0007](adr/0007-weak-spot-engine.md) Decisions 7 and 9),
recorded before implementation:** `USAGE_EVENTS` gains the server events `study_plan_built`
(properties `count`, `duration_seconds`) and `targeted_generation_requested` (`count`, `week`);
`CLIENT_EVENTS` is unchanged. `GET /api/admin/usage/retention` gains `plan_split: [{week_start,
with_plan: {users, d7, d30}, without_plan: {users, d7, d30}}]`, where *with plan* means a
`study_plans` row dated within days 0–6 after signup, and `d7`/`d30` keep the definitions above.
Still v1: both are additions.

### services.weakspot v1

Per-(user, course, week) weakness scores, the daily "study tonight" plan, the cold-start diagnostic
and the request side of targeted generation (M33-S2, GL#39). Provider: `backend` —
`services/app/app/services/weakspot_service.py`. Consumers: `backend` (`app/api/weakspots.py`),
`ai` (`app/pipeline/targeted_task.py` calls `is_duplicate`), `qa`. Decided in
[ADR 0007](adr/0007-weak-spot-engine.md), whose single `python` block **is** the contract: the
scoring, cold-start, plan and generation constants, the `QuizEvidence` / `CardEvidence` /
`WeekScore` / `WeekWeakSpot` dataclasses, the pure `score_week` and `is_duplicate`, and six async
functions, each taking `user_id` as a required keyword. Not duplicated here, so there is one copy
to keep in step. The ADR's worked-examples table pins the formula's numbers.
`services/app/tests/contracts/test_weakspot_service_contract.py` compares the block and the table
with the source. The module may have more public names than the block (helpers, metrics); it may
not lack or change one. A changed constant or signature is an amendment of ADR 0007 and a version
bump here first.

### api.weak-spots v1

HTTP surface of the weak-spot engine (M33-S2, GL#39). Provider: `backend` —
`services/app/app/api/weakspots.py` (one router, both prefixes). Consumers: `frontend`, `qa`.
Every route requires a caller (`get_current_user_or_default`), passes `user_id=user.id` to the
service lookup, and answers a foreign or absent id with `404`. `tz` comes from `get_user_tz`
(ADR 0006).

| Method | Path | Body / query | Result |
|---|---|---|---|
| `GET` | `/api/weak-spots` | `course_id?` | `200` `{local_date, courses: [{course_id, course_code, weeks: [{week, status, weakness, confidence, urgency, priority, evidence: {quiz_attempts, quiz_accuracy, cards_reviewed, avg_ease, lapsed_cards, overdue_cards}, next_exam: {exam_id, days_to_exam} \| null}]}]}`; weeks in the ADR 0007 order; `weakness` and `quiz_accuracy` are `null` when absent |
| `GET` | `/api/weak-spots/diagnostic` | `course_id`, `week` | `200` `{course_id, week, question_ids: [str], needs_generation: bool}` |
| `POST` | `/api/weak-spots/targeted` | `{course_id, week, kind}`, `kind` in `quiz`, `flashcards` | `202` new, or `200` the in-flight one: `TargetedGenerationResponse`; `403 ai_consent_required`; `404`; `429` code `targeted_daily_cap`; the existing quota/ceiling errors |
| `GET` | `/api/weak-spots/targeted/{generation_id}` | none | `200` `TargetedGenerationResponse`; `404` |
| `GET` | `/api/study-plan/tonight` | `minutes?` (10–90; used only when today's plan is built) | `200` `StudyPlanResponse` |
| `POST` | `/api/study-plan/tonight/refresh` | `{minutes?}` | `200` `StudyPlanResponse` (rebuilt, `version` + 1) |

`TargetedGenerationResponse` = `{id, course_id, week, kind, status, requested_count, created_count,
dropped_duplicate_count, dropped_uncited_count, item_ids: [str], error_code: str | null, created_at,
completed_at}`; `item_ids` is empty until `completed`. No `error` text, only the short machine
`error_code`. The `429 targeted_daily_cap` body is `{detail, code, limit, reset_at}` (`reset_at` = next
UTC midnight, ISO) with a `Retry-After` header. Mastery states are exactly `unknown | weak | shaky | solid`.
`GET /api/weak-spots/diagnostic` also returns `items: [{id, course_code, week}]` beside `question_ids`.
Additive, outside the table: `GET /api/study/items?flashcard_ids=..&quiz_question_ids=..` (at most 50 ids
in total) returns `{flashcards, quiz_questions}` for the caller's active items only (foreign, archived and
missing ids are omitted), and flashcard/quiz payloads of `/study/due` and `/assets/*` carry `origin` and
`focus_topic`. The admin `plan_split` is served by `GET /admin/usage/retention` from
`usage_service.plan_split_readout` (`{week_start, with_plan, without_plan}`, each `{signups, d7, d30}`).

`StudyPlanResponse` = `{plan_date, minutes, version, algorithm_version, built_at, total_minutes,
done_count, items: [{item_type, item_id, course_id, course_code, week, reason, minutes, done}],
focus: [{course_id, course_code, week, status, weakness, priority, days_to_exam}], diagnostic:
{course_id, course_code, week} | null}`. `item_type` in `card`, `quiz`; `reason` in `diagnostic`,
`missed`, `review`, `new`, `targeted`. Items are ids; the client runs them through the existing
study flows.

`POST /api/weak-spots/targeted` declares `dependencies=[Depends(require_ai_consent)]`
(`api.ai-consent v1`) and is the only route here that spends AI; it enqueues and never obtains an
adapter. `services/app/tests/contracts/test_weakspot_api_contract.py` checks the route table
against the app and the consent dependency on that route.

### pipeline.targeted_generation v1

Targeted quiz/card generation for one weak unit, run in the worker (M33-S2, GL#39). Provider:
`ai` — `services/app/app/pipeline/targeted_task.py` (the task), `app/agents/base.py`
(`GenerationFocus`, the `focus` keyword), `prompts/generate_targeted_quiz.txt` and
`prompts/generate_targeted_flashcards.txt`. Consumer: `backend` (enqueues from
`app/api/weakspots.py`, after `weakspot_service.request_targeted_generation` committed the row).
Decided in [ADR 0007](adr/0007-weak-spot-engine.md) Decision 5. No new request-time `get_agent`
site: ADR 0003 is unchanged.

```python
TARGETED_TASK_NAME = "app.pipeline.targeted_task.generate_targeted_items"


@dataclass
class GenerationFocus:
    topics: list[str]
    missed_questions: list[str] = field(default_factory=list)
    avoid: list[str] = field(default_factory=list)
    page_refs: list[int] = field(default_factory=list)


class AgentAdapter(ABC):
    @abstractmethod
    async def generate_flashcards(
        self,
        summary: str,
        extraction: ExtractionData,
        count: int,
        focus: GenerationFocus | None = None,
    ) -> list[FlashcardData]: ...

    @abstractmethod
    async def generate_quiz(
        self,
        summary: str,
        extraction: ExtractionData,
        count: int,
        focus: GenerationFocus | None = None,
    ) -> list[QuizQuestionData]: ...


def generate_targeted_items(self, generation_id: str) -> dict: ...
```

- The task is registered under `TARGETED_TASK_NAME`, `bind=True`, takes the
  `targeted_generations.id` only, and reads the owner from that row. It returns
  `{generation_id, user_id, status, created_count}`.
- `focus=None` is today's behaviour, byte for byte: same template, same output. A non-`None` focus
  selects the targeted template. Every backend implements the keyword; the ABC change bumped
  **`agents.AgentAdapter` to v2** (additive, M33-S2-ARCH-052), together with the new
  `GenerationFocus` data type and `pipeline/targeted_task.py` in its consumer table.
- Items whose `source_page_ref` is not a page of the target extraction are dropped; duplicates by
  `weakspot_service.is_duplicate` are dropped; kept items are inserted with `origin='targeted'`,
  never replacing or archiving an existing item (floor 4).
- Usage is metered with `billing_service.record_agent_usage`; a failure stores an `error_code`,
  never provider text (floor 2).

`services/app/tests/contracts/test_targeted_generation_contract.py` checks the block against
`app/agents/base.py`, every backend's overrides and the registered Celery task, and that ADR 0003's
allowlist still has exactly its five entries.

### models.weakspot v1

Storage for the weak-spot engine (M33-S2, GL#39). Provider: `data` — `app/models/study_plan.py`,
`app/models/targeted_generation.py`, `app/models/quiz.py`, `app/models/flashcard.py`, one Alembic
revision. Consumers: `backend`, `ai`. Decided in [ADR 0007](adr/0007-weak-spot-engine.md)
Decision 6. Scores are derived on read; there is no mastery table.

| Table | Column | Type | Null | Notes |
|---|---|---|---|---|
| `study_plans` | `user_id` | `String(36)` FK `users.id` | no | unique with `plan_date` |
| `study_plans` | `plan_date` | `Date` | no | user-local date (ADR 0006) |
| `study_plans` | `minutes` | `Integer` | no | |
| `study_plans` | `items` | `JSONB` | no | ADR 0007 Decision 4 item list |
| `study_plans` | `focus` | `JSONB` | no | focus and diagnostic units at build time |
| `study_plans` | `algorithm_version` | `Integer` | no | |
| `study_plans` | `version` | `Integer` | no | 1, then + 1 per refresh |
| `study_plans` | `built_at` | `DateTime(timezone=True)` | no | `done` is "acted on at or after this" |
| `targeted_generations` | `user_id` | `String(36)` FK `users.id` | no | index `(user_id, created_at)` |
| `targeted_generations` | `course_id` | `String(36)` FK `courses.id` | no | |
| `targeted_generations` | `week` | `Integer` | no | |
| `targeted_generations` | `kind` | `String(20)` | no | `quiz` \| `flashcards` |
| `targeted_generations` | `status` | `String(20)` | no | `queued` \| `running` \| `completed` \| `failed`; partial unique `(user_id, course_id, week, kind)` while `queued`/`running` |
| `targeted_generations` | `requested_count` | `Integer` | no | |
| `targeted_generations` | `created_count` | `Integer` | no | default 0 |
| `targeted_generations` | `dropped_duplicate_count` | `Integer` | no | default 0 |
| `targeted_generations` | `dropped_uncited_count` | `Integer` | no | default 0 |
| `targeted_generations` | `topics` | `JSONB` | no | labels only |
| `targeted_generations` | `error_code` | `String(50)` | yes | never provider text |
| `targeted_generations` | `completed_at` | `DateTime(timezone=True)` | yes | |
| `quiz_questions` | `origin` | `String(20)` | no | server default `'pipeline'`; `pipeline` \| `targeted` |
| `quiz_questions` | `targeted_generation_id` | `String(36)` FK `targeted_generations.id` | yes | |
| `quiz_questions` | `focus_topic` | `String(200)` | yes | |
| `flashcards` | `origin` | `String(20)` | no | as on `quiz_questions` |
| `flashcards` | `targeted_generation_id` | `String(36)` FK `targeted_generations.id` | yes | |
| `flashcards` | `focus_topic` | `String(200)` | yes | |

Both new tables also have `id` (`String(36)`, `generate_id`), `created_at` and `updated_at`.
Index `ix_quiz_attempts_question_created` on `quiz_attempts (quiz_question_id, created_at)`.
Account deletion removes both new tables' rows (`backend`, `account_service`).
`services/app/tests/contracts/test_weakspot_storage_contract.py` checks this table against the ORM
metadata.

### api.study-items v2

Owner-scoped create/edit/delete of flashcards and quiz questions (GL#48, audit PROD-05). Lives in
`app/api/assets.py`, logic in `app/services/asset_service.py`. All routes need an authenticated
caller; every lookup joins `courses.user_id`; a foreign, missing or already-archived id is a
plain `404` (no existence oracle).

| Route | Body | Result |
|---|---|---|
| `POST /api/assets/flashcards` | `{course_code, week 1-52, front, back, tags?: [str], source_artifact_id?}` | `201 FlashcardResponse`, `origin="user"` |
| `PATCH /api/assets/flashcards/{id}` | any of `{front, back, tags}` (at least one) | `200 FlashcardResponse` of the **new** copy (new id) |
| `DELETE /api/assets/flashcards/{id}` | none | `204`; the card is archived |
| `POST /api/assets/quiz` | `{course_code, week, question_type, question, options?: [str], correct_answer, explanation?, source_artifact_id?}` | `201 QuizQuestionResponse`, `origin="user"` |
| `PATCH /api/assets/quiz/{id}` | any of `{question, options, correct_answer, explanation}` | `200` of the **new** copy |
| `DELETE /api/assets/quiz/{id}` | none | `204`; the question is archived |

Rules:

* **No silent loss (floor 4).** Nothing here issues a SQL `DELETE`. `DELETE` sets `archived_at`.
  `PATCH` archives the original row and inserts an edited copy (same course, week, source
  artifact, page ref and generation version; unchanged fields carried over; `origin="user"`).
  The original keeps its `flashcard_reviews` / `quiz_attempts`, so study history stays valid.
  For flashcards the SRS schedule (ease, interval, repetitions, next review) is copied onto the
  new card so an edit does not reset progress.
* **User items are protected.** `save_flashcards` / `save_quiz_questions` archive only
  `origin="pipeline"` rows, so a lecture re-run never archives or overwrites `origin="user"`
  (nor `"targeted"`). Targeted dedup reads every non-archived row, so user items count as existing.
* `origin` is now `pipeline | targeted | user` (`String(20)`, no check constraint, no migration).
* Manual items need a `source_artifact_id` (NOT NULL column): the given one (must be the caller's,
  in that course and week) or else the caller's newest artifact in that course and week; with none,
  `409 no_source_artifact`. `source_page_ref=0` marks "no page".
* Quiz validation: `question_type` is `multiple_choice` (2-8 `options`, `correct_answer` must be
  an option or its letter) or `short_answer` (no options). Text fields are stripped, non-empty,
  bounded (front/back/question/explanation 4000 chars). `422` otherwise.
* Unknown `course_code` for the caller is `404`.

**v2 (M34-S3-BACKEND-012, recorded before implementation):** `course_code` on both `POST` routes
is matched the way upload placement matches it (`api.upload-placement v1`), not exactly. In v1
`csit302` was `404` for a caller who owns `CSIT302`; upload placement found it.

* The lookup is `course_service.get_course_by_code_ci(session, code, *, user_id) -> Course | None`:
  `code.strip().upper()` compared with `upper(courses.code)`, filtered on `courses.user_id ==
  user_id` (floor 1). `asset_service` resolves `course_code` through it and through nothing else.
* `uq_courses_code_user` is case-sensitive, so legacy data can hold two codes that differ only in
  case for one user. The exact-case match wins; otherwise the oldest by `created_at`. Never
  `MultipleResultsFound`, never a `500`.
* It never creates a course: unknown for the caller stays `404` (upload placement creates one;
  card add does not). Archived courses resolve as before (v1 did not filter them).
* `get_course_by_code` (exact match) is unchanged: the course routes keyed on `{code}` in the URL
  keep their behaviour.

### api.upload-placement v1

Optional explicit placement on upload (GL#49, audit PROD-07).

* `POST /api/uploads` and `POST /api/uploads/batch` accept query parameters (applied to
  every file) accept optional `course_code` (1-20 chars) and `week` (1-52). `course_code` and
  `week` must be given together; one without the other is `422`.
* When both are given the artifact is created already placed (`course_id`, `week`,
  `status="classified"`) and the pipeline is dispatched from `extract`
  (`resume_pipeline(..., from_stage="extract")`): the classify stage and its AI call are skipped
  and no classification review item is created. The course is the caller's own (matched
  case-insensitively on code); if they have none with that code it is created, subject to the
  plan's course quota (`QuotaExceededError`, same as classify).
* When absent, behaviour is unchanged (AI routing from `ingest`).
* A duplicate upload returns the existing artifact untouched; the placement is ignored.
* Failure to resolve the course (quota) fails before anything is stored. In batch it fails the
  request with the quota error (placement is a single choice for all files).

### models.secrets-at-rest v2

Third-party tokens and the TOTP seed encrypted at rest (M34-S2-SEC-005, R-017, M32 N-7; the seed
added by user decision 2026-10-16). Recorded first as `models.third-party-tokens v1`; renamed
before any implementation, because the TOTP seed is ours, not a third party's. Amended before
implementation with the `safety` review's required changes C3-C7 (`docs/gates/M34/contracts-safety.md`).
v1 is implemented (`871b0f8`, `05b6acb`, revision `b2d4f6a8c0e1`).

v2 (M34-S2-SEC-013, `safety` R1, user decision 2026-10-16): OAuth sign-in no longer stores the
provider's tokens. `oauth_accounts.access_token` and `.refresh_token` are never written again, a
migration nulls the stored values, and the columns stay, always NULL, for one release (see
"v2: OAuth sign-in tokens are not stored" below). Everything else in v1 is unchanged.
Provider: `backend` — `services/app/app/core/secret_box.py` (`EncryptedText`), `app/cli.py`
(rotation), `app/services/user_service.py` and `app/api/auth.py` (the unreadable-seed rules
below), `app/services/gcal_service.py` (the unreadable calendar-token rules below),
`app/core/database.py` (`hide_parameters`, a precondition); `data` — `app/models/oauth_account.py`,
`app/models/calendar_sync.py`, `app/models/user.py`, one Alembic revision, `alembic/env.py`
(`hide_parameters`); `safety` — the downgrade note in `docs/security/`. Consumers: `backend` (`user_service`, `gcal_service`, `account_service`), `safety`
(floor-2 pin). The scheme is the one per-user AI credentials already use (SEC-06): `secret_box`,
Fernet under `SETTINGS_ENCRYPTION_KEY`, stored as `enc:v1:<token>`. No second key and no second
format.

**Columns.** These five, and only these, hold a secret this contract covers:

| Table | Column | Type | Null | Notes |
|---|---|---|---|---|
| `oauth_accounts` | `access_token` | `EncryptedText` | yes | was `String(1000)`; widened, since Fernet output is about 1.4x the input plus 57 bytes. v2: never written, always NULL |
| `oauth_accounts` | `refresh_token` | `EncryptedText` | yes | was `String(1000)`. v2: never written, always NULL |
| `calendar_syncs` | `access_token` | `EncryptedText` | no | was `Text` |
| `calendar_syncs` | `refresh_token` | `EncryptedText` | yes | was `Text` |
| `users` | `mfa_secret` | `EncryptedText` | yes | was `String(64)`; widened, a 32-character base32 seed encrypts to well over 64 |

Looked at and **not** in scope: `calendar_syncs.sync_token` is Google's incremental-sync cursor, not
a credential (it authorises nothing without the access token); `magic_links.token_hash`,
`invite_codes.token_hash` and `users.backup_codes` are already digests (the backup codes as
`hash_backup_codes` output); `push_subscriptions.p256dh` and `.auth` are the browser's
push-encryption keys, which the push sender needs in the clear.

**Accessor.** Encryption is a column type, so no call site can forget it:

```python
class EncryptedText(TypeDecorator):
    impl = Text
    cache_ok = True

    def __init__(self, *, column: str) -> None: ...

    def process_bind_param(self, value: str | None, dialect: Dialect) -> str | None: ...

    def process_result_value(self, value: str | None, dialect: Dialect) -> str | None: ...
```

- Each mapped column names itself: `EncryptedText(column="users.mfa_secret")`, kept as
  `self.column`, in `table.column` form, the five values being exactly the five rows above. It is
  for the log line only and never changes what is stored.
- Write: `None` stays `None`; any `str` goes through `secret_box.encrypt`. Every write produces
  ciphertext, including a value that merely starts with `enc:v1:`. With no key on a single-user
  instance `secret_box.encrypt` stores plaintext, as it does for AI credentials; a multi-user
  instance refuses to start without a key (`secret_box.check_startup`).
- Read: `None` stays `None`; legacy plaintext (no prefix) is returned as is, so rows written
  before the migration still work; ciphertext is decrypted. Ciphertext that fails authentication
  (tampered, or written under a key no longer configured) reads as **`None`**, logs
  `secret_at_rest_undecryptable` at warning with one field, `column` (the type's `self.column`),
  and no value, ciphertext or row id, and never raises: loading a user, linking an account or
  deleting one must not fail on one bad secret. The `column` field is what tells a broken calendar
  token apart from a broken TOTP seed. A `None` calendar token follows the calendar block below. A
  `None` TOTP seed on an account with MFA on is **not** "no MFA": see the next block.
- ORM attributes hold plaintext in memory, so `user_service` and `gcal_service` need no change to
  read or write them.
- **An ORM read is not a safe source for a write-back.** An undecryptable value loads as `None`;
  writing that `None` back would destroy the only copy of a value that a restored key could still
  read. So nothing reads one of these attributes in order to re-save it: the rotation command and
  the migration work on the raw column values (Core statements over the table with a plain `Text`
  column, not the ORM attribute), and `users.mfa_secret` is assigned only by
  `user_service.enable_mfa`, `disable_mfa` and `clear_mfa`, each of which sets it from a fresh
  value or to `None` on purpose.
- **Never logged, never returned (floor 2).** No log call passes a token or seed value; no API
  response model has a field named `access_token`, `refresh_token`, `sync_token` or `mfa_secret`.
  `account_service.EXPORT_EXCLUDED_COLUMNS` keeps excluding `access_token`, `refresh_token`,
  `mfa_secret` and `backup_codes` from the data export. `MFASetupResponse.secret` is not an
  exception: it is a freshly generated seed shown to its own user once at enrolment, before
  anything is stored.

**Unreadable TOTP seed: MFA fails closed.** The state is `users.mfa_enabled` true with
`users.mfa_secret` reading `None`. `enable_mfa` sets both and `disable_mfa`/`clear_mfa` clear both,
so on sound data the pair never occurs; when it does, the seed was undecryptable (or the row was
damaged). Rules:

1. `mfa_enabled` is the only switch for whether a second factor is demanded. No code path treats
   a `None` seed as "MFA off", and nothing writes `mfa_enabled = False` because the seed is
   unreadable.
2. **Sign-in** (`POST /api/auth/login`, `POST /api/auth/oauth/mfa`). A `totp_code` is refused
   with the same `AuthorizationError("Invalid MFA code")` as a wrong code (no oracle on the
   account's state), counts as a failed attempt (`login_throttle.record_failure`), and sets no
   cookie. The route logs `mfa_secret_unavailable` at warning with `user_id` and nothing else. A
   missing code is still `"MFA code required"`. The password-less OAuth callback still issues the
   pending-MFA cookie and never full cookies.
3. **Backup codes are the user's way in.** They are hashed in their own column and do not depend
   on the key, so `backup_code` sign-in works unchanged, each code once.
4. **Turning MFA off** (`POST /api/auth/mfa/disable`, `user_service.disable_mfa`) is refused and
   changes nothing (`mfa_enabled`, `mfa_secret`, `backup_codes` and `tokens_valid_from` keep their
   values): `disable_mfa` raises `ValueError("MFA secret unavailable; sign in with a backup code
   and ask an administrator to reset MFA")`, the route answers `400` with that detail, and the
   service logs `mfa_secret_unavailable` with `user_id`. Today it says "MFA is not enabled", which
   is false and is what this rule replaces. Re-enrolment (`POST /api/auth/mfa/verify`) stays
   refused while `mfa_enabled` is true, so a session cannot swap in a seed of its own.
5. **Recovery.** For one account: the user signs in with a backup code, and an administrator,
   after verifying identity out of band, runs `POST /api/admin/users/{id}/mfa-reset`
   (`clear_mfa`), after which the user enrols afresh. A user with no backup codes left goes
   straight to the administrator. For many accounts at once (a key dropped before rotation
   finished): put the old key back at the end of `SETTINGS_ENCRYPTION_KEY`; every seed reads again
   and nothing was lost, because rule 1 and the write-back rule kept the ciphertext in place.
   Deliberately not offered: disabling MFA with a backup code, or any reset reachable by the
   account holder alone (the reasoning in `clear_mfa`'s docstring).

**Unreadable calendar token: refresh, or say "reconnect required".** There is no existing
"reconnect needed" path; `gcal_service` builds this one. Rules, for every path that builds Google
credentials from a `calendar_syncs` row (`push_events`, `pull_events`, and so `sync_calendar`
and `handle_gcal_webhook`):

1. **Access token `None`, refresh token readable:** refresh before the first Google call (not
   only when `creds.expired`), assign the new access token to `cal_sync.access_token` and flush,
   so the next sync reads the fresh token. A failed refresh raises the existing
   `CalendarSyncError("Token refresh failed: …")`.
2. **Both `None`:** make no Google call, log `calendar_reconnect_required` at warning with
   `sync_id` and nothing else, and raise `CalendarSyncError("reconnect required")`. Nothing is
   written to the row (`calendar_syncs.access_token` is `NOT NULL`, and the ciphertext must stay
   for a restored key). `sync_calendar` and `sync_all_calendars` already catch the error per sync,
   so the other users' syncs keep running.
3. **`disconnect_calendar` with a `None` access token** skips the revoke call and still deletes
   the row: the user asked to disconnect, and there is nothing to revoke with.
4. **Revoke sends the token in the form body**, `httpx` `post(..., data={"token": …})`, never in
   the query string (`params=`): a URL lands in `httpx` error text and in proxy logs.

**Precondition: every engine hides bound parameters.** A failed statement's `DBAPIError` text
renders every bound value as `[parameters: (...)]`, and `logger.exception` logs that text: today a
failed `oauth_accounts` flush logs the plaintext tokens, and after this contract it would still log
emails and every other bound value. Every `create_async_engine`/`create_engine` call under `app/`
and in `alembic/env.py` passes `hide_parameters=True`. `backend` is shipping
`app/core/database.py` now as a separate fix; `data` adds the same to `alembic/env.py`, whose
engine runs this contract's migration. SEC-005 does not merge until both hold. Pinned by `safety`'s
`test_floor2_engine_hides_bound_parameters_from_error_text` and by the contract test below.

**Key rotation.** Same stance as SEC-06: `SETTINGS_ENCRYPTION_KEY` is a comma-separated list, the
first key encrypts and every key decrypts. `python -m app.cli encrypt-user-secrets --apply`
re-encrypts these five columns as well as the `user_settings` credentials, under the first key,
reading and writing raw column values, and reports counts only. Rotation is therefore: prepend the
new key, run the command, drop the old key only once the command reports `unreadable: 0`. A value
unreadable under every configured key is counted and left exactly as stored.

**Migration.** One Alembic revision, after the current head:

- Both directions read and write the five columns as raw stored strings (`sa.table(...)` with
  plain `Text` columns), never through `EncryptedText`, and `UPDATE` by primary key only the
  values that change.
- `upgrade`: first call `secret_box.check_startup()`, before altering anything. On a multi-user
  instance with no key (or a malformed key) it raises and the upgrade **aborts**, exactly as the
  app and `secret_box.encrypt` refuse in that case; otherwise a migration that runs before the app
  container would report success and leave every token in plaintext. Then widen
  `oauth_accounts.access_token`/`refresh_token` and `users.mfa_secret` to `Text`, and for every row
  of the three tables encrypt each non-NULL value of the five columns that is not already
  `enc:v1:`. Idempotent: a second run changes nothing. On a **single-user** instance with no key it
  still widens, leaves the values as they are, and prints the number of plaintext values left and
  the `python -m app.cli encrypt-user-secrets --apply` instruction.
- `downgrade` (decrypt back to plaintext, then narrow `oauth_accounts.access_token`/`refresh_token`
  to `String(1000)` and `users.mfa_secret` to `String(64)`) is acceptable under floor 2 as a
  deliberate operator rollback, on these conditions:
  - Decrypting and narrowing happen in **one transaction**: every plaintext is computed and every
    check below is made before the first `UPDATE` or `ALTER`, and nothing commits part-way. Any
    abort leaves every value exactly as it was, still encrypted.
  - It **aborts**, changing and narrowing nothing, if no key is configured
    (`secret_box.is_configured()` is false) while any `enc:v1:` value exists; if any `enc:v1:`
    value of the five columns cannot be decrypted; or if any decrypted value is longer than its
    narrowed width (1000 for the two `oauth_accounts` columns, 64 for `mfa_secret`).
  - The revision's docstring, and `docs/security/` (`safety`), state that the downgrade
    **removes at-rest protection** and is an explicit operator act, not a step in a routine
    redeploy.
- Neither direction prints or logs a value: counts only (per table and column), and the abort
  messages name the table and column, never a value.

`services/app/tests/contracts/test_secrets_at_rest_contract.py` checks the column types and their
`column` names, the accessor's behaviour under the test key (including the `column` field on the
undecryptable log), the migration's shape (key check first on upgrade; width checks, no commit and
the docstring on downgrade; the `docs/security/` note) and CLI coverage, `hide_parameters` on every
engine, the API response models and the export exclusions, drives the unreadable-seed rules
through `disable_mfa` and the two sign-in routes, and drives the calendar rules through
`pull_events`, `push_events` and `disconnect_calendar`.

**v2: OAuth sign-in tokens are not stored (M34-S2-SEC-013).** Provider: `backend` —
`app/services/user_service.py`, `app/api/auth.py`, `app/core/oauth.py`; `data` — one Alembic
revision. At `711f591` the two columns are written by `user_service.create_or_link_oauth` (the
known-identity branch assigns both, the link branch passes both to `OAuthAccount(...)`), fed by
the two keyword arguments in `api/auth.py::oauth_callback`, and read by nothing in `app/`: the
only other mentions are the rotation list (`app/cli.py::RAW_SECRET_COLUMNS`) and the export
exclusion. Sign-in needs the provider token once, inside the callback, to fetch the userinfo.
Not storing it is stronger than encrypting it.

1. **Signature.** `create_or_link_oauth(session, provider, provider_user_id, email,
   email_verified=False, avatar_url=None) -> User`: the `access_token` and `refresh_token`
   parameters are removed, so no caller can hand it one. `oauth_callback` passes neither. The
   token dict from `exchange_code_for_token` stays a local of the callback, goes to
   `fetch_userinfo` and nowhere else, and is never logged.
2. **Writes.** The link branch constructs `OAuthAccount` without token keywords, so both are
   NULL. The known-identity branch sets both to `None`: that sweeps a value the previous release
   wrote during the deploy window (see Migration). Nothing else in `app/` assigns or reads
   `OAuthAccount.access_token` or `.refresh_token`.
3. **Do not ask for what is discarded.** `core.oauth.build_authorize_url` no longer sends
   `access_type=offline` to Google: it requested a refresh token that is thrown away. `prompt=
   select_account` stays. The scopes are unchanged.
4. **The columns stay for one release, nullable, `EncryptedText`, always NULL.** They remain in the
   column table above, in `RAW_SECRET_COLUMNS` and in `safety`'s floor-2 pin until they are
   dropped: an always-NULL column costs nothing to rotate, and a value the previous release
   writes during the deploy window is still ciphertext. Why not drop them now:
   `infra/deploy/deploy.sh` runs the new image's migration while the old api keeps serving and
   "relies on migrations being additive/backwards-compatible for one release". With the columns
   dropped, the old api's `SELECT` on `oauth_accounts`, made by every OAuth sign-in in that
   window, fails on an undefined column. The drop is `models.secrets-at-rest v3`, a later
   task: remove the two mapped columns, the two `RAW_SECRET_COLUMNS` entries and the two
   `MUST_ENCRYPT` entries of `test_floor2_tokens_at_rest.py` together, with a revision whose
   downgrade re-adds both columns nullable and empty.
5. **Migration.** One Alembic revision after the head of the day (`b2d4f6a8c0e1` at `711f591`):
   - `upgrade` sets `access_token` and `refresh_token` to NULL on every `oauth_accounts` row where
     either is non-NULL, with one Core `UPDATE` (over `sa.table`, not the ORM, so nothing decrypts).
     It deletes no row and changes no other column: `user_id`, `provider` and `provider_user_id`
     are the identity link and sign-in keeps working unchanged. It needs no key and prints the
     number of rows changed, nothing else. A second run changes nothing.
   - `downgrade` changes nothing. The nulled values **cannot be restored**, and the revision's
     docstring says so in those words. The last copies are in the pre-deploy dump that
     `deploy.sh` takes, as ciphertext; no code needs them.
6. **Other references.** `account_service.EXPORT_EXCLUDED_COLUMNS` keeps both names (still needed
   for `calendar_syncs`). Account deletion and the admin's delete remove `oauth_accounts` rows by
   `user_id` without reading the tokens. The admin user detail selects `provider` only. The
   `b2d4f6a8c0e1` downgrade handles NULL. Floor 4 covers uploads and generated content, not
   provider tokens, so nulling them loses no user data (`safety` R1).
7. **Residual, accepted.** Tokens already issued stay valid at the provider until they expire or
   the user revokes the grant (GitHub OAuth-app tokens do not expire; a Google refresh token lasts
   until revoked or unused for six months). Their scopes are sign-in only (`openid email profile`,
   `read:user user:email`). Nothing revokes them at deploy: the copies we held are gone, and a
   migration that calls providers is not acceptable.

`services/app/tests/contracts/test_oauth_tokens_not_stored_contract.py` pins the v2 rules: the
signature, the callback's call, both write branches, the authorize URL, and the revision run on a
scratch SQLite database (rows kept, other columns unchanged, idempotent, downgrade a no-op with
the docstring).

### models.telegram-pairing-code v1

Telegram pairing codes stored as SHA-256 digests (M34-S2-SEC-014, `safety` R3, user decision
2026-10-16). Provider: `backend` — `app/services/telegram_service.py`; `data` —
`app/models/telegram_link.py` (docstring only, no type change), one Alembic revision. Consumers:
`backend` (`api/notifications.py`), `safety` (`test_floor2_tokens_at_rest.py` classifies the
column). Today `generate_link_token` stores `secrets.token_urlsafe(32)` (43 characters) in
`telegram_links.link_token` and `verify_link` looks it up as plaintext, so anyone who reads the
database (dump, backup, replica, SQL injection) can pair their own Telegram chat with any account
holding an unused code and receive that user's notifications. The codes never expire. Magic-link
and invite tokens are already stored as digests; this does the same.

**Column.** Unchanged in name and type: `telegram_links.link_token`, `String(64)`, nullable,
unique, indexed. From this version it holds `hash_magic_link_token(code)`, the lowercase hex
SHA-256 of the code (exactly 64 characters), or NULL once consumed. Keeping the name keeps the
previous release's api working during the deploy window (the rule in `models.secrets-at-rest v2`
item 4); the model's docstring says the column holds a digest.

**Hash.** `app.core.auth.hash_magic_link_token`, reused as `invite_service` reuses it: SHA-256,
not a slow KDF, because the code is a 256-bit random value with nothing to brute-force. No second
digest function.

**Rules.**

1. `generate_link_token(session, user_id) -> str` still returns the plaintext code, generated as
   today (`secrets.token_urlsafe(32)`), and stores only its digest. The plaintext exists in the
   return value and in `TelegramLinkResponse.link_token` / `deep_link`, shown once to its own user
   (like `MFASetupResponse.secret`), and nowhere else.
2. `verify_link(session, token, chat_id, username=None) -> bool` looks the row up by
   `TelegramLink.link_token == hash_magic_link_token(token)` in SQL, as magic links and invites
   do. Nothing compares the presented code, or a digest, as a Python string; if a later change
   must compare in Python it uses `hmac.compare_digest`. On a match it consumes the code
   (`link_token = None`) as today; on a miss it raises
   `TelegramLinkError("Invalid or expired link token")` as today. Presenting the stored digest
   itself is a miss.
3. **Never logged.** No log call in `telegram_service` or `api/notifications.py` carries the code
   or its digest, on success or failure; `handle_telegram_webhook` does not log the `/start` text.
   Events keep their current fields (`user_id`, `chat_id`).

**Migration.** One Alembic revision (it may be the same revision as `models.secrets-at-rest v2`'s
or its own):

- `upgrade` sets `link_token` to NULL on every row where it is non-NULL (every unused code).
  Rows are not deleted, and `verified`, `chat_id` and `username` are unchanged, so every linked
  chat stays linked: a consumed code is already NULL. Prints the count only. Idempotent.
- **Why invalidate rather than hash in place.** Hashing the stored plaintext would keep pending
  codes working, but those codes never expire and their plaintext is already in every backup and
  pre-deploy dump up to this one; hashing in place would leave each of them usable by whoever
  holds such a dump. Invalidating costs a user with a pending code one click on "Link Telegram"
  (most pending codes are abandoned: a used code is NULL already). This matches the user's
  decision of 2026-10-16 ("unused codes at deploy time stop working"), which goes in the release
  notes. A code generated by the previous release during the deploy window is stored as
  plaintext and simply never matches; the user generates a new one.
- `downgrade` also sets every non-NULL `link_token` to NULL: the previous code compares plaintext,
  and a stored digest presented as a code would match. The docstring says so.
- Both directions use a Core `UPDATE` over `sa.table` and need no key.

`services/app/tests/contracts/test_telegram_pairing_code_contract.py` drives
`generate_link_token`, `verify_link` and `handle_telegram_webhook` with a mock session and
captured logs, and runs the revision on a scratch SQLite database.

### models.stripe-webhook-events v1

Stripe webhook dedupe and ordering state in Postgres (M34-S2-SEC-008, M32 N-8). Provider: `data` —
`app/models/stripe_webhook_event.py`, one Alembic revision; `backend` —
`app/services/billing_service.py` (`handle_webhook_event`), `app/services/account_service.py`
(account deletion, below). Amended before implementation with the `safety` review's R2 and R4
(`docs/gates/M34/contracts-safety.md`). Replaces the Redis keys
`stripe:event:<id>` (dedupe, 30-day TTL) and `stripe:last_created:<customer>` (ordering watermark,
90-day TTL). With this, `billing_service` does not touch Redis at all, so a Redis flush or outage
can no longer re-apply a delivered event or let a stale one undo a newer state.

| Table | Column | Type | Null | Notes |
|---|---|---|---|---|
| `stripe_webhook_events` | `stripe_event_id` | `String(255)` | no | unique |
| `stripe_webhook_events` | `event_type` | `String(100)` | no | |
| `stripe_webhook_events` | `stripe_customer_id` | `String(255)` | yes | index `(stripe_customer_id, stripe_created)` |
| `stripe_webhook_events` | `stripe_created` | `DateTime(timezone=True)` | yes | the event's `created` |
| `stripe_webhook_events` | `outcome` | `String(20)` | no | `applied` \| `stale` |

Plus `id` (`String(36)`, `generate_id`) and `created_at`. No payload, no user id, no email: the
row is Stripe's ids and our decision, nothing else.

`handle_webhook_event(session, event_type, data, *, event_id=None, created=None) -> None` keeps its
signature. For the three `customer.subscription.*` types (every other type is still ignored and
records nothing):

1. **Claim.** `INSERT … ON CONFLICT (stripe_event_id) DO NOTHING RETURNING id` in the request's
   transaction. No row back means the event was already processed: log `webhook_replay_ignored`,
   change nothing, return. An event without an id is processed without a claim, as today.
2. **Order.** Only when `created` is given **and** the event names a customer
   (`data["object"]["customer"]` is a non-empty string). An event with no customer skips this
   step and is applied: comparing `stripe_customer_id == None` renders `IS NULL` and would order
   it against every other customer-less row. Otherwise, first take the per-customer lock
   `SELECT pg_advisory_xact_lock(hashtextextended('stripe:customer:' || :customer, 0))`, held to
   the end of the transaction, **before** reading the watermark; then, if an `applied` row for the
   same customer has a later `stripe_created`, mark the claimed row `stale`, commit, log
   `webhook_stale_ignored`, return.
3. **Apply.** Run the subscription handler and mark the row `applied`; one commit covers the claim
   and the effect.
4. **Failure.** Any exception rolls the transaction back, claim included, so Stripe's retry is
   processed afresh. The exception propagates (the route answers `500`, Stripe retries).

**Concurrent duplicate delivery.** Two requests carrying one event id race on the unique index:
the second `INSERT` waits for the first transaction. If the first commits, the second gets no row
and is a replay (step 1). If the first rolls back, the second claims and applies. The effect is
applied exactly once either way, with no lock beyond the index.

**Concurrent different events for one customer.** Without a lock, two events for one customer
delivered at once could both read the watermark before either commits, and the older could commit
last and undo the newer (the Redis version had the same race). The step-2 advisory lock serialises
them: the second waits until the first commits, then reads a watermark that includes it. The lock
is transaction-scoped, so a rollback or a commit releases it; nothing unlocks it by hand.

**Retention: kept indefinitely, by decision (user, 2026-10-16).** No beat task, CLI command or
migration deletes rows from this table, and that is the design, not a gap to fill later. Volume is a
handful per subscriber per month, the table is the only record of which Stripe events changed a
plan, and the ordering watermark is read from it, so pruning would also weaken the stale-event
check. Changing this needs a new version of this entry. The table has no `user_id`, so account deletion
leaves its rows; it holds only Stripe's opaque ids. `account_service` lists it among the tables that
belong to nobody (`GLOBAL_TABLES`), and `safety` adds it to `tests/safety/_tenant.py::UNOWNED_TABLES`
in the same change.

**Account deletion removes the link to the person.** `delete_user_account` reads the user's
`subscriptions.stripe_customer_id` values **before** it deletes their `subscriptions` rows, then sets
`stripe_customer_id = NULL` on every `stripe_webhook_events` row carrying one of them (an `UPDATE`,
never a `DELETE`). The rows, the dedupe on `stripe_event_id` and the retention decision stay intact;
only the pseudonymous link to a deleted person goes. A later event for that customer finds no
subscription and is logged `webhook_subscription_not_found`, as today.

Required behaviour tests (`backend` unit, `qa` integration on Postgres): replay of an applied event
is a no-op; replay after a failed first attempt applies; a stale `updated` after a newer one is
ignored and recorded `stale`; two concurrent deliveries of one id apply once; two concurrent
different events for one customer end in the newer state; an event with no customer is applied and
compares with no other row; account deletion nulls the customer id on that customer's rows and
deletes none; no Redis call on any path.
`services/app/tests/contracts/test_stripe_webhook_events_contract.py` pins the table, the
Redis-free service, the lock-before-watermark order, the customer-less skip and the deletion
update.

### core.login-throttle-metrics v1

A counter for the auth throttle's Redis being unreachable (M34-S3-BACKEND-012). Provider:
`backend` — `app/core/login_throttle.py` (defines it) and `app/core/rate_limit.py` (also
increments it). Consumer: whoever reads `/metrics` (alert rules are `devops`').

```python
LOGIN_THROTTLE_UNAVAILABLE = Counter(
    "studyaio_login_throttle_unavailable_total",
    "Auth throttle store unreachable, by operation.",
    ["action"],
)
```

`action` is exactly one of four values; never an email, a key or a path:

| `action` | Where | What the caller gets |
|---|---|---|
| `read` | `login_throttle.apply_delay` could not read the failure count | login proceeds with no delay (fails open) |
| `record` | `login_throttle.record_failure` could not count a failure | the failure is not counted (fails open) |
| `clear` | `login_throttle.clear` could not reset the count | nothing visible |
| `limit` | the rate limiter's store failed on a fail-closed path (`FAIL_CLOSED_PREFIXES`: `/api/auth/`, and `/api/waitlist` per `api.waitlist v1`) | `503` with `Retry-After: 5` (fails closed) |

Incremented once per occurrence, next to the existing `login_throttle_unavailable` and
`rate_limit_store_down_failing_closed` log lines, which stay. The limiter's fail-open branch on
every other path is not counted here. Exported on `/metrics` from the default registry.
`services/app/tests/contracts/test_login_throttle_metrics_contract.py` checks the definition and
drives each `action` against a store that raises.

### api.onboarding v1

Server-side first-run status, the source the dashboard checklist reads (M34-S3-BACKEND-012).
Provider: `backend` — `app/services/onboarding_service.py`, `app/api/onboarding.py`; `data` — one
column on `users`, one Alembic revision. Consumer: `frontend` (`FirstRunChecklist`, which today
derives the same steps from three queries and keeps dismissal in `localStorage`).

| Method | Path | Body / query | Result |
|---|---|---|---|
| `GET` | `/api/onboarding` | none | `200` `OnboardingResponse` |
| `PATCH` | `/api/onboarding` | `{checklist}` | `200` `OnboardingResponse`; `422` for a value outside `ONBOARDING_CHECKLIST_STATES` |

`OnboardingResponse` = `{phase, steps: {upload, summary, check_in}, summary_target: {course_id,
course_code, week} | null, checklist, visible}`. Both routes require a caller
(`get_current_user_or_default`); neither spends AI or takes an id.

Storage: `users.onboarding_checklist` `String(20)`, NOT NULL, server default `'auto'`, so existing
users backfill to `auto` without a data migration. It is the only stored state; everything else is
derived on read, per caller, with every query filtered on the caller (floor 1):

- `uploaded`: the caller has at least one `lecture_artifacts` row, any status.
- `summary_target`: the caller's first summary in a non-archived course, ordered by course code
  then week (`summaries` joined to `courses` on `courses.user_id`).
- `summary_read`: the caller has a `summary_viewed` usage event (`services.usage v1`, already sent
  by the summary view).
- `check_in_done`: the caller has a `flashcard_reviews` row (filtered on
  `flashcard_reviews.user_id`), or a `quiz_attempts` row of their own. `quiz_attempts` carries
  `user_id` (M35-R010), so that branch filters on `quiz_attempts.user_id == caller` directly, as a
  top-level `AND` term of its `WHERE`, with no join through `quiz_questions` to `courses`. A
  `user_id` elsewhere in the query (a join to `courses.user_id`, or one arm of an `OR`) does not
  scope it. An unscoped `EXISTS` on `quiz_attempts` would light one user's checklist from another
  user's activity.

`set_checklist` writes only the caller's row: one Core `update(User).where(User.id == user_id)`
setting `onboarding_checklist`, keyed on `users.id` and nothing else (`users` is not swept by the
route-scoping guard, so the key is this entry's to state), then returns `get_status` for the same
`user_id`. The route passes the caller's id, never a request-supplied one; `backend`'s unit test
asserts that key on the mock (`await_args.kwargs["user_id"]`), not only the status code.

```python
ONBOARDING_CHECKLIST_STATES = ("auto", "dismissed", "pinned")
ONBOARDING_PHASES = ("new", "processing", "has_summary", "done")
ONBOARDING_STEP_STATUSES = ("done", "active", "locked")


@dataclass(frozen=True)
class SummaryTarget:
    course_id: str
    course_code: str
    week: int


@dataclass(frozen=True)
class OnboardingStatus:
    phase: str
    upload: str
    summary: str
    check_in: str
    summary_target: SummaryTarget | None
    checklist: str
    visible: bool


def derive_status(
    *,
    uploaded: bool,
    summary_target: SummaryTarget | None,
    summary_read: bool,
    check_in_done: bool,
    checklist: str,
) -> OnboardingStatus: ...


async def get_status(session: AsyncSession, *, user_id: str) -> OnboardingStatus: ...


async def set_checklist(
    session: AsyncSession, *, user_id: str, checklist: str
) -> OnboardingStatus: ...
```

`derive_status` is the UI's `deriveOnboarding` moved server-side: a check-in finishes the checklist
whichever door the user came through, and a summary target unlocks both later steps. `visible` is
`checklist != "dismissed" and (phase != "done" or checklist == "pinned")`: `pinned` is the "show it
again" choice in settings, `dismissed` hides it. Worked examples (`set` is any `SummaryTarget`):

| uploaded | target | summary_read | check_in_done | checklist | phase | upload | summary | check_in | visible |
|---|---|---|---|---|---|---|---|---|---|
| no | none | no | no | auto | new | active | locked | locked | yes |
| yes | none | no | no | auto | processing | done | locked | locked | yes |
| yes | set | no | no | auto | has_summary | done | active | active | yes |
| yes | set | yes | no | auto | has_summary | done | done | active | yes |
| yes | set | no | yes | auto | done | done | done | done | no |
| yes | set | no | yes | pinned | done | done | done | done | yes |
| no | none | no | no | dismissed | new | active | locked | locked | no |
| no | none | no | yes | auto | done | done | done | done | no |

`services/app/tests/contracts/test_onboarding_contract.py` compares the block with the source, runs
the table through `derive_status`, checks the routes and the column, asserts that every statement
`get_status` issues carries the caller's id and that the `quiz_attempts` branch filters on
`quiz_attempts.user_id`, and that `set_checklist` and the `PATCH` route are keyed on the caller.

### api.waitlist v1

The open-beta waitlist: a public, unauthenticated submit and two admin routes (task BETA,
`docs/strategy.md` §11; decided in [ADR 0008](adr/0008-public-waitlist-surface.md)). Provider:
`backend` — `app/services/waitlist_service.py`, the routes (`app/api/waitlist.py`, or the admin
pair in `app/api/admin.py`), `app/core/rate_limit.py`, `app/core/exceptions.py`, `app/config.py`;
`data` — `models.waitlist-entries v1`. Consumers: `frontend` (landing page, admin waitlist tab),
`qa` (BETA-05), `safety` (BETA-06). The public hostname has no auth proxy (ADR 0008 amendment
(d)); the public reads and writes named here carry their own controls.

| Method | Path | Caller | Body / query | Result |
|---|---|---|---|---|
| `POST` | `/api/waitlist` | none (public) | `WaitlistJoinRequest` | `202` `{"status": "received"}`; `422`; `429`; `503` |
| `GET` | `/api/admin/waitlist` | `require_role("admin")` | `status`, `offset`, `limit` | `200` `WaitlistListResponse`; `422` |
| `POST` | `/api/admin/waitlist/{entry_id}/invite` | `require_role("admin")` | `WaitlistInviteRequest` | `201` `WaitlistInviteResponse`; `400`; `404`; `409`; `422` |
| `DELETE` | `/api/admin/waitlist/{entry_id}` | `require_role("admin")` | none | `204` (empty body); `404` |
| `POST` | `/api/waitlist/removal-requests` | none (public) | `WaitlistRemovalRequest` | `202` `{"status": "received"}`; `422`; `429`; `503` |

Nothing else is served under `/api/waitlist` or `/api/admin/waitlist`. Account deletion also removes
an entry (below, and `models.waitlist-entries v1`, Retention).

**Beta status: reused, no new endpoint.** `GET /api/auth/config` is already public
(`PUBLIC_BY_DESIGN` in `tests/unit/api/test_endpoint_authn_guard.py`) and already returns
`registration_mode` (`"open"`, `"invite"` or `"closed"`) and `invite_required` in
`AuthConfigResponse`. The landing page reads it unchanged: closed beta is
`registration_mode != "open"`, and then the page shows the "Closed beta" marker and the waitlist
form; under `"open"` it may offer sign-up instead (`frontend`'s choice). This contract adds no field
to `AuthConfigResponse`. It is one of the unauthenticated landing reads, alongside
`POST /api/waitlist`, `/` and the SPA's static assets.

**`POST /api/waitlist`.** `WaitlistJoinRequest` is a Pydantic model with
`model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")`, so every string is trimmed
**before** its length is checked, and an unknown field is `422`.

| Field | Type | Required | Max (after trim) | Normalisation |
|---|---|---|---|---|
| `email` | `EmailStr` | yes | 254 | `app.core.utils.normalize_email` (trim, lowercase the whole address) |
| `name` | `str \| None` | no | 100 | trimmed; `""` becomes `None` |
| `institution` | `str \| None` | no | 200 | trimmed; `""` becomes `None` |
| `field_of_study` | `str \| None` | no | 100 | trimmed; `""` becomes `None` |
| `website` | `str \| None` | no | 200 | honeypot, see below |

- **Honeypot.** The landing page renders `website` visually hidden, `aria-hidden="true"`,
  `tabindex="-1"` and `autocomplete="off"`, so no person fills it. A non-empty value (after trim)
  means a bot: nothing is written, and the response is the same `202` and body as every other
  accepted submission, so the bot learns nothing. It is a schema field, not an unknown one, so it
  never earns a `422`.
- **One answer for new, duplicate and honeypot (no enumeration).** Every submission that passes
  validation gets `202` with exactly the body `{"status": "received"}` and no field or header that
  varies by outcome (`date` and `x-request-id` differ on every response, whatever the outcome). A caller cannot tell a new address from one already listed, already invited
  or already registered.
- **First write wins.** The service writes with one
  `INSERT … ON CONFLICT (email) DO NOTHING RETURNING id`. A duplicate updates nothing, so a
  stranger who knows someone's address cannot overwrite the name or institution that person gave.
  New and duplicate are both one statement, so their latency does not differ by a query.
- **Validation errors** are FastAPI's standard `422` `{"detail": [{"loc", "msg", "type", …}]}`:
  missing or malformed `email`, a field over its maximum, an unknown field. Validation looks at the
  request alone, never at stored rows, so a `422` says nothing about who is listed.
- **Rate limit, per client network.** `@limiter.limit(lambda: settings.rate_limit_waitlist,
  key_func=waitlist_client_key)` on the route, with
  `settings.rate_limit_waitlist: str = "5/minute;30/hour"` (env `RATE_LIMIT_WAITLIST`). The key is
  `waitlist_client_key` (below): the address for IPv4, the /64 for IPv6. Every attempt that reaches
  the handler counts, whatever its outcome. Over the limit the answer is `429` with the app-wide
  slowapi body `{"error": "Rate limit exceeded: <limit>"}` and no `Retry-After` (the limiter's
  headers are off app-wide; the page says "try again in a minute").
- **Global ceiling (`safety` BETA-06 A2(b), user decision 2026-12-05).** A second limit on the same
  route, `@limiter.limit(lambda: settings.rate_limit_waitlist_global,
  key_func=waitlist_global_key)`, with `settings.rate_limit_waitlist_global: str =
  "200/hour;2000/day"` (env `RATE_LIMIT_WAITLIST_GLOBAL`) and `waitlist_global_key(request) ->
  WAITLIST_GLOBAL_KEY`, the constant `"waitlist:global"`, so every caller on the internet shares one
  bucket. It counts the same attempts as the per-network limit (valid requests that reach the
  handler; a `422` is not counted). Why these values: a closed beta announced to a few courses
  expects tens of sign-ups a day, and a busy launch hour stays well under 200. The cap bounds what a
  botnet with many /64s can write to at most 2,000 rows a day, every one of which an admin can delete.
  The cost is availability: a flood that spends the cap also turns real visitors away until the
  window moves. That is accepted, because the waitlist is not critical and nothing is lost (the
  visitor retries later). When it trips, the visitor gets the same `429`
  `{"error": "Rate limit exceeded: 200 per 1 hour"}` as for the per-network limit. The page does not
  tell the two apart: for any `429` it says "We're getting a lot of requests right now. Please try
  again later." Both settings are strings in `limits` syntax and may only be tightened by
  configuration without a contract change.
- **`waitlist_client_key(request: Request) -> str`** (in `app/core/rate_limit.py`; `safety` A2(c)).
  The per-network key for both public waitlist routes, and for no other route; the limiter's
  default `key_func` stays `get_remote_address`. Exact behaviour:
  1. `host = get_remote_address(request)`, i.e. `request.client.host` as uvicorn's proxy-header
     layer resolved it. The function reads no header itself (no `X-Forwarded-For`, no `Forwarded`,
     no `X-Real-IP`).
  2. A zone suffix is dropped: `host = host.split("%", 1)[0]`.
  3. Parse with `ipaddress.ip_address(host)`. On `ValueError`, return the host string unchanged
     (in-process test clients report names such as `testclient`).
  4. IPv4: return `str(addr)`, the address unchanged.
  5. IPv6 with `addr.ipv4_mapped` set (`::ffff:a.b.c.d`): return `str(addr.ipv4_mapped)`, so a
     mapped client shares the bucket of its IPv4 address.
  6. Any other IPv6: return `str(ipaddress.IPv6Network((addr, 64), strict=False))`, the
     compressed network with its prefix, e.g. `2001:db8:abcd:12::/64`. Every address in one /64
     shares one bucket.

  Examples: `203.0.113.9` → `203.0.113.9`; `2001:db8:abcd:12:1:2:3:4` and `2001:db8:abcd:12::99`
  → `2001:db8:abcd:12::/64`; `2001:db8:abcd:13::1` → `2001:db8:abcd:13::/64`;
  `::ffff:203.0.113.9` → `203.0.113.9`; `fe80::1%eth0` → `fe80::/64`; `testclient` →
  `testclient`. The access log keeps recording the full `client_ip`; only the limiter key is
  widened.
- **Limiter store unreachable: fail closed.** `FAIL_CLOSED_PREFIXES` in `app/core/rate_limit.py`
  becomes `("/api/auth/", "/api/waitlist")`, so an outage answers `503`
  `{"detail": "Service temporarily unavailable. Please retry shortly."}` with `Retry-After: 5`
  (the existing `RateLimiterUnavailableError` handler) and increments
  `studyaio_login_throttle_unavailable_total{action="limit"}` (`core.login-throttle-metrics v1`).
  Why closed: the route is public, writes a row for any internet caller, and has no account, no
  captcha and no second throttle, so the per-IP limit is its only brake. Failing open would let a
  flood write without bound for as long as the store is down. Failing closed costs a visitor a
  retry of a non-critical form a few seconds later. `/api/auth/` already makes the same trade for
  the same reason. `/api/admin/waitlist` does not match the prefix and keeps the fail-open default.
  `/api/waitlist/removal-requests` matches the prefix, and the global ceiling is checked by the
  same limiter, so every waitlist limit fails closed with no new code.
- **Logging.** One structlog event per submission, `waitlist_submission`, with `outcome` only. No
  log line in the route or the service carries the email, name, institution, field of study or
  honeypot value, on any path, errors included; the access log keeps its usual method, path,
  status and client address, never the body. `redact_emails` stays as defence in depth, not as the
  mechanism. The client address is **not** stored in the table.
- **What is kept beyond the form (`safety` A3; for the page's privacy line).** The table stores
  only the form fields, the status, the invite link and the timestamps above. Separately,
  `AccessLogMiddleware` logs every request's method, path, status, duration, time and client
  address (`client_ip`), and the reverse proxies in front log the same for the requests they pass. No
  retention period for these logs is documented for the self-hosted deployment, so the page must
  not promise one: it says the server and proxy logs record the IP address and time of each
  request, to prevent abuse. Suggested copy: "The waitlist stores only what you enter here. Our
  server and proxy logs also record your IP address and the time of your request, to prevent
  abuse." If the operator later documents a log retention period, the copy may name it.

**`POST /api/waitlist/removal-requests`** (user decision 2026-12-05: a form in the app instead of a
contact address). A visitor asks for their entry to be removed. The route never deletes anything
and never says whether the address is listed: it records a request an admin acts on with the
existing `DELETE /api/admin/waitlist/{entry_id}`.

- Body `WaitlistRemovalRequest`, `model_config = ConfigDict(str_strip_whitespace=True,
  extra="forbid")`: `email: EmailStr` (max 254 after trim, normalised with `normalize_email`) and
  the honeypot `website: str | None` (max 200; blank becomes `None`). Anything else is `422`.
- Every valid request gets `202` with exactly `{"status": "received"}` (the same constant as the
  submit), whatever happened: entry flagged, already flagged, no such entry, or honeypot. No
  header varies by outcome.
- The route calls `waitlist_service.request_removal(session, email=…, honeypot=…)` for every valid
  request, then commits. The service issues **one** statement: `UPDATE waitlist_entries SET
  removal_requested_at = now(), updated_at = now() WHERE email = :email AND removal_requested_at
  IS NULL`. An unknown address therefore writes nothing: no row, no table, no log line holds the
  address of someone who is not on the list. The first request's time is kept; a repeat changes
  nothing. A non-blank honeypot issues no statement. Outcomes: `flagged` (one row updated),
  `no_change` (none: unknown address or already flagged, deliberately not told apart, so the
  service does not even learn which), `honeypot`.
- Rate limit: `@limiter.limit(lambda: settings.rate_limit_waitlist_removal,
  key_func=waitlist_client_key)`, `settings.rate_limit_waitlist_removal: str = "3/minute;10/hour"`
  (env `RATE_LIMIT_WAITLIST_REMOVAL`), tighter than the submit because a person needs it once.
  It is not under the global ceiling: it inserts nothing, so it cannot grow the table, and it is
  bounded per network. The `429` and `503` (fail closed, same prefix) are as for the submit.
- **Griefing is accepted.** Anyone who knows an address can flag its entry. Nothing is deleted
  without an admin acting, and the admin sees the flag next to the entry, so a false flag costs at
  most an admin's look. A flag does not change the entry's status, block its invite, or reach the
  visitor. There is no route to clear a flag; an admin who judges a flag false simply leaves the
  entry. The flag goes when the entry goes.
- Logging: one event `waitlist_removal_request` with `outcome` only; no address, on any path.
- **The landing page** shows a small "Remove me from the waitlist" section below the form (a
  disclosure or a short second form, not a `mailto:` link and not an email address). It has an
  email field and the same hidden `website` honeypot, posts to this route, and on `202` shows one
  fixed message whatever the outcome: "If that address is on the waitlist, it will be removed."
  On `429` and `503` it shows the same messages as the submit form.
- `safety`: this is the third unauthenticated landing route. It is classified in
  `tests/safety/test_beta_public_surface.py` (`LANDING_ROUTES`, its response fields
  `{"status"}`, the limit and key pins). The public hostname has no auth proxy (ADR 0008
  amendment (d)), so the route's own limits and constant response are its controls. `backend` adds it to `PUBLIC_BY_DESIGN` in the unit authn
  guard.
**Metrics** (defined in `app/services/waitlist_service.py`, default registry, exported on
`/metrics`; label values are exactly the listed literals, never an address or an id):

| Metric | Type | Labels | When |
|---|---|---|---|
| `studyaio_waitlist_submissions_total` | Counter | `outcome` ∈ `WAITLIST_SUBMIT_OUTCOMES` | once per `submit` call |
| `studyaio_waitlist_submit_seconds` | Histogram | none | once per `submit` call, wall time of the call |
| `studyaio_waitlist_invites_total` | Counter | `outcome` ∈ `WAITLIST_INVITE_OUTCOMES` | once per admin invite that reaches the service (`404` and `422` are not counted) |
| `studyaio_waitlist_deletions_total` | Counter | `reason` ∈ `WAITLIST_DELETION_REASONS` | by the number of rows deleted, inside `delete_entry` (`admin`) and `delete_by_email` (`account_deletion`); a delete that matches nothing does not count |
| `studyaio_waitlist_removal_requests_total` | Counter | `outcome` ∈ `WAITLIST_REMOVAL_OUTCOMES` | once per `request_removal` call |

**`GET /api/admin/waitlist`.** Query `status: Literal["waiting", "invited"] | None = None`,
`removal_requested: bool | None = None` (`true`: only flagged entries, `removal_requested_at IS NOT
NULL`; `false`: only unflagged; absent: all), `offset: int = 0` (`ge=0`), `limit: int = 50` (`ge=1, le=100`); anything else is `422`. Ordered
oldest first, `created_at ASC, id ASC`: a queue is served in arrival order. Response
`WaitlistListResponse = {entries: list[WaitlistEntryResponse], total: int, offset: int, limit: int}`,
where `total` counts every row matching the filter. `WaitlistEntryResponse` is exactly:

| Field | Type | Source |
|---|---|---|
| `id` | `str` | `waitlist_entries.id` |
| `email` | `str` | the normalised address |
| `name` | `str \| None` | |
| `institution` | `str \| None` | |
| `field_of_study` | `str \| None` | |
| `status` | `str` | `waiting` or `invited` |
| `invite_id` | `str \| None` | FK to `invite_codes.id` |
| `invited_at` | `datetime \| None` | |
| `invite_accepted_at` | `datetime \| None` | `invite_codes.accepted_at` of the linked invite (the person registered) |
| `removal_requested_at` | `datetime \| None` | when a removal was first requested for this address, or `null` |
| `created_at` | `datetime` | |

Admins see the email and name; nobody else does, and no other route returns a waitlist row.

**`POST /api/admin/waitlist/{entry_id}/invite`.** Body `WaitlistInviteRequest =
{expires_in_days: int | None = Field(default=14, ge=1, le=365), note: str | None =
Field(default=None, max_length=200)}`, the bounds of `InviteSendRequest`; the address is the
entry's, never the body's. The service locks the entry (`SELECT … FOR UPDATE`), refuses one that is
not `waiting`, mints the invite through **`invite_service.create_email_invite`** (called as a module
attribute, `created_by` = the admin's id, `email` = the entry's) and sets `status = "invited"`,
`invite_id = minted.invite.id`, `invited_at = now`, all in the request's transaction. The route then
does what `POST /api/admin/invites/send` does: builds
`{app_base_url}/register?invite=<quote_plus(raw_token)>`, **commits before sending**, calls
`email_service.send_invite`, calls `invite_service.mark_invite_sent` and commits again only when
the send succeeded, and never fails the request over email.

- `201` `WaitlistInviteResponse = {entry: WaitlistEntryResponse, invite: InviteResponse,
  invite_url: str, email_sent: bool}`, with `InviteResponse` the existing admin schema.
  `invite_url` is returned whether or not the email went out, so the admin can pass it on by hand;
  this response is the only time the raw token exists.
- **Email failure** is still `201`, with `email_sent: false`. The invite and the entry's `invited`
  status are kept, `invite_codes.sent_at` stays NULL, the log line is
  `invite_email_delivery_failed` with `invite_id` only, and the counter is
  `studyaio_waitlist_invites_total{outcome="not_sent"}`. A sent one counts `outcome="sent"`.
- **Second call (idempotency).** An entry whose status is `invited` is refused **`409`** with the
  top-level body `{"detail": "This waitlist entry has already been invited.", "code":
  "waitlist_already_invited", "invite_id": <str | null>}`, and no invite is minted. The first link
  cannot be shown again (only its hash is stored); to reissue it the admin uses the existing
  `POST /api/admin/invites/{invite_id}/resend`. Two concurrent calls serialise on the row lock, so
  exactly one mints. Counted `outcome="already_invited"`.
- `404` `{"detail": "Waitlist entry not found"}` for an unknown id. `400` with the message for an
  `InviteError` from the invite service. `401`/`403` from `require_role("admin")`.
- Logs: `waitlist_invited` with `entry_id` and `invite_id`; never the address, the token or the URL.

**`DELETE /api/admin/waitlist/{entry_id}`.** Deletes one entry, whatever its status: a `waiting`
entry and an `invited` one alike, so an erasure request can always be met (user decision,
2026-12-05). The route calls `waitlist_service.delete_entry(session, entry_id)` and commits.

- `204` with an empty body when a row was deleted; `404` `{"detail": "Waitlist entry not found"}`
  when none matched (including a second call for the same id). `401`/`403` from
  `require_role("admin")`.
- **The linked invite is left alone.** Deleting the entry touches no `invite_codes` row: an invite
  already sent stays redeemable until it expires, is accepted, or an admin revokes it through the
  existing `DELETE /api/admin/invites/{invite_id}` (which revokes, never deletes). The admin UI offers that as a separate
  action; it is not a side effect of the delete.
- One statement: `DELETE FROM waitlist_entries WHERE id = :entry_id`. No soft delete: the purpose
  is erasure.
- Log `waitlist_entry_deleted` with `entry_id` and `reason="admin"` only; counter
  `studyaio_waitlist_deletions_total{reason="admin"}`.

**Account deletion.** `account_service.delete_user_account` deletes the entry whose `email` equals
the deleted user's normalised email, by calling
`waitlist_service.delete_by_email(session, email, reason="account_deletion")` **before** it deletes
the `users` row (it reads the user's email first) and **in the same transaction**: it does not
commit, the caller commits once for the whole account. It stays in `GLOBAL_TABLES`, so the generic
per-table loop skips it; this call is the only way account deletion touches the table. Nothing is
deleted when no entry matches; the linked invite is left as above. Counted
`studyaio_waitlist_deletions_total{reason="account_deletion"}`, logged `waitlist_entry_deleted` with
`reason` only (no address, no user id needed beyond the existing `user_account_deleted` line).

```python
WAITLIST_STATUSES = ("waiting", "invited")
WAITLIST_SUBMIT_OUTCOMES = ("created", "duplicate", "honeypot")
WAITLIST_INVITE_OUTCOMES = ("sent", "not_sent", "already_invited")
WAITLIST_DELETION_REASONS = ("admin", "account_deletion")
WAITLIST_REMOVAL_OUTCOMES = ("flagged", "no_change", "honeypot")
WAITLIST_ACCEPTED_BODY = {"status": "received"}
WAITLIST_HONEYPOT_FIELD = "website"
WAITLIST_EMAIL_MAX = 254
WAITLIST_NAME_MAX = 100
WAITLIST_INSTITUTION_MAX = 200
WAITLIST_FIELD_OF_STUDY_MAX = 100


@dataclass(frozen=True)
class WaitlistInvite:
    entry: WaitlistEntry
    minted: MintedInvite


async def submit(
    session: AsyncSession,
    *,
    email: str,
    name: str | None = None,
    institution: str | None = None,
    field_of_study: str | None = None,
    honeypot: str | None = None,
) -> str: ...


async def list_entries(
    session: AsyncSession,
    *,
    status: str | None = None,
    removal_requested: bool | None = None,
    offset: int = 0,
    limit: int = 50,
) -> tuple[list[WaitlistEntry], int]: ...


async def invite_entry(
    session: AsyncSession,
    entry_id: str,
    *,
    created_by: str,
    expires_in_days: int | None = 14,
    note: str | None = None,
) -> WaitlistInvite | None: ...


async def delete_entry(session: AsyncSession, entry_id: str) -> bool: ...


async def delete_by_email(session: AsyncSession, email: str, *, reason: str) -> int: ...


async def request_removal(
    session: AsyncSession,
    *,
    email: str,
    honeypot: str | None = None,
) -> str: ...
```

- `submit` receives the validated values as keywords, `website` passed as `honeypot`; the route
  calls it for every valid request, honeypot hits included, so each one is counted. It normalises
  `email` with `normalize_email` again (defence against a caller that skips the schema), maps blank optionals to `None`, returns
  `"honeypot"` without touching the session when `honeypot` is non-blank, and otherwise returns
  `"created"` or `"duplicate"` from the single `ON CONFLICT DO NOTHING` insert. It does not commit;
  the route does.
- `list_entries` loads each entry's linked invite with it (for `invite_accepted_at`) and returns the
  page and the filtered total.
- `invite_entry` returns `None` for an unknown id and raises
  `app.core.exceptions.WaitlistAlreadyInvitedError(invite_id: str | None)` (a `StudyAIOError`
  carrying an `invite_id` attribute) for an entry that is not `waiting`. The route maps it to the
  `409` above; it must not reach the generic `StudyAIOError` `500` handler.
- `delete_entry` issues one `DELETE` on `waitlist_entries` keyed on `id`, returns whether a row
  went, and does not commit. `delete_by_email` normalises `email` with `normalize_email`, issues one
  `DELETE` keyed on `email`, returns the row count and does not commit; `reason` is one of
  `WAITLIST_DELETION_REASONS`. Neither touches `invite_codes`.
- The routes import the service as a module (`from app.services import waitlist_service`), so tests
  patch `app.services.waitlist_service.<fn>`, as the other routers do.

`services/app/tests/contracts/test_waitlist_contract.py` compares the block with the source; checks
the route table and each route's caller; drives the public route for the identical answer, the
normalisation, the limits, the honeypot, the `429` and log silence; drives the service for the
single `ON CONFLICT DO NOTHING` insert, the row lock and the reuse of `create_email_invite`; drives
the admin routes for the response shapes, the `409`, the `204`/`404` delete and the untouched
invite; drives `delete_user_account` for the same-transaction delete by the user's email; and pins
the fail-closed prefix, the config defaults and the five metrics; drives the removal-request route
for the constant answer and the service for its single flag-only `UPDATE`; checks
`waitlist_client_key` against the examples above; and drives the global ceiling and the shared
/64 bucket through the app.

### models.waitlist-entries v1

The table behind `api.waitlist v1`. Provider: `data` — `app/models/waitlist_entry.py`
(`WaitlistEntry`, registered in `app/models/__init__.py`) and one Alembic revision (up, down, up
tested). Consumers: `backend` (`waitlist_service`, `account_service`), `safety`.

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | `String(36)` | no | primary key, `default=generate_id` (UUID7) |
| `email` | `String(255)` | no | normalised (`normalize_email`); unique index `ix_waitlist_entries_email` |
| `name` | `String(100)` | yes | |
| `institution` | `String(200)` | yes | |
| `field_of_study` | `String(100)` | yes | |
| `status` | `String(20)` | no | server default `'waiting'`; check constraint `ck_waitlist_entries_status`: `status IN ('waiting', 'invited')` |
| `invite_id` | `String(36)` | yes | FK `invite_codes.id` `ON DELETE SET NULL`; index `ix_waitlist_entries_invite_id` |
| `invited_at` | `DateTime(timezone=True)` | yes | set together with `status = 'invited'` |
| `removal_requested_at` | `DateTime(timezone=True)` | yes | first removal request for this address (`api.waitlist v1`); index `ix_waitlist_entries_removal_requested_at` |
| `created_at` | `DateTime(timezone=True)` | no | |
| `updated_at` | `DateTime(timezone=True)` | no | `onupdate` |

Plus the index `ix_waitlist_entries_status_created_at` on `(status, created_at)` for the admin list,
and a relationship `invite: Mapped["InviteCode | None"]` on the model. No `user_id`, no client
address, no user agent, no free text beyond the three optional fields: the row holds what the
visitor typed and our decision, nothing else. The email column is wider than the request's 254 to
match `users.email` and `invite_codes.email`.

**Not user-owned, and why floor 1 still holds.** An entry is written before any account exists and
belongs to no user, so there is no `user_id` to scope on. Floor 1 governs *authenticated* endpoints
returning or mutating *another user's* rows. The public route only inserts and answers a constant,
so it returns no row at all; the only routes that read or change a row are admin-only
(`require_role("admin")`), the same scope as `invite_codes`. The table's one foreign key points at
`invite_codes`, itself unowned, so the schema closure in
`tests/safety/_tenant.py::user_owned_tables` does not pull it in. In the same change as the model,
`safety` adds `waitlist_entries` to `tests/safety/_tenant.py::UNOWNED_TABLES` and `backend` adds it
to `account_service.GLOBAL_TABLES`, each with a comment naming this entry, or
`test_floor1_every_table_is_classified` and the account-deletion classifier fail.

`removal_requested_at` is added to revision `e5a7c9b1d3f4` in place (it is not on `main` yet, so
no second revision): column, index, and the matching `downgrade`. A visitor's removal request sets
it only on an existing row; nothing is ever inserted for an address that is not listed.

**Retention (user decision, 2026-12-05).** An entry is kept after its invite is sent and after the
person registers (`invite_accepted_at` is the funnel's record). Exactly two paths delete a row, and
nothing else does (no beat task, CLI command or migration):

1. `DELETE /api/admin/waitlist/{entry_id}`, an admin acting on a request, for an entry in either
   status (`api.waitlist v1`);
2. account deletion, which deletes the entry carrying the deleted user's normalised email in the
   same transaction (`waitlist_service.delete_by_email`, `reason="account_deletion"`).

Neither deletes or revokes the linked invite. If the linked invite row is ever deleted,
`invite_id` becomes NULL and the status stays `invited`.

**Floor 4 (user data is never lost) is not engaged.** A waitlist entry is neither an upload nor
generated content: it is what a visitor typed before having an account. `WaitlistEntry` is not in
`CONTENT_MODELS` of `tests/safety/test_floor4_user_data_never_lost.py`, and should not be. The
account-deletion path is in any case the floor's one explicit exception. `safety` confirms both
in BETA-06.

### api.oauth-redirect-and-calendar-webhook v1

Two unauthenticated routes and what they promise (BETA-REC-3, merged at `3c8a73f`). Provider:
`backend` — `app/api/auth.py::oauth_redirect`, `app/api/calendar_sync.py::webhook`,
`app/services/gcal_service.py` (`channel_token_for`, `verify_channel_token`). Consumers: any
future watch registration, `qa`, `safety`. Recorded after implementation.

**`GET /api/auth/oauth/{provider}`.**

1. **Config before state.** Unknown provider: `400`. Then the authorize URL is built, which
   checks the provider is configured (`400` if not), and only then is the state stored in Redis
   and mirrored into the state cookie. A refused request writes nothing.
2. **Limit.** `10/minute` per client address (`429`). The route is under `/api/auth/`, so it
   fails closed with `503` when the limiter store is unavailable (`app/core/rate_limit.py`).

**`POST /api/calendar/webhook`.**

1. **Channel token.** `X-Goog-Channel-Id` missing: `400`. Otherwise `X-Goog-Channel-Token` must
   equal `channel_token_for(channel_id)`, compared in constant time, before any lookup. Missing or
   wrong: `401`, no read of `calendar_syncs`, no pull, the same answer whether or not the sync
   exists; counted and logged `gcal_webhook_rejected` with `reason` only. Valid: `200` and
   `handle_gcal_webhook` (pull for that sync; the "Unreadable calendar token" rules in
   `models.secrets-at-rest` apply).
2. **Token.** Stateless: HMAC-SHA256 of the sync id, keyed with HMAC(JWT secret, `gcal-channel-v1`).
   Nothing is stored. Rotating the JWT secret invalidates every channel token.
3. **Watch registration (none exists today, so every call is rejected).** Any code that registers
   a Google watch channel MUST use the sync id as the channel `id` and pass
   `channel_token_for(sync_id)` as the channel `token`, and MUST re-register every channel after
   a JWT-secret rotation. Changing the label or the key derivation is a v2 of this contract.

Pinned by `tests/unit/api/test_auth_oauth.py` (`test_redirect_*`),
`tests/unit/api/test_calendar_sync.py` (`test_webhook_*`, `test_token_*`) and
`tests/integration/test_calendar_sync.py`.

## Change log

The `Contract` column holds the name from that contract's `###` heading in Current.

| Date | Contract | Version | Change | Task |
|---|---|---|---|---|
| 2026-10-04 | agents.AgentAdapter | v1 | Recorded as-built: 7 abstract methods, `stream_answer`, metering and output-language members, `get_agent`, 13 data types, 5 backends, 12 direct consumers. No code changed. | M31-S1-ARCH-001 |
| 2026-10-04 | agents.AgentAdapter | v1 | Floor-3 open question closed by reference to ADR 0003, which enumerates the five request-time `get_agent` call sites. Interface unchanged, so no version bump. | M31-S1-ARCH-006 |
| 2026-10-09 | core.clock | v1 | New contract, recorded before implementation: five functions, `user_settings.timezone` as the zone source, `None`/invalid → UTC. Contract test committed red. | M32-S2-ARCH-033 |
| 2026-10-11 | api.ai-consent | v1 | New contract, recorded before implementation: consent endpoint, `ai_consent_required` on the profile, 403 `ai_consent_required` gate, email-free logs. | M33-S1-BACKEND-017 |
| 2026-10-11 | api.ai-consent | v1 | Additive: `ai_consent_version` (current required version) on `UserProfileResponse`. | M33-S1-BACKEND-036 |
| 2026-10-11 | api.ai_feedback | v1 | New contract, recorded before implementation: vote upsert/delete/list, admin aggregate at `/admin/ai-feedback`. | M33-S1-BACKEND-015 |
| 2026-10-11 | services.usage | v1 | New contract, recorded before implementation: allowlisted never-raising `record`, view-event endpoint, admin retention readout. | M33-S1-BACKEND-016 |
| 2026-10-12 | services.usage | v1 | Pending additive: `study_plan_built` and `targeted_generation_requested` server events; `plan_split` in the admin retention readout. | M33-S2-ARCH-018 |
| 2026-10-12 | services.weakspot | v1 | New contract, recorded before implementation (ADR 0007, Proposed): scoring formula and constants, plan, diagnostic, targeted-generation request. Contract test written red. | M33-S2-ARCH-018 |
| 2026-10-12 | api.weak-spots | v1 | New contract, recorded before implementation: heatmap, diagnostic, targeted request/status, tonight's plan and refresh. Contract test written red. | M33-S2-ARCH-018 |
| 2026-10-12 | pipeline.targeted_generation | v1 | New contract, recorded before implementation: worker task, `GenerationFocus`, additive `focus` keyword (bumps `agents.AgentAdapter` to v2 on implementation). Contract test written red. | M33-S2-ARCH-018 |
| 2026-10-12 | models.weakspot | v1 | New contract, recorded before implementation: `study_plans`, `targeted_generations`, provenance columns, attempts index. Contract test written red. | M33-S2-ARCH-018 |
| 2026-10-15 | agents.AgentAdapter | v2 | Additive: trailing `focus: GenerationFocus \| None = None` on `generate_flashcards` and `generate_quiz`, new `GenerationFocus` data type (14 types), `pipeline/targeted_task.py` added as a consumer (13 direct). v1 callers unaffected: `focus` defaults to `None`, which is v1 behaviour. No new request-time `get_agent` site; ADR 0003 unchanged. | M33-S2-ARCH-052 |
| 2026-10-15 | api.weak-spots | v1 | Additive as built: `error_code` on `TargetedGenerationResponse`, `items` on the diagnostic, `GET /api/study/items`, `origin`/`focus_topic` on card and quiz payloads, `plan_split` on the retention readout. | M33-S2-BACKEND-020 |
| 2026-10-15 | api.study-items | v1 | New contract, recorded before implementation: manual create, archive-and-copy edit, soft delete of flashcards and quiz questions; `origin="user"`. | M33-S3-BACKEND-027 |
| 2026-10-15 | api.upload-placement | v1 | New contract, recorded before implementation: optional `course_code` + `week` on single and batch upload skip classification. | M33-S3-FRONTEND-028 |
| 2026-10-16 | models.third-party-tokens | v1 | New contract, recorded before implementation: `EncryptedText` column type over `secret_box` on the four OAuth/calendar token columns, read failure is `None`, rotation through `encrypt-user-secrets`, reversible re-encrypting migration. Contract test written red. | M34-S2-SEC-005 |
| 2026-10-16 | models.stripe-webhook-events | v1 | New contract, recorded before implementation: `stripe_webhook_events` (unique event id) replaces the Redis dedupe and ordering keys; claim, apply and commit in one transaction. Contract test written red. | M34-S2-SEC-008 |
| 2026-10-16 | api.study-items | v2 | `course_code` on card and quiz create is matched case-insensitively through `course_service.get_course_by_code_ci`, as upload placement does; exact case wins a tie; still never creates. Contract test written red. | M34-S3-BACKEND-012 |
| 2026-10-16 | core.login-throttle-metrics | v1 | New contract, recorded before implementation: `studyaio_login_throttle_unavailable_total{action}`, `read`/`record`/`clear` (fail open) and `limit` (fail closed). Contract test written red. | M34-S3-BACKEND-012 |
| 2026-10-16 | api.onboarding | v1 | New contract, recorded before implementation: `GET`/`PATCH /api/onboarding`, `users.onboarding_checklist`, pure `derive_status` with worked examples. Contract test written red. | M34-S3-BACKEND-012 |
| 2026-10-16 | api.ai_feedback | v2 | Additive: `qa_answer` target type, `qa_answers` table (no text), `answer_id` on `QAResponse`; study cards use the existing `flashcard`/`quiz_question` types. Contract test written red. | M34-S3-BACKEND-012 |
| 2026-10-16 | models.secrets-at-rest | v1 | Renamed from `models.third-party-tokens` before implementation and widened by user decision: `users.mfa_secret` (TOTP seed) joins the four token columns under the same `EncryptedText`, migration and rotation. An unreadable seed fails closed (refused like a wrong code, throttled, valueless `mfa_secret_unavailable` log, disable refused, recovery by backup code plus admin reset or by restoring the key). No ORM write-back of an unreadable value. Undecryptable log event renamed `secret_at_rest_undecryptable`. Contract test renamed and extended, red. | M34-S2-SEC-005 |
| 2026-10-16 | api.ai_feedback | v1 | The v2 recorded earlier today is withdrawn before implementation, by user decision: no `qa_answer` target type, no `qa_answers` table, no `QAResponse.answer_id` (no UI calls `/api/qa/ask`). Nothing in the interface changes, so the entry returns to v1 with a note that study cards use the existing `flashcard`/`quiz_question` types. Contract test reduced to green pins. | M34-S3-BACKEND-012 |
| 2026-10-16 | models.stripe-webhook-events | v1 | Retention made an explicit decision (user): rows are kept indefinitely; nothing prunes the table. No interface change. | M34-S2-SEC-008 |
| 2026-10-16 | models.secrets-at-rest | v1 | Amended before implementation with `safety`'s required changes (`docs/gates/M34/contracts-safety.md` C3-C7); no version bump, nothing is implemented. C3: `EncryptedText(*, column)` and a `column` field (no value) on `secret_at_rest_undecryptable`. C4: `upgrade` calls `secret_box.check_startup()` first and aborts on a multi-user instance with no key; single-user prints counts and the CLI instruction. C5: `downgrade` decrypts and narrows in one transaction, aborts with no key, on an undecryptable value or on a value longer than its narrowed width (1000 / 64), prints counts only; the revision docstring and `docs/security/` state it removes at-rest protection. C6: `hide_parameters=True` on every engine (`app/core/database.py`, `alembic/env.py`) is a precondition. C7: calendar rules named (refresh and persist on a `None` access token; both `None` raise `CalendarSyncError("reconnect required")`, logged with `sync_id` only; disconnect skips revoke on `None`; revoke sends `data=`). Contract test extended, red. | M34-S2-SEC-005 |
| 2026-10-16 | models.stripe-webhook-events | v1 | Amended before implementation with `safety`'s R2 and R4; no interface change. R2: per-customer `pg_advisory_xact_lock` before the watermark read; an event with no customer skips ordering. R4: account deletion nulls `stripe_customer_id` on that customer's rows, deleting none. Contract test extended, red. | M34-S2-SEC-008 |
| 2026-10-16 | api.onboarding | v1 | Amended before implementation per `safety`'s review: the `quiz_attempts` branch of `check_in_done` is scoped through `courses.user_id` (`quiz_attempts` has no `user_id`); `set_checklist` is one `update(User)` keyed on `users.id == caller`, with a wiring assertion required. No interface change. Contract test extended, red. | M34-S3-BACKEND-012 |
| 2026-10-16 | models.secrets-at-rest | v2 | OAuth sign-in tokens are not stored (`safety` R1): `create_or_link_oauth` loses its `access_token`/`refresh_token` parameters, the link branch writes NULL and the known-identity branch writes `None`, Google's authorize URL drops `access_type=offline`; one revision nulls both columns (no row deleted, no other column changed; downgrade cannot restore them). The columns stay, `EncryptedText` and always NULL, for one release because `deploy.sh` migrates while the old api serves; v3 drops them with the rotation and floor-2 entries. Contract test written red. | M34-S2-SEC-013 |
| 2026-10-16 | models.telegram-pairing-code | v1 | New contract, recorded before implementation (`safety` R3): `telegram_links.link_token` holds `hash_magic_link_token(code)` (64 hex, same column), looked up by digest in SQL, never logged; the revision invalidates every unused code (NULL) in both directions rather than hashing in place, since the codes never expire and their plaintext is in existing dumps. Contract test written red. | M34-S2-SEC-014 |
| 2026-11-02 | api.onboarding | v1 | The `quiz_attempts` branch of `check_in_done` filters on `quiz_attempts.user_id == caller` directly, now that the column exists; the scope through `courses.user_id` is retired. The contract test requires that predicate as a top-level `AND` term, so a join to `courses` or an `OR` does not pass. No interface change. | M35-R010-02 |
| 2026-12-05 | api.waitlist | v1 | New contract, recorded before implementation (ADR 0008, Proposed): public `POST /api/waitlist` (202 `{"status": "received"}` for new, duplicate and honeypot alike; `website` honeypot; `ON CONFLICT DO NOTHING`, first write wins; `5/minute;30/hour` per IP, fails closed), beta status read from the existing `GET /api/auth/config`, admin list and invite through `create_email_invite` (409 on a second invite). Contract test written red. | BETA-01 |
| 2026-12-05 | models.waitlist-entries | v1 | New contract, recorded before implementation: `waitlist_entries`, unique normalised email, `waiting`/`invited`, invite FK `ON DELETE SET NULL`, no `user_id` (unowned, admin-scoped), kept indefinitely pending a user decision on deletion. Contract test written red. | BETA-01 |
| 2026-12-05 | api.waitlist | v1 | Amended before implementation with the user's answers (ADR 0008 accepted, § Amendment): `DELETE /api/admin/waitlist/{entry_id}` (204/404, any status, invite left to the revoke route), `delete_entry` and `delete_by_email` in the block, `WAITLIST_DELETION_REASONS`, `studyaio_waitlist_deletions_total{reason}`; account deletion deletes the entry with the user's email in the same transaction. Limit unchanged. Contract test extended, red. | BETA-01 |
| 2026-12-05 | models.waitlist-entries | v1 | Amended before implementation: retention now names the two delete paths (admin, account deletion); floor 4 not engaged (not content). Replaces the TODO. | BETA-01 |
| 2026-12-05 | api.waitlist | v1 | Amended before release (`task/BETA-landing-waitlist`, not on `main`, so no bump), with the user's decisions after `safety`'s BETA-06 review: public `POST /api/waitlist/removal-requests` (constant 202, flag-only `UPDATE`, `3/minute;10/hour`); global ceiling `200/hour;2000/day` on the submit, keyed `"waitlist:global"`; per-network key `waitlist_client_key` (IPv4 address, IPv6 /64) on both public routes; `removal_requested` filter and field on the admin list; `request_removal` and `WAITLIST_REMOVAL_OUTCOMES`; `studyaio_waitlist_removal_requests_total`; privacy wording facts. Contract test extended, red. | BETA-01b |
| 2026-12-05 | models.waitlist-entries | v1 | Amended before release: `removal_requested_at` (nullable, indexed), added to revision `e5a7c9b1d3f4` in place. Contract test extended, red. | BETA-01b |
| 2026-12-05 | core.login-throttle-metrics | v1 | `action="limit"` covers every fail-closed limiter path, now `/api/auth/` and `/api/waitlist`. The code already counts any `FAIL_CLOSED_PREFIXES` path; no interface change. | BETA-01 |
| 2026-12-07 | api.oauth-redirect-and-calendar-webhook | v1 | New contract, recorded after implementation (MR !67): OAuth redirect checks provider config before storing state, 10/minute per address, fails closed; calendar webhook requires `X-Goog-Channel-Token` = `channel_token_for(sync_id)` (401 otherwise, no side effect); any future watch registration passes that token and re-registers after a JWT-secret rotation. | BETA-REC-3 |
