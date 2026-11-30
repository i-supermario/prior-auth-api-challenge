# Prior Authorization API Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A FastAPI + PostgreSQL prior-authorization API where provider offices submit requests, reviewers claim and decide them, members/offices/admins see what they're allowed to, and every step is provably audited.

**Architecture:** routes → services → database. One HTTP-only router + schema module per audience (`api/office.py`, `api/reviewer.py`, `api/member.py`, `api/admin.py`), each guarded by its role. Each route calls one method on an injected service class (`app/services/`), which runs the queries, writes audit events in the same transaction as each state change, and commits. Shared business rules are pure functions in `app/rules/` that never touch the database. Postgres CHECK constraints and triggers enforce the compliance invariants independently of app code.

**Tech Stack:** Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2.0 (sync), Alembic, psycopg 3, PostgreSQL 16, PyJWT, pytest, uv, ruff, Docker Compose.

**Spec:** [2026-11-25-prior-auth-api-design.md](2026-11-25-prior-auth-api-design.md) (requirements: [CHALLENGE.md](CHALLENGE.md)). Updated 2026-11-29: names, files and tests below match the code as it is now, after the refactors.

**Time budget:** 2 days. Day 1 = Tasks 1–8. Day 2 = Tasks 9–14.

## Global Constraints

- All routes under `/v1`. Health check at `/v1/health` (no auth).
- Roles are exactly: `member`, `office`, `reviewer`, `admin`.
- Request statuses are exactly: `submitted`, `in_review`, `approved`, `denied`, `partially_approved`.
- Every error response is `application/problem+json`: `{type, title, status, detail, request_id, errors: [{field, code, message}]}`; `type` = `urn:priorauth:error:<CODE>`.
- Validation returns **all** errors at once, never only the first.
- Every state change writes an `audit_events` row in the **same transaction**.
- Every GET returning PHI writes exactly one `phi_access_log` row per HTTP call.
- No PHI in application logs: log only request id, method, route, status, user id, duration.
- Requests the caller may not see → 404 (`NOT_FOUND`), never 403.
- "Today" for date rules = the submitting practice's local date (`practices.timezone`, IANA).
- A service reads `datetime.now(UTC)` once, when it is built, so one request uses one moment. Tests freeze the clock with time-machine (`frozen_now` fixture).
- Seed entity ids are readable text (`mem_alice`, `prac_maine`); `prior_auth_requests.id` is UUID.
- Synthetic data only.
- Config only via env vars: `DATABASE_URL`, `JWT_SECRET`, `LOG_LEVEL` (and `TEST_DATABASE_URL`, read only by the tests).

## Review Focus

1. **Lower-case or padded codes** (`" j45.909 "`, `"g0283"`): an office expects these to be accepted. Strip and upper-case before validating, and store the normalized form. *Test in Task 5 (`test_duplicate_procedure` runs after normalizing).*
2. **Open-ended coverage** (`end_date` NULL): it must count as active for any DOS on or after `start_date`. *Test in Task 5.*
3. **Double-submitted decision** (same reviewer sends the decision twice): the second call returns 409 `INVALID_STATE`, and there is exactly one `decided` audit event. *Test in Task 9.*
4. **Reassign to a missing reviewer, or to the current assignee**: 422 with a field error, not a 500 and not a silent no-op audit event. *Rule in `rules/reassignment.py`.*
5. **Missing, malformed or expired `Authorization` header, and malformed JSON bodies**: 401 or 422 problem+json in the standard error shape, never FastAPI's default `{"detail": ...}` and never a 500. *Tests in Task 3.*

---

## File map

```
pyproject.toml  docker-compose.yml  Dockerfile  .env.example  alembic.ini  README.md
app/
  main.py                 create_app(): routers, error handlers, middleware, lifespan (disposes the engine)
  config.py               Settings (pydantic-settings)
  errors.py               FieldError, DomainError + subclasses (each with status and default code)
  auth.py                 Role, CurrentUser, get_current_user, CurrentUserDep, require_role, *_only guards
  request_context.py      route_template, RequestContext, RequestContextDep
  db/session.py           engine (one pool), get_db, SessionDep
  db/models.py            all ORM models; RequestStatus, Outcome, AuditAction enums
  api/office.py reviewer.py member.py admin.py   HTTP only; role guard on each APIRouter
  api/errors.py           problem+json handlers
  api/middleware.py       request id, one PHI-free log line, 500 safety net
  services/submission.py  SubmissionService (+ SubmissionServiceDep)
  services/review.py      ReviewService: list_queue, claim_request, decide_request
  services/request_reads.py  RequestReadService: list_requests, get_request (every role)
  services/notifications.py  NotificationService: list_notifications, acknowledge_notification
  services/admin.py       AdminService: reassign_request, list_audit_events,
                          list_submission_attempts, list_reviewer_workload
  services/audit.py       AuditService: record_event, log_phi_access
  rules/medical_codes.py  normalize_code, classify_procedure_code, is_valid_icd10
  rules/submission.py     local_today, add_one_year, normalize_submission, validate_submission
  rules/decision.py       validate_decision, status_from_outcomes
  rules/reassignment.py   REASSIGNABLE, validate_reassignment
  rules/visibility.py     visible_requests_query
  rules/conflict_of_interest.py  conflict_of_interest_clause
  schemas/common.py office.py reviewer.py member.py admin.py   request/response/query models
migrations/versions/0001_initial.py
scripts/seed.py           seed(db, today: date) -> None; CLI: python -m scripts.seed
scripts/make_token.py     CLI: python -m scripts.make_token <user_id> [--hours 24]
docs/partner-guide.md
tests/conftest.py  tests/test_*.py (one file per task area)
```

---

### Task 1: Project skeleton, error format, request id

**Files:**
- Create: `pyproject.toml`, `docker-compose.yml`, `Dockerfile`, `.env.example`, `.gitignore`, `app/main.py`, `app/api/errors.py`, `app/api/middleware.py`, `app/request_context.py`, `app/config.py`, `app/errors.py`, `tests/conftest.py`

**Interfaces:**
- Produces:
  - `app.main.create_app() -> FastAPI`
  - `app.errors.FieldError(BaseModel)`: `field: str`, `code: str`, `message: str`
  - `app.errors.DomainError(Exception)` with `__init__(self, detail: str, errors: list[FieldError] | None = None, *, code: str = "")` and class attributes `status: int` and a default `code`. Subclasses: `ValidationFailed` (422, `VALIDATION_FAILED`), `NotFound` (404, `NOT_FOUND`), `Forbidden` (403, `FORBIDDEN`), `Unauthenticated` (401, `UNAUTHENTICATED`), `Conflict` (409, `CONFLICT`). Pass `code=` only for a more specific code, e.g. `Forbidden("...", code="WRONG_ROLE")`.
  - `request.state.request_id: str`, which reads `X-Request-ID` from the request or generates a uuid4 hex, and is echoed in the response header.

- [ ] **Step 1:** `git init`. Add dependencies with `uv add fastapi uvicorn[standard] pydantic-settings sqlalchemy psycopg[binary] alembic pyjwt` and `uv add --dev pytest httpx ruff`. In `docker-compose.yml`, define `db` (postgres:16, creating databases `priorauth` and `priorauth_test` through an init script) and `api` (built from the Dockerfile, running `alembic upgrade head && uvicorn app.main:create_app --factory --host 0.0.0.0`).
- [ ] **Step 2:** Smoke-check by hand: `GET /v1/health` echoes `X-Request-ID`, and an unknown route returns 404 problem+json with the same `request_id`. (The skeleton tests were later removed as plumbing; the API tests cover the error shape.)
- [ ] **Step 3:** `docker compose up -d` and check the same two calls against the running container.
- [ ] **Step 4:** Implement `create_app()` with the middleware and handlers for `DomainError`, Starlette `HTTPException` and `RequestValidationError`. Map each Pydantic error to a `FieldError` with `field` = loc joined by `.` minus the leading `body`, `code` = `INVALID_FIELD`, and `message` = Pydantic's msg. The logging middleware logs one line per request, containing only the fields listed in Global Constraints.
- [ ] **Step 6:** Commit: `feat: project skeleton with problem+json errors and request ids`

---

### Task 2: Schema, migration, DB-enforced invariants

**Files:**
- Create: `app/db/session.py`, `app/db/models.py`, `alembic.ini`, `migrations/env.py`, `migrations/versions/0001_initial.py`, `tests/test_db_invariants.py`
- Modify: `tests/conftest.py` (adds the `db` fixture)

**Interfaces:**
- Produces:
  - `engine` (one connection pool per process), `get_db() -> Iterator[Session]` (one session per request, `expire_on_commit=False`) and `SessionDep`.
  - ORM classes `Member, Practice, Provider, MemberPracticeLink, Coverage, Reviewer, User, DenialReason, PriorAuthRequest, RequestProcedure, AuditEvent, PhiAccessLog, SubmissionAttempt, Notification`, with columns exactly as in spec §6. Additional columns: `prior_auth_requests.idempotency_body_hash text`, `notifications.acknowledged_at` (in place of `delivered_at`), and `request_procedures.code_system` inferred by the code (Task 5).
  - Relationships: `PriorAuthRequest.procedures` (ordered by id) and `.practice`, `RequestProcedure.denial_reason`, `Notification.request`.
  - Fixture `db`: one Session per test, bound to a connection with an outer transaction that is rolled back after the test (`join_transaction_mode="create_savepoint"`). Alembic runs `upgrade head` once per test session against `TEST_DATABASE_URL`.
- Migration DDL must include:
  - `CHECK (status IN (...five...))`
  - `CHECK (status <> 'in_review' OR assigned_reviewer_id IS NOT NULL)`
  - `CHECK (status NOT IN ('approved','denied','partially_approved') OR (decided_at IS NOT NULL AND decided_by_reviewer_id IS NOT NULL))`
  - `CHECK (units BETWEEN 1 AND 999)`, `CHECK (units <= 30 OR units_confirmed)`
  - `CHECK (outcome IS NULL OR outcome IN ('approved','denied'))`, `CHECK (outcome <> 'denied' OR denial_reason_code IS NOT NULL)`
  - `UNIQUE (request_id, code)`, `UNIQUE (practice_id, idempotency_key)`
  - `users` CHECK: exactly the affiliation column that matches `role` is non-null (admin has none).
  - Trigger `forbid_mutation()` raising `'append-only table'` on UPDATE/DELETE of `audit_events` and `phi_access_log`.
  - Trigger on `prior_auth_requests` that raises `'decided request is final'` when `OLD.status` is terminal. Trigger on `request_procedures` that raises the same error when its parent request is terminal. Ordering consequence for Task 9: update procedures first, then the request row.

- [ ] **Step 1: Write failing tests** in `tests/test_db_invariants.py`. Insert minimal rows directly with the ORM, then flush. Use `pytest.raises(IntegrityError)` for CHECKs and `pytest.raises(DBAPIError, match="...")` for triggers:

```python
def test_terminal_status_requires_decider(db, request_row): ...   # status='approved', decided_by None → IntegrityError
def test_audit_events_are_append_only(db, request_row): ...       # update → match="append-only table"
def test_audit_events_cannot_be_deleted(db, request_row): ...     # delete → same
def test_decided_request_is_final(db, decided_request_row): ...   # change status → match="decided request is final"
def test_decided_procedure_is_final(db, decided_request_row): ... # change outcome → same
```

  Fixtures `request_row` and `decided_request_row` live in this test file and build a member, practice, user and request directly.
- [ ] **Step 2:** `docker compose up -d db`, then `uv run pytest tests/test_db_invariants.py -v`. Expected: FAIL (tables don't exist).
- [ ] **Step 3:** Write the models and the hand-written migration `0001_initial.py`. Constraints and triggers go in `op.execute(...)` SQL.
- [ ] **Step 4:** Run the tests. Expected: PASS. Also run `uv run alembic upgrade head && uv run alembic downgrade base && uv run alembic upgrade head` against the dev DB. Expected: no errors.
- [ ] **Step 5:** Commit: `feat: schema with db-enforced decision and audit invariants`

---

### Task 3: Seed data, fake identity, role guards

**Files:**
- Create: `scripts/seed.py`, `scripts/make_token.py`, `app/auth.py`, `tests/test_auth.py`
- Modify: `tests/conftest.py`

**Interfaces:**
- Consumes: models (Task 2), `Unauthenticated` and `Forbidden` (Task 1).
- Produces:
  - `scripts.seed.seed(db: Session, today: date) -> None`, idempotent: every row is upserted by primary key (append-only tables can't be truncated).
  - `app.auth.Role(StrEnum)` with the four roles.
  - `@dataclass(frozen=True) CurrentUser(user_id: str, role: Role, member_id: str | None, practice_id: str | None, reviewer_id: str | None)`.
  - `get_current_user(request, db) -> CurrentUser` (exposed as `CurrentUserDep`): decodes the HS256 bearer token (`sub`, `role`, `exp`), loads `users`, and raises `Unauthenticated` if the header is missing or malformed, the token is expired or badly signed, the user is unknown, or the token role ≠ the DB role.
  - `require_role(*roles: Role) -> Callable[..., CurrentUser]`, a FastAPI dependency that raises `Forbidden(code="WRONG_ROLE")`, and the guards `office_only`, `reviewer_only`, `member_only`, `admin_only`, each applied once per router with `APIRouter(dependencies=[Depends(...)])`.
  - `scripts.make_token.make_token(user_id: str, role: str, hours: int = 24) -> str`.
  - Fixtures: `seeded` (runs `seed(db, date(2026, 11, 25))`), `frozen_now` (autouse; freezes the clock with time-machine at `2026-11-25T18:00:00Z`; setting `frozen_now.value` moves it), `as_user(user_id) -> TestClient` (with Bearer header, sharing the test `db` through a `get_db` override).
- Seed contents (exact ids, since later tests rely on them). `T` = `today`:
  - Practices: `prac_maine` (America/New_York), `prac_denver` (America/Denver), `prac_hawaii` (Pacific/Honolulu).
  - Providers (offices/hospitals): `prov_coastal` owns prac_maine and prac_hawaii; `prov_rockies` owns prac_denver.
  - Members, links and coverage:
    - `mem_alice`: maine; coverage from T−365, open-ended.
    - `mem_bob`: denver; coverage T−365 to T+30.
    - `mem_carol`: hawaii; coverage from T+60, open-ended.
    - `mem_dan`: maine and hawaii; coverage from T−365, open-ended.
    - `mem_eve`: denver; no coverage.
    - `mem_frank`: no links; coverage from T−365, open-ended.
  - Reviewers: `rev_nurse` (RN, no practice), `rev_doc` (MD, no practice), `rev_smith` (MD, also sees patients at `prac_maine`).
  - Users:
    - members: `u_alice`, `u_bob`, `u_carol`, `u_dan`, `u_eve`, `u_frank`
    - offices: `u_maine_1`, `u_maine_2`, `u_denver_1`, `u_hawaii_1`
    - reviewers: `u_rev_nurse`, `u_rev_doc`, `u_rev_smith`
    - admin: `u_admin`
  - Denial reasons:
    - `NOT_MEDICALLY_NECESSARY`, member label "Not medically necessary"
    - `INSUFFICIENT_DOCUMENTATION`, "More information was needed"
    - `NOT_COVERED`, "Not covered by your plan"
    - `EXPERIMENTAL`, "Considered experimental or investigational"

- [ ] **Step 1: Write failing tests** in `tests/test_auth.py`. Each one mounts a throwaway route on a test app guarded by `require_role(Role.admin)` or `require_role(Role.office)`:

```python
def test_missing_header_401(...):       assert r.status_code == 401 and r.json()["errors"] == [] and r.json()["type"].endswith("UNAUTHENTICATED")
def test_expired_token_401(...): ...
def test_bad_signature_401(...): ...
def test_wrong_role_403(...):           assert r.json()["type"].endswith("WRONG_ROLE")
```

- [ ] **Step 2:** Run `uv run pytest tests/test_auth.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement `seed`, `auth.py` and `make_token`. The seed CLI uses `date.today()`. The `make_token` CLI looks up the role from the DB and prints the token.
- [ ] **Step 4:** Run the tests. Expected: PASS.
- [ ] **Step 5:** Commit: `feat: seed data, jwt identity, role guards`

---

### Task 4: Audit and PHI-access recording

**Files:**
- Create: `app/services/audit.py`

**Interfaces:**
- Consumes: `CurrentUser`, models, `RequestContext`.
- Produces:
  - `AuditService(db: SessionDep, current_user: CurrentUserDep, context: RequestContextDep)` and `AuditServiceDep`, injected into every other service as `audit`. Neither method commits: the caller's transaction owns the row.
  - `record_event(action: AuditAction, request_id: UUID | None, details: dict) -> AuditEvent`. `AuditAction` is `submitted`, `claimed`, `reassigned`, `decided`, `notification_acknowledged`; `occurred_at` is set by the DB.
  - `log_phi_access(request_ids: list[UUID], attempt_ids: list[int] | None = None) -> None`, taking the route and request id from the context.
- [ ] **Step 1:** Implement. Coverage comes from the API tests (`test_audit_trail_full_lifecycle_in_order`, the PHI-logging tests); the original unit tests for this module were later removed as duplicates.
- [ ] **Step 5:** Commit: `feat: audit and phi access recording`

---

### Task 5: Submission validation rules (pure functions)

**Files:**
- Create: `app/rules/medical_codes.py`, `app/rules/submission.py`, `app/schemas/office.py` (input models), `tests/test_submission_rules.py`

**Interfaces:**
- Produces:
  - `medical_codes.normalize_code(raw: str) -> str` (strip, then upper).
  - `medical_codes.classify_procedure_code(code: str) -> Literal["CPT","HCPCS"] | None`, with CPT `^\d{4}[0-9FT]$` and HCPCS `^[A-V]\d{4}$`.
  - `medical_codes.is_valid_icd10(code: str) -> bool`, with `^[A-TV-Z][0-9][0-9A-Z](\.[0-9A-Z]{1,4})?$`.
  - `schemas.office.ProcedureIn(code: str, units: int, units_confirmed: bool = False)`.
  - `SubmissionIn(member_id: str, diagnosis_code: str, date_of_service: date, procedures: list[ProcedureIn], clinical_note: str | None = None)`. Pydantic checks types only; every business rule lives in `rules/`.
  - `rules.submission.local_today(tz: str, now: datetime) -> date`.
  - `rules.submission.normalize_submission(payload) -> SubmissionIn` (codes trimmed and upper-cased) and `validate_submission(practice: Practice, payload: SubmissionIn, today: date, *, is_linked: bool, coverages: list[Coverage]) -> list[FieldError]`, which returns all errors and never touches the database: the service fetches the link and the coverages. Field paths: `member_id`, `date_of_service`, `diagnosis_code`, `procedures`, `procedures[<i>].code`, `procedures[<i>].units`, `clinical_note`. Error codes and messages follow spec §7 exactly. Messages name the offending value and say how to fix it. If the member isn't linked, skip the coverage check.
  - The upper bound is `add_one_year(today)`, the same month and day next year, with Feb 29 → Feb 28.

- [ ] **Step 1: Write failing tests**, one per rule plus the edge cases. Use `seeded` with `today = date(2026, 11, 25)`:

```python
def test_valid_submission_has_no_errors(): assert validate(...) == []
def test_member_not_linked():            codes == ["MEMBER_NOT_LINKED"]             # mem_frank from prac_maine
def test_unknown_member_looks_the_same_as_unlinked(): same error and message
def test_no_coverage():                  ["NO_ACTIVE_COVERAGE"]                      # mem_eve from prac_denver
def test_coverage_not_started():         ["NO_ACTIVE_COVERAGE"]                      # mem_carol, DOS T+10
def test_date_today_allowed():           []
def test_date_in_past():                 ["DATE_IN_PAST"]; "retro review" in msg
def test_date_beyond_one_year():         ["DATE_TOO_FAR"]; "2027-11-25" in msg
def test_feb29_plus_one_year(): assert add_one_year(date(2028,2,29)) == date(2029,2,28)
def test_local_today_hawaii_vs_maine():
    now = datetime(2026,11,26,8,0,tzinfo=UTC)
    assert local_today("America/New_York", now) == date(2026,11,26)
    assert local_today("Pacific/Honolulu", now) == date(2026,11,25)
def test_no_procedures():                ["NO_PROCEDURES"]
def test_invalid_procedure_code():       field == "procedures[0].code", code == "INVALID_PROCEDURE_CODE"   # "9921"
def test_duplicate_procedure():          ["DUPLICATE_PROCEDURE"]   # duplicates detected after normalizing
def test_zero_units():                   ["INVALID_UNITS"]
def test_31_units_need_confirmation():   ["UNITS_NEED_CONFIRMATION"]; "units_confirmed" in msg
def test_31_units_confirmed_ok():        []
def test_invalid_icd10():                ["INVALID_DIAGNOSIS_CODE"]   # "J45.90912" (ICD-10-CM allows up to 4 chars after the dot, e.g. S72.001A)
def test_note_too_long():                ["NOTE_TOO_LONG"]           # 10_001 chars
def test_all_errors_returned_together(): set(codes) == {"DATE_IN_PAST","INVALID_DIAGNOSIS_CODE","INVALID_PROCEDURE_CODE","UNITS_NEED_CONFIRMATION"}
```

- [ ] **Step 2:** Run `uv run pytest tests/test_submission_rules.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement. Coverage counts as active when `start_date <= dos AND (end_date IS NULL OR end_date >= dos)`.
- [ ] **Step 4:** Run the tests. Expected: PASS.
- [ ] **Step 5:** Commit: `feat: submission validation with actionable errors`

---

### Task 6: Submit endpoint, idempotency, submission attempts

**Files:**
- Create: `app/api/office.py` (POST only for now), `app/schemas/common.py`, `tests/test_submit_api.py`
- Create: `app/services/submission.py`. Modify: `app/main.py` (mount the office router)

**Interfaces:**
- Consumes: `validate_submission`, `local_today`, `AuditService`, `office_only`.
- Produces:
  - `SubmissionService(db, current_user, context, audit)` and `SubmissionServiceDep`. `submit_request(body: dict, idempotency_key: str | None) -> tuple[PriorAuthRequest, bool]`, where the bool is `created`: it parses the raw body, validates, creates (or replays) the request, records the attempt and commits. It raises `ValidationFailed` or `Conflict(code="IDEMPOTENCY_KEY_REUSED")`. `create_request(payload, idempotency_key)` does the create-or-replay part, with a savepoint so a lost race on the same key replays the winner.
  - `schemas.office.OfficeRequestOut`: `id, member_id, practice_id, status, diagnosis_code, date_of_service, clinical_note, submitted_at, decided_at, procedures: list[OfficeProcedureOut(id, code, code_system, units, outcome, denial_reason_code)]`. It has no rationale field and no reviewer field.
  - Route `POST /v1/office/requests` returns 201 for a new request and 200 for an idempotent replay.
- Transaction boundaries: the `submission_attempts` row is written in the same session: on rejection the main transaction is rolled back first, then the attempt is written and committed, so rejections are kept. The accepted path writes `prior_auth_requests`, `request_procedures` and audit `submitted` (details: procedure codes and units, no note) in the main transaction. The body hash is sha256 over `payload.model_dump_json()` after normalization.
- Rejected submissions don't reserve the idempotency key.

- [ ] **Step 1: Write failing tests:**

```python
def test_submit_creates_request(as_user, seeded, frozen_now):
    r = as_user("u_maine_1").post("/v1/office/requests", json=VALID_ALICE)
    assert r.status_code == 201 and r.json()["status"] == "submitted"
def test_submit_writes_audit_event(...): actions == ["submitted"], actor_user_id == "u_maine_1"
def test_rejection_is_problem_json_with_all_errors(...): r.status_code == 422; {e["code"] for e in r.json()["errors"]} == {...}
def test_rejected_attempt_is_recorded(...): attempt.outcome == "rejected"; attempt.errors[0]["code"] == ...; attempt.http_request_id == r.headers["X-Request-ID"]
def test_accepted_attempt_links_request(...): attempt.prior_auth_request_id == UUID(r.json()["id"])
def test_idempotent_replay_returns_same_request(...): second.status_code == 200 and second.json()["id"] == first.json()["id"]; one audit event
def test_idempotency_key_reuse_with_different_body_409(...)
def test_non_office_role_403(...)    # u_alice
def test_concurrent_insert_with_same_key_replays(...): the lookup misses once, the insert hits the unique key, the winner is replayed
```

- [ ] **Step 2:** Run them. Expected: FAIL. **Step 3:** Implement. **Step 4:** Run them. Expected: PASS.
- [ ] **Step 5:** Commit: `feat: submit endpoint with idempotency and attempt log`

---

### Task 7: Visibility and office read endpoints

**Files:**
- Create: `app/rules/visibility.py`, `app/services/request_reads.py`, `tests/test_visibility.py`
- Modify: `app/api/office.py`

**Interfaces:**
- Produces:
  - `visible_requests_query(current_user: CurrentUser) -> Select[tuple[PriorAuthRequest]]`:
    - member: `member_id = current_user.member_id`
    - office: `practice_id = current_user.practice_id`
    - reviewer: `assigned_reviewer_id = current_user.reviewer_id OR decided_by_reviewer_id = current_user.reviewer_id`
    - admin: all
    It only builds the query; services run it.
  - `RequestReadService(db, current_user, audit)` and `RequestReadServiceDep`: `list_requests(*, limit, offset, status=None, practice_id=None, reviewer_id=None, member_id=None)` and `get_request(request_id)` (`NotFound` for missing and invisible alike). Both log PHI access and commit; every role's list/get routes use this one service.
  - Routes `GET /v1/office/requests` (query model `OfficeRequestQuery`: `status?`, `limit=50`, `offset=0`) and `GET /v1/office/requests/{id}`.
- [ ] **Step 1: Write failing tests:** `test_office_sees_own_practice_requests_including_colleagues` (u_maine_2 sees u_maine_1's request), `test_office_cannot_see_other_practice_request_for_shared_patient` (mem_dan: a Hawaii request is invisible to Maine, which gets 404), `test_list_logs_one_phi_access_row_with_all_ids`, `test_detail_logs_phi_access`, `test_visible_requests_by_role`, `test_reviewer_sees_assigned_and_decided_only`.
- [ ] **Step 2:** Run them. Expected: FAIL. **Step 3:** Implement. **Step 4:** Run them. Expected: PASS.
- [ ] **Step 5:** Commit: `feat: request visibility and office reads`

---

### Task 8: Reviewer queue, claim, conflict of interest

**Files:**
- Create: `app/rules/conflict_of_interest.py`, `app/services/review.py`, `app/api/reviewer.py`, `app/schemas/reviewer.py`, `tests/test_review_claim.py`
- Modify: `app/main.py`

**Interfaces:**
- Produces:
  - `conflict_of_interest_clause(reviewer_id, member_id) -> Exists`: the reviewer's own `practice_id` is linked to that member in `member_practice_links`. `member_id` is a value or a column, so the queue and the single-request checks share one definition.
  - `ReviewService(db, current_user, audit)` and `ReviewServiceDep`:
    - `list_queue(*, limit, offset) -> list[PriorAuthRequest]`: status `submitted`, ordered by `submitted_at`, conflicted requests excluded in SQL; logs PHI access.
    - `claim_request(request_id) -> PriorAuthRequest`. It checks the conflict first and raises `Forbidden(code="REVIEWER_CONFLICT")`, then runs an atomic `UPDATE prior_auth_requests SET status='in_review', assigned_reviewer_id=:r, assigned_at=:now WHERE id=:id AND status='submitted' RETURNING id`; no row means `Conflict(code="ALREADY_CLAIMED")` (`NotFound` if the request doesn't exist). It writes audit `claimed` and commits.
  - `schemas.reviewer.ReviewerRequestOut` = `OfficeRequestOut` fields plus `assigned_reviewer_id` and per-procedure `rationale`.
  - Routes: `GET /v1/reviewer/queue`, `POST /v1/reviewer/requests/{id}/claim`, `GET /v1/reviewer/requests`, `GET /v1/reviewer/requests/{id}`. The GETs log PHI access.
- [ ] **Step 1: Write failing tests:**
  - `test_queue_oldest_first`
  - `test_queue_hides_conflicted_requests_from_rev_smith`: mem_alice is linked to prac_maine, where rev_smith sees patients.
  - `test_queue_conflict_via_any_linked_practice`: a Hawaii request for mem_dan is hidden from rev_smith, because Dan is also linked to Maine.
  - `test_claim_moves_to_in_review_and_audits`
  - `test_claim_conflicted_403`
  - `test_second_claim_409_already_claimed`
  - `test_reviewer_cannot_see_unassigned_request_detail_404`
  - `test_concurrent_claims_only_one_wins`: two threads with separate committed sessions on the test database (not the rollback fixture).
- [ ] **Step 2:** Run them. Expected: FAIL. **Step 3:** Implement. **Step 4:** Run them. Expected: PASS.
- [ ] **Step 5:** Commit: `feat: reviewer queue and claim with conflict check`

**End of Day 1 checkpoint:** `uv run pytest` is all green, and `docker compose up` plus the seed command lets you submit and claim with curl.

---

### Task 9: Decisions

**Files:**
- Create: `tests/test_decide.py`
- Create: `app/rules/decision.py`. Modify: `app/services/review.py`, `app/api/reviewer.py`, `app/schemas/reviewer.py`

**Interfaces:**
- Produces:
  - `schemas.reviewer.ProcedureDecisionIn(procedure_id: int, outcome: Outcome, denial_reason_code: str | None = None, rationale: str | None = None)` and `DecisionIn(decisions: list[ProcedureDecisionIn])`.
  - `rules.decision.validate_decision(found, body, known_reasons: set[str]) -> list[FieldError]` and `status_from_outcomes(outcomes) -> RequestStatus`, both pure.
  - `ReviewService.decide_request(request_id, body: DecisionIn) -> PriorAuthRequest`. Checks, in order:
    1. visible (`NotFound`)
    2. `status == 'in_review'`, else `Conflict(code="INVALID_STATE")`
    3. assignee == current_user, else `Forbidden(code="NOT_ASSIGNEE")`
    4. no conflict of interest (links can change after the claim), else `Forbidden(code="REVIEWER_CONFLICT")`
    5. body checks (`validate_decision`), collecting all errors into `ValidationFailed`:
       - `UNKNOWN_PROCEDURE` (`decisions[i].procedure_id`)
       - `DUPLICATE_DECISION`
       - `DECISION_INCOMPLETE` (field `decisions`, message lists the missing procedure codes)
       - `DENIAL_REASON_REQUIRED`
       - `UNKNOWN_DENIAL_REASON`, `REASON_NOT_ALLOWED`, `RATIONALE_TOO_LONG`

    Then lock the row (`SELECT ... FOR UPDATE`) and re-check the status and assignee. Update the procedures **before** the request row (because of the trigger in Task 2). Set status `approved`, `denied` or `partially_approved`, plus `decided_at` and `decided_by_reviewer_id`. Write audit `decided` (details: a list of `{procedure_id, code, outcome, denial_reason_code}`, without rationale) and a `notifications` row (`kind='decision'`, `practice_id` = the request's practice). All of this happens in one transaction.
  - Route `POST /v1/reviewer/requests/{id}/decision` returns 200 with `ReviewerRequestOut`.
- [ ] **Step 1: Write failing tests:**
  - `test_all_approved_status_approved`
  - `test_all_denied_status_denied`
  - `test_mixed_partially_approved`
  - `test_decision_records_decider_and_time`
  - `test_deny_without_reason_422`
  - `test_incomplete_decision_422_lists_missing_codes`
  - `test_all_errors_returned_at_once`
  - `test_not_assignee_403`
  - `test_unclaimed_request_409_invalid_state`
  - `test_conflict_after_claim_403`
  - `test_second_decision_409_and_single_decided_event` (Review Focus 3)
  - `test_decision_creates_notification_for_practice`
  - `test_reassigned_away_reviewer_cannot_decide`
  - `test_reassignment_between_load_and_lock_is_caught`: a reassignment lands after the request was loaded but before the lock; the locked re-check rejects the decision.
- [ ] **Step 2:** Run them. Expected: FAIL. **Step 3:** Implement. **Step 4:** Run them. Expected: PASS.
- [ ] **Step 5:** Commit: `feat: per-procedure decisions, final and audited`

---

### Task 10: Member endpoints and leak guard

**Files:**
- Create: `app/api/member.py`, `app/schemas/member.py`, `tests/test_member.py`
- Modify: `app/main.py`

**Interfaces:**
- Produces:
  - `schemas.member.MemberRequestOut`: `id, status, date_of_service, submitted_at, decided_at, practice_name, procedures: list[MemberProcedureOut(code, units, outcome, denial_reason: str | None)]`. `denial_reason` is the **member_label**. There are no note, rationale, reviewer or diagnosis fields. Set `model_config = ConfigDict(extra="forbid")` on the output models; `practice_name` and `denial_reason` are read from `request.practice.name` and `procedure.denial_reason.member_label`.
  - Routes `GET /v1/member/requests` and `GET /v1/member/requests/{id}`, served by `RequestReadService`, both logging PHI access.
- [ ] **Step 1: Write failing tests:**
  - `test_member_sees_own_requests_only`: u_alice gets 404 on Bob's request.
  - `test_member_sees_per_procedure_outcome_and_label`: `"Not medically necessary"`.
  - `test_member_payload_never_contains_internal_fields`: walk the JSON recursively and assert none of the keys `clinical_note`, `rationale`, `assigned_reviewer_id`, `decided_by_reviewer_id`, `denial_reason_code` appear, and that the note and rationale *text values* don't appear anywhere in `r.text`. This needs a decided request with a note and a rationale.
  - `test_member_reads_log_phi_access`
- [ ] **Step 2:** Run them. Expected: FAIL. **Step 3:** Implement. **Step 4:** Run them. Expected: PASS.
- [ ] **Step 5:** Commit: `feat: member view without internal fields`

---

### Task 11: Admin: oversight, reassignment, audit trail, support, workload

**Files:**
- Create: `app/rules/reassignment.py`, `app/services/admin.py`, `app/api/admin.py`, `app/schemas/admin.py`, `tests/test_admin.py`
- Modify: `app/main.py`

**Interfaces:**
- Produces:
  - `AdminService(db, current_user, audit)` and `AdminServiceDep`. `reassign_request(request_id, reviewer_id, reason) -> PriorAuthRequest` locks the row first. It is allowed from `submitted` (which becomes `in_review`) or `in_review` (`rules.reassignment.REASSIGNABLE`). It raises:
    - `ValidationFailed` from `validate_reassignment(found, reviewer, reason)`, with field `reviewer_id` (`UNKNOWN_REVIEWER`, `ALREADY_ASSIGNED`) or field `reason` (`REASON_REQUIRED`, `REASON_TOO_LONG`)
    - `Forbidden(code="REVIEWER_CONFLICT")`
    - `Conflict(code="INVALID_STATE")` for terminal requests

    It writes audit `reassigned` with details `{from, to, reason}` and commits.
  - `list_audit_events(request_id) -> list[AuditEvent]`, oldest first, PHI-logged.
  - `list_reviewer_workload() -> list[Row]` with `reviewer_id`, `name`, `open_requests`: every reviewer, with a count of `in_review` requests assigned to them (0 included). No PHI, so not logged.
  - `list_submission_attempts(*, http_request_id, practice_id, user_id, since, until, limit, offset) -> list[SubmissionAttempt]`, newest first, PHI-logged with `attempt_ids`.
  - Schemas: `AdminRequestOut` (everything, including rationale and reviewer ids), `AuditEventOut`, `SubmissionAttemptOut`, `ReviewerWorkloadOut(reviewer_id, name, open_requests)`; query models `RequestSearch` and `SubmissionAttemptSearch`.
  - Routes:
    - `GET /v1/admin/requests` (filters `status`, `practice_id`, `reviewer_id`, `member_id`; served by `RequestReadService`)
    - `GET /v1/admin/requests/{id}`
    - `POST /v1/admin/requests/{id}/reassign`
    - `GET /v1/admin/requests/{id}/audit`
    - `GET /v1/admin/submission-attempts`
    - `GET /v1/admin/reviewers/workload`

    Every GET except workload logs PHI access, with `attempt_ids` for attempts.
- [ ] **Step 1: Write failing tests:**
  - `test_admin_sees_all_requests`
  - `test_reassign_moves_ownership_and_audits`
  - `test_old_assignee_can_no_longer_decide_404`
  - `test_reassign_to_conflicted_reviewer_403`
  - `test_reassign_decided_request_409`
  - `test_audit_trail_full_lifecycle_in_order`: actions == `["submitted","claimed","reassigned","decided"]`, each with an actor and a timestamp.
  - `test_support_finds_rejected_attempt_by_request_id`
  - `test_workload_counts_open_per_reviewer_including_zero`
  - `test_non_admin_403_on_every_admin_route`: parametrized over the routes.
- [ ] **Step 2:** Run them. Expected: FAIL. **Step 3:** Implement. **Step 4:** Run them. Expected: PASS.
- [ ] **Step 5:** Commit: `feat: admin oversight, reassignment, audit trail, support lookup, workload`

---

### Task 12: Office notifications

**Files:**
- Create: `app/services/notifications.py`, `tests/test_notifications.py`
- Modify: `app/api/office.py`, `app/schemas/office.py`

**Interfaces:**
- Produces:
  - `NotificationService(db, current_user, audit)` and `NotificationServiceDep`. `list_notifications(*, unacknowledged, limit, offset) -> list[Notification]`, oldest first, PHI-logged.
  - `acknowledge_notification(notification_id) -> Notification` (row locked): `NotFound` if it belongs to another practice; idempotent if already acknowledged; writes audit `notification_acknowledged`.
  - `NotificationOut(id, kind, request_id, request_status, created_at, acknowledged_at)`, with `request_status` read from `notification.request.status`; query model `NotificationQuery`.
  - Routes `GET /v1/office/notifications?unacknowledged=true` and `POST /v1/office/notifications/{id}/acknowledge`.
- [ ] **Step 1: Write failing tests:**
  - `test_decision_notification_visible_to_submitting_practice`
  - `test_other_practice_cannot_see_or_ack_404`
  - `test_ack_removes_from_unacknowledged`
- [ ] **Step 2:** Run them. Expected: FAIL. **Step 3:** Implement. **Step 4:** Run them. Expected: PASS.
- [ ] **Step 5:** Commit: `feat: decision notifications for offices`

---

### Task 13: Partner-ready API docs

**Files:**
- Create: `docs/partner-guide.md`, `tests/test_phi_logging.py`
- Modify: the schema modules (add `json_schema_extra` examples), the routers (`responses=error_responses(...)` listing problem+json for 401/403/404/409/422, plus `summary` and `description` on every route), and `app/main.py` (title "Prior Authorization API", version "1.0.0", a tag per audience, and `document_submit_body`, which adds `SubmissionIn` to the spec because the submit route reads a raw dict).

- [ ] **Step 1:** Write the guide's sections: Authentication, Request lifecycle (status diagram), Submitting (with a full example request and a 422 response), Idempotency and retries, Error format and the full error-code table, Reading results, Notifications polling, Versioning (`/v1`), Support (quote `X-Request-ID`).
- [ ] **Step 2:** Write `test_phi_get_logs_exactly_one_row`, parametrized over the plain list of the 12 GET routes that return PHI: each call writes exactly one `phi_access_log` row with its route template.
- [ ] **Step 3:** Run it. Expected: PASS.
- [ ] **Step 4:** Commit: `docs: partner guide and PHI-logging guard`

---

### Task 14: README and final verification

**Files:**
- Create: `README.md`

- [ ] **Step 1:** Write the README:
  - **How to run:** prerequisites (Docker, uv); `cp .env.example .env`; `docker compose up -d`; `docker compose exec api python -m scripts.seed`; `docker compose exec api python -m scripts.make_token u_maine_1`; curl examples for submit → claim → decide → member view → admin audit; `uv run pytest`.
  - **Layers:** routes (HTTP only) → services (one class per area, injected, commit) → pure rules → models; DB invariants; how to add the auditor role (a new router, schemas, Role value and visibility branch).
  - **Decisions and assumptions**, as "Requirement → what was unclear → decision" for every item in spec §7–§12 and §18: timezone "today", same-day, one year, the units override, format-only codes, conservative conflict, practice-level office visibility, member denial label, 404 vs 403, PHI access log, poll-based notifications, no ordering provider, idempotency rules.
  - **Running on AWS:** ECS/App Runner + RDS, env vars, migrations as a one-off task. No IaC included.
  - **How I used AI:** leave a heading with a `<!-- author fills in -->` placeholder. This section must be in the author's own words.
- [ ] **Step 2: Verify:** `uv run ruff check . && uv run pytest -v`. Expected: 0 lint errors, all tests pass. Then, from a clean state, `docker compose down -v && docker compose up -d --build`, run the seed, and walk through the README curl sequence by hand. Expected: each response matches the README.
- [ ] **Step 3:** Commit: `docs: readme with run steps and decisions`
