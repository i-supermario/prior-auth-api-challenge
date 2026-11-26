"""initial schema with decision and audit invariants

Revision ID: 0001
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0001"
down_revision = None

STATUSES = "('submitted','in_review','approved','denied','partially_approved')"
TERMINAL = "('approved','denied','partially_approved')"


def ts(name: str, **kw) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), **kw)


def upgrade() -> None:
    op.create_table(
        "members",
        sa.Column("id", sa.Text, primary_key=True),
        sa.Column("name", sa.Text, nullable=False),
        sa.Column("dob", sa.Date, nullable=False),
    )
    op.create_table(
        "practices",
        sa.Column("id", sa.Text, primary_key=True),
        sa.Column("name", sa.Text, nullable=False),
        sa.Column("timezone", sa.Text, nullable=False),
    )
    op.create_table(
        "providers",
        sa.Column("id", sa.Text, primary_key=True),
        sa.Column("name", sa.Text, nullable=False),
        sa.Column("npi", sa.Text, nullable=False),
    )
    op.create_table(
        "practice_providers",
        sa.Column("practice_id", sa.Text, sa.ForeignKey("practices.id"), primary_key=True),
        sa.Column("provider_id", sa.Text, sa.ForeignKey("providers.id"), primary_key=True),
    )
    op.create_table(
        "member_practice_links",
        sa.Column("member_id", sa.Text, sa.ForeignKey("members.id"), primary_key=True),
        sa.Column("practice_id", sa.Text, sa.ForeignKey("practices.id"), primary_key=True),
    )
    op.create_table(
        "coverages",
        sa.Column("id", sa.Text, primary_key=True),
        sa.Column("member_id", sa.Text, sa.ForeignKey("members.id"), nullable=False),
        sa.Column("start_date", sa.Date, nullable=False),
        sa.Column("end_date", sa.Date),
        sa.CheckConstraint("end_date IS NULL OR end_date >= start_date", name="coverage_dates"),
    )
    op.create_table(
        "reviewers",
        sa.Column("id", sa.Text, primary_key=True),
        sa.Column("name", sa.Text, nullable=False),
        sa.Column("credential", sa.Text, nullable=False),
        sa.Column("provider_id", sa.Text, sa.ForeignKey("providers.id")),
    )
    op.create_table(
        "users",
        sa.Column("id", sa.Text, primary_key=True),
        sa.Column("role", sa.Text, nullable=False),
        sa.Column("member_id", sa.Text, sa.ForeignKey("members.id")),
        sa.Column("practice_id", sa.Text, sa.ForeignKey("practices.id")),
        sa.Column("reviewer_id", sa.Text, sa.ForeignKey("reviewers.id")),
        sa.CheckConstraint(
            "(role = 'member' AND member_id IS NOT NULL"
            "   AND practice_id IS NULL AND reviewer_id IS NULL)"
            " OR (role = 'provider_office' AND practice_id IS NOT NULL"
            "   AND member_id IS NULL AND reviewer_id IS NULL)"
            " OR (role = 'reviewer' AND reviewer_id IS NOT NULL"
            "   AND member_id IS NULL AND practice_id IS NULL)"
            " OR (role = 'admin' AND member_id IS NULL"
            "   AND practice_id IS NULL AND reviewer_id IS NULL)",
            name="user_affiliation_matches_role",
        ),
    )
    op.create_table(
        "denial_reasons",
        sa.Column("code", sa.Text, primary_key=True),
        sa.Column("member_label", sa.Text, nullable=False),
        sa.Column("description", sa.Text, nullable=False),
    )

    op.create_table(
        "auth_requests",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column("member_id", sa.Text, sa.ForeignKey("members.id"), nullable=False),
        sa.Column("practice_id", sa.Text, sa.ForeignKey("practices.id"), nullable=False),
        sa.Column("submitted_by_user_id", sa.Text, sa.ForeignKey("users.id"), nullable=False),
        sa.Column("diagnosis_code", sa.Text, nullable=False),
        sa.Column("date_of_service", sa.Date, nullable=False),
        sa.Column("clinical_note", sa.Text),
        sa.Column("status", sa.Text, nullable=False),
        sa.Column("assigned_reviewer_id", sa.Text, sa.ForeignKey("reviewers.id")),
        ts("assigned_at"),
        ts("submitted_at", nullable=False, server_default=sa.func.now()),
        ts("decided_at"),
        sa.Column("decided_by_reviewer_id", sa.Text, sa.ForeignKey("reviewers.id")),
        sa.Column("idempotency_key", sa.Text),
        sa.Column("idempotency_body_hash", sa.Text),
        sa.CheckConstraint(f"status IN {STATUSES}", name="status_known"),
        sa.CheckConstraint(
            "status <> 'in_review' OR assigned_reviewer_id IS NOT NULL",
            name="in_review_has_assignee",
        ),
        sa.CheckConstraint(
            f"status NOT IN {TERMINAL}"
            " OR (decided_at IS NOT NULL AND decided_by_reviewer_id IS NOT NULL)",
            name="terminal_has_decider",
        ),
        sa.UniqueConstraint("practice_id", "idempotency_key", name="uq_practice_idempotency_key"),
    )
    op.create_table(
        "request_procedures",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column(
            "request_id", pg.UUID(as_uuid=True), sa.ForeignKey("auth_requests.id"), nullable=False
        ),
        sa.Column("code", sa.Text, nullable=False),
        sa.Column("code_system", sa.Text, nullable=False),
        sa.Column("units", sa.Integer, nullable=False),
        sa.Column("units_confirmed", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("outcome", sa.Text),
        sa.Column("denial_reason_code", sa.Text, sa.ForeignKey("denial_reasons.code")),
        sa.Column("rationale", sa.Text),
        sa.CheckConstraint("code_system IN ('CPT','HCPCS')", name="code_system_known"),
        sa.CheckConstraint("units BETWEEN 1 AND 999", name="units_in_range"),
        sa.CheckConstraint("units <= 30 OR units_confirmed", name="units_over_30_confirmed"),
        sa.CheckConstraint(
            "outcome IS NULL OR outcome IN ('approved','denied')", name="outcome_known"
        ),
        sa.CheckConstraint(
            "outcome <> 'denied' OR denial_reason_code IS NOT NULL", name="denied_has_reason"
        ),
        sa.UniqueConstraint("request_id", "code", name="uq_request_code"),
    )
    op.create_table(
        "audit_events",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("request_id", pg.UUID(as_uuid=True), sa.ForeignKey("auth_requests.id")),
        sa.Column("actor_user_id", sa.Text, sa.ForeignKey("users.id"), nullable=False),
        sa.Column("actor_role", sa.Text, nullable=False),
        sa.Column("action", sa.Text, nullable=False),
        ts("occurred_at", nullable=False, server_default=sa.func.now()),
        sa.Column("details", pg.JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
    )
    op.create_table(
        "phi_access_log",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("actor_user_id", sa.Text, sa.ForeignKey("users.id"), nullable=False),
        sa.Column("actor_role", sa.Text, nullable=False),
        sa.Column("route", sa.Text, nullable=False),
        sa.Column("http_request_id", sa.Text, nullable=False),
        sa.Column(
            "request_ids",
            pg.ARRAY(pg.UUID(as_uuid=True)),
            nullable=False,
            server_default=sa.text("'{}'"),
        ),
        sa.Column(
            "attempt_ids", pg.ARRAY(sa.BigInteger), nullable=False, server_default=sa.text("'{}'")
        ),
        ts("occurred_at", nullable=False, server_default=sa.func.now()),
    )
    op.create_table(
        "submission_attempts",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("http_request_id", sa.Text, nullable=False),
        sa.Column("practice_id", sa.Text, sa.ForeignKey("practices.id"), nullable=False),
        sa.Column("user_id", sa.Text, sa.ForeignKey("users.id"), nullable=False),
        ts("received_at", nullable=False, server_default=sa.func.now()),
        sa.Column("outcome", sa.Text, nullable=False),
        sa.Column("errors", pg.JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("payload", pg.JSONB, nullable=False),
        sa.Column("auth_request_id", pg.UUID(as_uuid=True), sa.ForeignKey("auth_requests.id")),
        sa.CheckConstraint("outcome IN ('accepted','rejected')", name="attempt_outcome_known"),
    )
    op.create_table(
        "notifications",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("practice_id", sa.Text, sa.ForeignKey("practices.id"), nullable=False),
        sa.Column(
            "request_id", pg.UUID(as_uuid=True), sa.ForeignKey("auth_requests.id"), nullable=False
        ),
        sa.Column("kind", sa.Text, nullable=False),
        ts("created_at", nullable=False, server_default=sa.func.now()),
        ts("acknowledged_at"),
    )

    # Append-only audit tables.
    op.execute("""
        CREATE FUNCTION forbid_mutation() RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION 'append-only table';
        END;
        $$ LANGUAGE plpgsql
    """)
    for table in ("audit_events", "phi_access_log"):
        op.execute(f"""
            CREATE TRIGGER {table}_append_only
            BEFORE UPDATE OR DELETE ON {table}
            FOR EACH ROW EXECUTE FUNCTION forbid_mutation()
        """)
        # Row triggers do not fire on TRUNCATE, so it needs its own statement trigger.
        op.execute(f"""
            CREATE TRIGGER {table}_no_truncate
            BEFORE TRUNCATE ON {table}
            FOR EACH STATEMENT EXECUTE FUNCTION forbid_mutation()
        """)

    # A decided request and its procedures are final. Because the procedure trigger looks at
    # the parent's current status, callers must update procedures BEFORE the request row.
    op.execute(f"""
        CREATE FUNCTION forbid_change_of_decided_request() RETURNS trigger AS $$
        BEGIN
            IF OLD.status IN {TERMINAL} THEN
                RAISE EXCEPTION 'decided request is final';
            END IF;
            IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
    """)
    op.execute("""
        CREATE TRIGGER auth_requests_final
        BEFORE UPDATE OR DELETE ON auth_requests
        FOR EACH ROW EXECUTE FUNCTION forbid_change_of_decided_request()
    """)
    op.execute(f"""
        CREATE FUNCTION forbid_change_of_decided_procedure() RETURNS trigger AS $$
        DECLARE
            parent_status text;
        BEGIN
            IF TG_OP = 'UPDATE' AND NEW.request_id <> OLD.request_id THEN
                RAISE EXCEPTION 'procedure cannot move to another request';
            END IF;
            IF TG_OP = 'INSERT' THEN
                SELECT status INTO parent_status FROM auth_requests WHERE id = NEW.request_id;
            ELSE
                SELECT status INTO parent_status FROM auth_requests WHERE id = OLD.request_id;
            END IF;
            IF parent_status IN {TERMINAL} THEN
                RAISE EXCEPTION 'decided request is final';
            END IF;
            IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
    """)
    op.execute("""
        CREATE TRIGGER request_procedures_final
        BEFORE INSERT OR UPDATE OR DELETE ON request_procedures
        FOR EACH ROW EXECUTE FUNCTION forbid_change_of_decided_procedure()
    """)


def downgrade() -> None:
    for table in (
        "notifications",
        "submission_attempts",
        "phi_access_log",
        "audit_events",
        "request_procedures",
        "auth_requests",
        "denial_reasons",
        "users",
        "reviewers",
        "coverages",
        "member_practice_links",
        "practice_providers",
        "providers",
        "practices",
        "members",
    ):
        op.drop_table(table)
    op.execute("DROP FUNCTION forbid_change_of_decided_procedure()")
    op.execute("DROP FUNCTION forbid_change_of_decided_request()")
    op.execute("DROP FUNCTION forbid_mutation()")
