import uuid
from datetime import date, datetime

from pydantic import AliasPath, BaseModel, ConfigDict, Field


# Whitelist only: members never see notes, rationale, reviewer ids, diagnosis or internal
# denial codes. Only the fields declared here are read from the request, so a new column can
# never reach a member by accident.
class MemberProcedureOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str
    units: int
    outcome: str | None
    # The plain-language member_label, never the internal code. Set only on denied lines.
    denial_reason: str | None = Field(
        default=None, validation_alias=AliasPath("denial_reason", "member_label")
    )


class MemberRequestOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: uuid.UUID
    status: str
    date_of_service: date
    submitted_at: datetime
    decided_at: datetime | None
    practice_name: str = Field(validation_alias=AliasPath("practice", "name"))
    procedures: list[MemberProcedureOut]
