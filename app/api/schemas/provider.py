import uuid
from datetime import date, datetime

from pydantic import BaseModel


# Types only: every business rule lives in app/domain/submission.py.
class ProcedureIn(BaseModel):
    code: str
    units: int
    units_confirmed: bool = False


class SubmissionIn(BaseModel):
    member_id: str
    diagnosis_code: str
    date_of_service: date
    procedures: list[ProcedureIn]
    clinical_note: str | None = None


# The office sees outcomes and denial codes, but not reviewer identity or rationale.
class ProcedureOut(BaseModel):
    id: int
    code: str
    code_system: str
    units: int
    outcome: str | None
    denial_reason_code: str | None


class RequestOut(BaseModel):
    id: uuid.UUID
    member_id: str
    practice_id: str
    status: str
    diagnosis_code: str
    date_of_service: date
    clinical_note: str | None
    submitted_at: datetime
    decided_at: datetime | None
    procedures: list[ProcedureOut]


class NotificationOut(BaseModel):
    id: int
    kind: str
    request_id: uuid.UUID
    request_status: str
    created_at: datetime
    acknowledged_at: datetime | None
