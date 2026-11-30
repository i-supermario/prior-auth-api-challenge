from typing import Literal

from pydantic import BaseModel, ConfigDict

from app.api.schemas.office import OfficeProcedureOut, OfficeRequestOut


# Reviewers also see who holds the request and the rationale behind each outcome.
class ReviewerProcedureOut(OfficeProcedureOut):
    rationale: str | None


class ReviewerRequestOut(OfficeRequestOut):
    assigned_reviewer_id: str | None
    procedures: list[ReviewerProcedureOut]


class ProcedureDecisionIn(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "procedure_id": 101,
                "outcome": "denied",
                "denial_reason_code": "NOT_MEDICALLY_NECESSARY",
                "rationale": "Criteria not met.",
            }
        }
    )
    procedure_id: int
    outcome: Literal["approved", "denied"]
    denial_reason_code: str | None = None
    rationale: str | None = None


class DecisionIn(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "decisions": [
                    {"procedure_id": 101, "outcome": "approved"},
                    {
                        "procedure_id": 102,
                        "outcome": "denied",
                        "denial_reason_code": "NOT_COVERED",
                        "rationale": "Excluded under the plan.",
                    },
                ]
            }
        }
    )
    decisions: list[ProcedureDecisionIn]
