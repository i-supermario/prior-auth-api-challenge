from typing import Literal

from pydantic import BaseModel

from app.api.schemas.provider import ProcedureOut, RequestOut


# Reviewers also see who holds the request and the rationale behind each outcome.
class ReviewerProcedureOut(ProcedureOut):
    rationale: str | None


class ReviewerRequestOut(RequestOut):
    assigned_reviewer_id: str | None
    procedures: list[ReviewerProcedureOut]


class ProcedureDecisionIn(BaseModel):
    procedure_id: int
    outcome: Literal["approved", "denied"]
    denial_reason_code: str | None = None
    rationale: str | None = None


class DecisionIn(BaseModel):
    decisions: list[ProcedureDecisionIn]
