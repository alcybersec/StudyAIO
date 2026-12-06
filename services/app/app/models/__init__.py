"""SQLAlchemy ORM models.

Import all models here so Alembic's autogenerate can discover them.
"""

from app.models.achievement import Achievement
from app.models.ai_feedback import AIFeedback
from app.models.analytics_snapshot import AnalyticsSnapshot
from app.models.artifact import LectureArtifact
from app.models.assessment import Assessment
from app.models.calendar_event import CalendarEvent
from app.models.calendar_sync import CalendarSync
from app.models.chat_message import ChatMessage
from app.models.chat_session import ChatSession
from app.models.chunk import Chunk
from app.models.concept import Concept
from app.models.concept_relation import ConceptRelation
from app.models.course import Course
from app.models.course_document import CourseDocument
from app.models.daily_challenge import DailyChallenge
from app.models.deadline import Deadline
from app.models.exam import Exam
from app.models.extraction import Extraction
from app.models.feedback import Feedback
from app.models.flashcard import Flashcard
from app.models.flashcard_review import FlashcardReview
from app.models.invite_code import InviteCode
from app.models.magic_link import MagicLink
from app.models.notification import Notification
from app.models.notification_preference import NotificationPreference
from app.models.oauth_account import OAuthAccount
from app.models.pipeline_run import PipelineRun
from app.models.push_subscription import PushSubscription
from app.models.quiz import QuizQuestion
from app.models.quiz_attempt import QuizAttempt
from app.models.review_item import ReviewItem
from app.models.stripe_webhook_event import StripeWebhookEvent
from app.models.study_plan import StudyPlan
from app.models.study_session import StudySession
from app.models.subscription import Subscription
from app.models.summary import Summary
from app.models.summary_version import SummaryVersion
from app.models.targeted_generation import TargetedGeneration
from app.models.telegram_link import TelegramLink
from app.models.usage_event import UsageEvent
from app.models.usage_record import UsageRecord
from app.models.user import User
from app.models.user_achievement import UserAchievement
from app.models.user_daily_challenge import UserDailyChallenge
from app.models.user_settings import UserSettings
from app.models.user_xp import UserXP
from app.models.waitlist_entry import WaitlistEntry
from app.models.xp_event import XPEvent

__all__ = [
    "AIFeedback",
    "Achievement",
    "AnalyticsSnapshot",
    "CalendarEvent",
    "CalendarSync",
    "Concept",
    "ConceptRelation",
    "Assessment",
    "ChatMessage",
    "ChatSession",
    "Chunk",
    "Course",
    "CourseDocument",
    "DailyChallenge",
    "Deadline",
    "Exam",
    "Feedback",
    "Extraction",
    "Flashcard",
    "FlashcardReview",
    "LectureArtifact",
    "InviteCode",
    "MagicLink",
    "Notification",
    "NotificationPreference",
    "OAuthAccount",
    "PipelineRun",
    "PushSubscription",
    "QuizAttempt",
    "QuizQuestion",
    "ReviewItem",
    "StripeWebhookEvent",
    "StudyPlan",
    "StudySession",
    "Subscription",
    "Summary",
    "SummaryVersion",
    "TargetedGeneration",
    "TelegramLink",
    "UsageEvent",
    "UsageRecord",
    "User",
    "UserAchievement",
    "UserDailyChallenge",
    "UserSettings",
    "UserXP",
    "WaitlistEntry",
    "XPEvent",
]
