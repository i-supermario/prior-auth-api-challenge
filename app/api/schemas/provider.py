from datetime import date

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
