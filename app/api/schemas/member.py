import uuid
from datetime import date, datetime

from pydantic import BaseModel, ConfigDict


# Whitelist only: members never see notes, rationale, reviewer ids or diagnosis.
class MemberProcedureOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str
    units: int
    outcome: str | None
    denial_reason: str | None  # the member_label, never the internal code


class MemberRequestOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: uuid.UUID
    status: str
    date_of_service: date
    submitted_at: datetime
    decided_at: datetime | None
    practice_name: str
    procedures: list[MemberProcedureOut]
