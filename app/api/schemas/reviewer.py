from app.api.schemas.provider import ProcedureOut, RequestOut


# Reviewers also see who holds the request and the rationale behind each outcome.
class ReviewerProcedureOut(ProcedureOut):
    rationale: str | None


class ReviewerRequestOut(RequestOut):
    assigned_reviewer_id: str | None
    procedures: list[ReviewerProcedureOut]
