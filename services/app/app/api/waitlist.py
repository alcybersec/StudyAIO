"""Public waitlist submit (``api.waitlist v1``, ADR 0008).

One unauthenticated route. Every request that passes validation gets the same
202 and body, whether the address is new, already listed, or the honeypot was
filled, so a caller cannot probe who is on the list. Nothing in here logs a
submitted value.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.database import get_session
from app.core.rate_limit import limiter, waitlist_client_key, waitlist_global_key
from app.core.utils import normalize_email
from app.services import waitlist_service
from app.services.waitlist_service import (
    WAITLIST_ACCEPTED_BODY,
    WAITLIST_EMAIL_MAX,
    WAITLIST_FIELD_OF_STUDY_MAX,
    WAITLIST_INSTITUTION_MAX,
    WAITLIST_NAME_MAX,
)

router = APIRouter()

_HONEYPOT_MAX = 200


class WaitlistJoinRequest(BaseModel):
    """A visitor asking to join the closed beta.

    Strings are trimmed before their length is checked, and an unknown field is
    a 422. `website` is the honeypot: hidden on the page, so only a bot fills it.
    """

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    email: Annotated[EmailStr, Field(max_length=WAITLIST_EMAIL_MAX)]
    name: Annotated[str | None, Field(max_length=WAITLIST_NAME_MAX)] = None
    institution: Annotated[str | None, Field(max_length=WAITLIST_INSTITUTION_MAX)] = None
    field_of_study: Annotated[str | None, Field(max_length=WAITLIST_FIELD_OF_STUDY_MAX)] = None
    website: Annotated[str | None, Field(max_length=_HONEYPOT_MAX)] = None

    @field_validator("email")
    @classmethod
    def _normalise_email(cls, value: str) -> str:
        return normalize_email(value)

    @field_validator("name", "institution", "field_of_study", "website")
    @classmethod
    def _blank_to_none(cls, value: str | None) -> str | None:
        return value or None


class WaitlistAcceptedResponse(BaseModel):
    """The one answer every valid submission gets."""

    status: str


@router.post(
    "/waitlist",
    response_model=WaitlistAcceptedResponse,
    status_code=202,
    summary="Join the waitlist",
    description=(
        "Public. Answers 202 `{status: received}` for every valid request, whether the "
        "address is new, already listed, or the hidden field was filled. Rate limited per IP."
    ),
)
@limiter.limit(lambda: settings.rate_limit_waitlist_global, key_func=waitlist_global_key)
@limiter.limit(lambda: settings.rate_limit_waitlist, key_func=waitlist_client_key)
async def join_waitlist(
    request: Request,
    body: WaitlistJoinRequest,
    session: AsyncSession = Depends(get_session),
) -> dict[str, str]:
    """Record a waitlist submission and answer the constant body."""
    await waitlist_service.submit(
        session,
        email=body.email,
        name=body.name,
        institution=body.institution,
        field_of_study=body.field_of_study,
        honeypot=body.website,
    )
    await session.commit()
    return dict(WAITLIST_ACCEPTED_BODY)


class WaitlistRemovalRequest(BaseModel):
    """A visitor asking for their waitlist entry to be removed."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    email: Annotated[EmailStr, Field(max_length=WAITLIST_EMAIL_MAX)]
    website: Annotated[str | None, Field(max_length=_HONEYPOT_MAX)] = None

    @field_validator("email")
    @classmethod
    def _normalise_email(cls, value: str) -> str:
        return normalize_email(value)

    @field_validator("website")
    @classmethod
    def _blank_to_none(cls, value: str | None) -> str | None:
        return value or None


@router.post(
    "/waitlist/removal-requests",
    response_model=WaitlistAcceptedResponse,
    status_code=202,
    summary="Ask to be removed from the waitlist",
    description=(
        "Public. Flags the entry for an admin to remove and answers 202 `{status: received}` "
        "whatever happened, so it never reveals whether an address is listed. Rate limited "
        "per network."
    ),
)
@limiter.limit(lambda: settings.rate_limit_waitlist_removal, key_func=waitlist_client_key)
async def request_waitlist_removal(
    request: Request,
    body: WaitlistRemovalRequest,
    session: AsyncSession = Depends(get_session),
) -> dict[str, str]:
    """Record a removal request and answer the constant body."""
    await waitlist_service.request_removal(session, email=body.email, honeypot=body.website)
    await session.commit()
    return dict(WAITLIST_ACCEPTED_BODY)
