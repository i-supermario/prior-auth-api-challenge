import uuid
from datetime import date, datetime

from pydantic import AliasPath, BaseModel, ConfigDict, Field

from app.db.models import RequestStatus
from app.schemas.common import PageQuery


# Types only: every business rule lives in app/services/submission.py.
class ProcedureIn(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={"example": {"code": "97110", "units": 12, "units_confirmed": False}}
    )
    code: str
    units: int
    units_confirmed: bool = False


class SubmissionIn(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "member_id": "mem_alice",
                "diagnosis_code": "M54.50",
                "date_of_service": "2026-12-02",
                "procedures": [
                    {"code": "97110", "units": 12},
                    {"code": "97140", "units": 40, "units_confirmed": True},
                ],
                "clinical_note": "Six weeks of physical therapy for low back pain.",
            }
        }
    )
    member_id: str
    diagnosis_code: str
    date_of_service: date
    procedures: list[ProcedureIn]
    clinical_note: str | None = None


# The office sees outcomes and denial codes, but not reviewer identity or rationale.
class OfficeProcedureOut(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "id": 101,
                "code": "97110",
                "code_system": "CPT",
                "units": 12,
                "outcome": "denied",
                "denial_reason_code": "NOT_MEDICALLY_NECESSARY",
            }
        }
    )
    id: int
    code: str
    code_system: str
    units: int
    outcome: str | None
    denial_reason_code: str | None


class OfficeRequestOut(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "id": "6f1d8a52-3c1e-4f0a-9b2e-1d6a7c3e5b90",
                "member_id": "mem_alice",
                "practice_id": "prac_maine",
                "status": "submitted",
                "diagnosis_code": "M54.50",
                "date_of_service": "2026-12-02",
                "clinical_note": "Six weeks of physical therapy for low back pain.",
                "submitted_at": "2026-11-25T18:00:00Z",
                "decided_at": None,
                "procedures": [
                    {
                        "id": 101,
                        "code": "97110",
                        "code_system": "CPT",
                        "units": 12,
                        "outcome": None,
                        "denial_reason_code": None,
                    }
                ],
            }
        }
    )
    id: uuid.UUID
    member_id: str
    practice_id: str
    status: str
    diagnosis_code: str
    date_of_service: date
    clinical_note: str | None
    submitted_at: datetime
    decided_at: datetime | None
    procedures: list[OfficeProcedureOut]


class NotificationOut(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "id": 7,
                "kind": "decision",
                "request_id": "6f1d8a52-3c1e-4f0a-9b2e-1d6a7c3e5b90",
                "request_status": "approved",
                "created_at": "2026-11-26T15:30:00Z",
                "acknowledged_at": None,
            }
        }
    )
    id: int
    kind: str
    request_id: uuid.UUID
    request_status: str = Field(validation_alias=AliasPath("request", "status"))
    created_at: datetime
    acknowledged_at: datetime | None


class OfficeRequestQuery(PageQuery):
    status: RequestStatus | None = None


class NotificationQuery(PageQuery):
    unacknowledged: bool = False  # true: only notifications not yet acknowledged
