"""ORM mapping. The CHECK constraints and triggers live in the migration (0001_initial),
which is the source of truth for DB-enforced invariants."""

import uuid
from datetime import date, datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import BigInteger, ForeignKey, Text, func
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.dialects.postgresql import UUID as PgUUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.types import DateTime


class RequestStatus(StrEnum):
    submitted = "submitted"  # waiting in the queue
    in_review = "in_review"  # claimed or assigned to a reviewer
    approved = "approved"
    denied = "denied"
    partially_approved = "partially_approved"


class Outcome(StrEnum):
    """The decision on one procedure line."""

    approved = "approved"
    denied = "denied"


class AuditAction(StrEnum):
    submitted = "submitted"
    claimed = "claimed"
    reassigned = "reassigned"
    decided = "decided"
    notification_acknowledged = "notification_acknowledged"


class Base(DeclarativeBase):
    # Every datetime column is timestamptz.
    type_annotation_map = {datetime: DateTime(timezone=True)}  # noqa: RUF012


class Member(Base):
    __tablename__ = "members"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    dob: Mapped[date]


class Provider(Base):
    """An office or hospital. Owns one or more practices."""

    __tablename__ = "providers"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text)


class Practice(Base):
    """A doctor's or clinician's practice. Belongs to exactly one provider."""

    __tablename__ = "practices"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    timezone: Mapped[str] = mapped_column(Text)
    provider_id: Mapped[str] = mapped_column(ForeignKey("providers.id"))


class MemberPracticeLink(Base):
    __tablename__ = "member_practice_links"
    member_id: Mapped[str] = mapped_column(ForeignKey("members.id"), primary_key=True)
    practice_id: Mapped[str] = mapped_column(ForeignKey("practices.id"), primary_key=True)


class Coverage(Base):
    __tablename__ = "coverages"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    member_id: Mapped[str] = mapped_column(ForeignKey("members.id"))
    start_date: Mapped[date]
    end_date: Mapped[date | None]


class Reviewer(Base):
    __tablename__ = "reviewers"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    credential: Mapped[str] = mapped_column(Text)
    practice_id: Mapped[str | None] = mapped_column(ForeignKey("practices.id"))


class User(Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    role: Mapped[str] = mapped_column(Text)
    member_id: Mapped[str | None] = mapped_column(ForeignKey("members.id"))
    practice_id: Mapped[str | None] = mapped_column(ForeignKey("practices.id"))
    reviewer_id: Mapped[str | None] = mapped_column(ForeignKey("reviewers.id"))


class DenialReason(Base):
    __tablename__ = "denial_reasons"
    code: Mapped[str] = mapped_column(Text, primary_key=True)
    member_label: Mapped[str] = mapped_column(Text)
    description: Mapped[str] = mapped_column(Text)


class PriorAuthRequest(Base):
    __tablename__ = "prior_auth_requests"
    id: Mapped[uuid.UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    member_id: Mapped[str] = mapped_column(ForeignKey("members.id"))
    practice_id: Mapped[str] = mapped_column(ForeignKey("practices.id"))
    submitted_by_user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    diagnosis_code: Mapped[str] = mapped_column(Text)
    date_of_service: Mapped[date]
    clinical_note: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text)
    assigned_reviewer_id: Mapped[str | None] = mapped_column(ForeignKey("reviewers.id"))
    assigned_at: Mapped[datetime | None]
    submitted_at: Mapped[datetime] = mapped_column(server_default=func.now())
    decided_at: Mapped[datetime | None]
    decided_by_reviewer_id: Mapped[str | None] = mapped_column(ForeignKey("reviewers.id"))
    idempotency_key: Mapped[str | None] = mapped_column(Text)
    idempotency_body_hash: Mapped[str | None] = mapped_column(Text)

    procedures: Mapped[list["RequestProcedure"]] = relationship(
        order_by="RequestProcedure.id", back_populates="request"
    )
    practice: Mapped[Practice] = relationship()


class RequestProcedure(Base):
    __tablename__ = "request_procedures"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    request_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("prior_auth_requests.id"))
    code: Mapped[str] = mapped_column(Text)
    code_system: Mapped[str] = mapped_column(Text)
    units: Mapped[int]
    units_confirmed: Mapped[bool] = mapped_column(default=False)
    outcome: Mapped[str | None] = mapped_column(Text)
    denial_reason_code: Mapped[str | None] = mapped_column(ForeignKey("denial_reasons.code"))
    rationale: Mapped[str | None] = mapped_column(Text)

    request: Mapped[PriorAuthRequest] = relationship(back_populates="procedures")
    denial_reason: Mapped[DenialReason | None] = relationship()


class AuditEvent(Base):
    __tablename__ = "audit_events"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    request_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("prior_auth_requests.id"))
    actor_user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    actor_role: Mapped[str] = mapped_column(Text)
    action: Mapped[str] = mapped_column(Text)
    occurred_at: Mapped[datetime] = mapped_column(server_default=func.now())
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)


class PhiAccessLog(Base):
    __tablename__ = "phi_access_log"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    actor_user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    actor_role: Mapped[str] = mapped_column(Text)
    route: Mapped[str] = mapped_column(Text)
    http_request_id: Mapped[str] = mapped_column(Text)
    request_ids: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(PgUUID(as_uuid=True)), server_default="{}"
    )
    attempt_ids: Mapped[list[int]] = mapped_column(ARRAY(BigInteger), server_default="{}")
    occurred_at: Mapped[datetime] = mapped_column(server_default=func.now())


class SubmissionAttempt(Base):
    __tablename__ = "submission_attempts"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    http_request_id: Mapped[str] = mapped_column(Text)
    practice_id: Mapped[str] = mapped_column(ForeignKey("practices.id"))
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    received_at: Mapped[datetime] = mapped_column(server_default=func.now())
    outcome: Mapped[str] = mapped_column(Text)
    errors: Mapped[list[Any]] = mapped_column(JSONB, default=list)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    prior_auth_request_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("prior_auth_requests.id")
    )


class Notification(Base):
    __tablename__ = "notifications"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    practice_id: Mapped[str] = mapped_column(ForeignKey("practices.id"))
    request_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("prior_auth_requests.id"))
    kind: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    acknowledged_at: Mapped[datetime | None]

    request: Mapped[PriorAuthRequest] = relationship()
