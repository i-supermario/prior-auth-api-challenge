import uuid

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import route_template
from app.api.schemas.common import problems
from app.api.schemas.member import MemberProcedureOut, MemberRequestOut
from app.auth import Principal, Role, require_role
from app.db.models import AuthRequest, DenialReason, Practice
from app.db.session import get_db
from app.domain.audit import log_phi_access
from app.domain.visibility import get_visible, visible_requests

router = APIRouter(prefix="/v1/member", tags=["member"])
member_only = require_role(Role.member)


def to_member_out(req: AuthRequest, practice_name: str, labels: dict[str, str]) -> MemberRequestOut:
    """Built field by field from a whitelist, never by dumping the ORM row."""
    return MemberRequestOut(
        id=req.id,
        status=req.status,
        date_of_service=req.date_of_service,
        submitted_at=req.submitted_at,
        decided_at=req.decided_at,
        practice_name=practice_name,
        procedures=[
            MemberProcedureOut(
                code=p.code,
                units=p.units,
                outcome=p.outcome,
                denial_reason=labels[p.denial_reason_code] if p.outcome == "denied" else None,
            )
            for p in req.procedures
        ],
    )


def _present(db: Session, rows: list[AuthRequest]) -> list[MemberRequestOut]:
    # One query each for practice names and denial labels, however many rows.
    names = dict(
        db.execute(
            select(Practice.id, Practice.name).where(Practice.id.in_({r.practice_id for r in rows}))
        ).all()
    )
    labels = dict(db.execute(select(DenialReason.code, DenialReason.member_label)).all())
    return [to_member_out(r, names[r.practice_id], labels) for r in rows]


@router.get(
    "/requests",
    response_model=list[MemberRequestOut],
    summary="List your requests",
    description="Your own requests, newest first, without clinical details.",
    responses=problems(401, 403, 422),
)
def list_requests(
    request: Request,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    principal: Principal = Depends(member_only),
    db: Session = Depends(get_db),
) -> list[MemberRequestOut]:
    rows = db.scalars(
        visible_requests(principal)
        .order_by(AuthRequest.submitted_at.desc(), AuthRequest.id)
        .limit(limit)
        .offset(offset)
    ).all()
    log_phi_access(
        db, principal, route_template(request), request.state.request_id, [r.id for r in rows]
    )
    out = _present(db, list(rows))
    db.commit()  # after building the response: commit expires the loaded rows
    return out


@router.get(
    "/requests/{request_id}",
    response_model=MemberRequestOut,
    summary="Get one of your requests",
    description="Returns 404 for a request that is not yours.",
    responses=problems(401, 403, 404, 422),
)
def get_request(
    request_id: uuid.UUID,
    request: Request,
    principal: Principal = Depends(member_only),
    db: Session = Depends(get_db),
) -> MemberRequestOut:
    found = get_visible(db, principal, request_id)
    log_phi_access(db, principal, route_template(request), request.state.request_id, [found.id])
    out = _present(db, [found])[0]
    db.commit()  # after building the response: commit expires the loaded rows
    return out
