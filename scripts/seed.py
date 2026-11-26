"""Synthetic seed data. Safe to run repeatedly: every row is upserted by primary key.

We do not TRUNCATE: audit_events is append-only and its triggers block cascades.
Reset a dev database with `docker compose down -v`.
"""

from datetime import date, timedelta

from sqlalchemy import inspect
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.db import models as m
from app.db.session import get_engine


def upsert(db: Session, model, rows: list[dict]) -> None:
    """INSERT ... ON CONFLICT (pk) DO UPDATE, so re-seeding refreshes the values."""
    pk = [c.name for c in inspect(model).primary_key]
    stmt = insert(model).values(rows)
    updates = {c: stmt.excluded[c] for c in rows[0] if c not in pk}
    if updates:
        stmt = stmt.on_conflict_do_update(index_elements=pk, set_=updates)
    else:
        stmt = stmt.on_conflict_do_nothing(index_elements=pk)
    db.execute(stmt)


def seed(db: Session, today: date) -> None:
    def days(n: int) -> date:
        return today + timedelta(days=n)

    upsert(
        db,
        m.Practice,
        [
            {"id": "prac_maine", "name": "Maine Family Clinic", "timezone": "America/New_York"},
            {"id": "prac_denver", "name": "Denver Health Partners", "timezone": "America/Denver"},
            {"id": "prac_hawaii", "name": "Aloha Medical Group", "timezone": "Pacific/Honolulu"},
        ],
    )
    upsert(
        db,
        m.Provider,
        [
            {"id": "prov_smith", "name": "Dr. Smith", "npi": "1000000001"},
            {"id": "prov_lee", "name": "Dr. Lee", "npi": "1000000002"},
            {"id": "prov_kai", "name": "Dr. Kai", "npi": "1000000003"},
            {"id": "prov_ortiz", "name": "Dr. Ortiz", "npi": "1000000004"},
        ],
    )
    upsert(
        db,
        m.PracticeProvider,
        [
            {"practice_id": "prac_maine", "provider_id": "prov_smith"},
            {"practice_id": "prac_maine", "provider_id": "prov_lee"},
            {"practice_id": "prac_hawaii", "provider_id": "prov_kai"},
            {"practice_id": "prac_denver", "provider_id": "prov_ortiz"},
        ],
    )
    upsert(
        db,
        m.Member,
        [
            {"id": "mem_alice", "name": "Alice Example", "dob": date(1980, 1, 15)},
            {"id": "mem_bob", "name": "Bob Example", "dob": date(1975, 6, 2)},
            {"id": "mem_carol", "name": "Carol Example", "dob": date(1990, 3, 30)},
            {"id": "mem_dan", "name": "Dan Example", "dob": date(1968, 11, 8)},
            {"id": "mem_eve", "name": "Eve Example", "dob": date(2001, 9, 21)},
            {"id": "mem_frank", "name": "Frank Example", "dob": date(1955, 4, 4)},
        ],
    )
    upsert(
        db,
        m.MemberPracticeLink,
        [
            {"member_id": "mem_alice", "practice_id": "prac_maine"},
            {"member_id": "mem_bob", "practice_id": "prac_denver"},
            {"member_id": "mem_carol", "practice_id": "prac_hawaii"},
            {"member_id": "mem_dan", "practice_id": "prac_maine"},
            {"member_id": "mem_dan", "practice_id": "prac_hawaii"},
            {"member_id": "mem_eve", "practice_id": "prac_denver"},
        ],
    )
    # Coverage dates are relative to `today`; stable ids let a later run refresh them.
    upsert(
        db,
        m.Coverage,
        [
            {
                "id": "cov_alice",
                "member_id": "mem_alice",
                "start_date": days(-365),
                "end_date": None,
            },
            {
                "id": "cov_bob",
                "member_id": "mem_bob",
                "start_date": days(-365),
                "end_date": days(30),
            },
            {"id": "cov_carol", "member_id": "mem_carol", "start_date": days(60), "end_date": None},
            {"id": "cov_dan", "member_id": "mem_dan", "start_date": days(-365), "end_date": None},
            {
                "id": "cov_frank",
                "member_id": "mem_frank",
                "start_date": days(-365),
                "end_date": None,
            },
        ],
    )
    upsert(
        db,
        m.Reviewer,
        [
            {"id": "rev_nurse", "name": "Nora Nurse", "credential": "RN", "provider_id": None},
            {"id": "rev_doc", "name": "Dr. Dana Doc", "credential": "MD", "provider_id": None},
            {
                "id": "rev_smith",
                "name": "Dr. Smith",
                "credential": "MD",
                "provider_id": "prov_smith",
            },
        ],
    )

    def user(id_: str, role: str, **affiliation: str) -> dict:
        row = {"id": id_, "role": role, "member_id": None, "practice_id": None, "reviewer_id": None}
        return row | affiliation

    upsert(
        db,
        m.User,
        [
            user("u_alice", "member", member_id="mem_alice"),
            user("u_bob", "member", member_id="mem_bob"),
            user("u_carol", "member", member_id="mem_carol"),
            user("u_dan", "member", member_id="mem_dan"),
            user("u_eve", "member", member_id="mem_eve"),
            user("u_frank", "member", member_id="mem_frank"),
            user("u_maine_1", "provider_office", practice_id="prac_maine"),
            user("u_maine_2", "provider_office", practice_id="prac_maine"),
            user("u_denver_1", "provider_office", practice_id="prac_denver"),
            user("u_hawaii_1", "provider_office", practice_id="prac_hawaii"),
            user("u_rev_nurse", "reviewer", reviewer_id="rev_nurse"),
            user("u_rev_doc", "reviewer", reviewer_id="rev_doc"),
            user("u_rev_smith", "reviewer", reviewer_id="rev_smith"),
            user("u_admin", "admin"),
        ],
    )
    upsert(
        db,
        m.DenialReason,
        [
            {
                "code": "NOT_MEDICALLY_NECESSARY",
                "member_label": "Not medically necessary",
                "description": "Clinical criteria for medical necessity were not met.",
            },
            {
                "code": "INSUFFICIENT_DOCUMENTATION",
                "member_label": "More information was needed",
                "description": "Submitted documentation was not sufficient to decide.",
            },
            {
                "code": "NOT_COVERED",
                "member_label": "Not covered by your plan",
                "description": "The service is excluded under the member's plan.",
            },
            {
                "code": "EXPERIMENTAL",
                "member_label": "Considered experimental or investigational",
                "description": "The service is experimental or investigational.",
            },
        ],
    )


if __name__ == "__main__":
    with Session(get_engine()) as session:
        seed(session, date.today())
        session.commit()
    print("seeded")
