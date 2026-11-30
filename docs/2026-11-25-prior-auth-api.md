# Prior Authorization API Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A FastAPI + PostgreSQL prior-authorization API where provider offices submit requests, reviewers claim and decide them, members/offices/admins see what they're allowed to, and every step is provably audited.

**Architecture:** One router + schema module per audience (`api/provider.py`, `api/reviewer.py`, `api/member.py`, `api/admin.py`) over a framework-free `domain/` layer that owns every business rule and writes audit events in the same transaction as each state change. Postgres CHECK constraints and triggers enforce the compliance invariants independently of app code.

**Tech Stack:** Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2.0 (sync), Alembic, psycopg 3, PostgreSQL 16, PyJWT, pytest, uv, ruff, Docker Compose.

**Spec:** `docs/superpowers/specs/2026-11-25-prior-auth-api-design.md` (requirements: `docs/brief.md`)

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
- Current time comes only from the `get_now()` dependency (tests override it). No `datetime.now()` elsewhere.
- Seed entity ids are readable text (`mem_alice`, `prac_maine`); `prior_auth_requests.id` is UUID.
- Synthetic data only.
- Config only via env vars: `DATABASE_URL`, `TEST_DATABASE_URL`, `JWT_SECRET`, `LOG_LEVEL`.

## Review Focus

1. **Lower-case or padded codes** (`" j45.909 "`, `"g0283"`): an office expects these to be accepted. Strip and upper-case before validating, and store the normalized form. *Test in Task 5.*
2. **Open-ended coverage** (`end_date` NULL): it must count as active for any DOS on or after `start_date`. *Test in Task 5.*
3. **Double-submitted decision** (same reviewer sends the decision twice): the second call returns 409 `INVALID_STATE`, and there is exactly one `decided` audit event. *Test in Task 9.*
4. **Reassign to a missing reviewer, or to the current assignee**: 422 with a field error, not a 500 and not a silent no-op audit event. *Test in Task 11.*
5. **Missing, malformed or expired `Authorization` header, and malformed JSON bodies**: 401 or 422 problem+json in the standard error shape, never FastAPI's default `{"detail": ...}` and never a 500. *Tests in Tasks 1 and 3.*

---

## File map

```
pyproject.toml  docker-compose.yml  Dockerfile  .env.example  alembic.ini  README.md
app/
  main.py                 create_app(); mounts routers; error handlers; request-id + logging middleware
  config.py               Settings (pydantic-settings)
  clock.py                get_now() -> datetime (UTC, tz-aware)
  errors.py               FieldError, DomainError + subclasses, handlers
  auth.py                 Role, CurrentUser, get_current_user, require_role
  db/session.py           engine, SessionLocal, get_db
  db/models.py            all ORM models
  domain/codes.py         normalize_code, classify_procedure_code, is_valid_icd10
  domain/audit.py         record, log_phi_access
  domain/submission.py    local_today, validate_submission, submit
  domain/visibility.py    visible_requests_query, get_visible_request
  domain/review.py        has_conflict_of_interest, list_queue, claim, decide
  domain/admin.py         reassign, workload, search_submission_attempts
  domain/notifications.py list_notifications, acknowledge
  api/provider.py  api/reviewer.py  api/member.py  api/admin.py
  api/schemas/common.py provider.py reviewer.py member.py admin.py
migrations/versions/0001_initial.py
scripts/seed.py           seed(db, today: date) -> None; CLI: python -m scripts.seed
scripts/make_token.py     CLI: python -m scripts.make_token <user_id> [--hours 24]
docs/partner-guide.md
tests/conftest.py  tests/test_*.py (one file per task area)
```

---

### Task 1: Project skeleton, error format, request id

**Files:**
- Create: `pyproject.toml`, `docker-compose.yml`, `Dockerfile`, `.env.example`, `.gitignore`, `app/main.py`, `app/config.py`, `app/clock.py`, `app/errors.py`, `tests/conftest.py`, `tests/test_skeleton.py`

**Interfaces:**
- Produces:
  - `app.main.create_app() -> FastAPI`
  - `app.clock.get_now() -> datetime`
  - `app.errors.FieldError(BaseModel)`: `field: str`, `code: str`, `message: str`
  - `app.errors.DomainError(Exception)` with `__init__(self, code: str, detail: str, errors: list[FieldError] = [])` and a class attribute `status: int`. Subclasses: `ValidationFailed` (422, code `VALIDATION_FAILED`), `NotFound` (404), `Forbidden` (403), `Unauthenticated` (401), `Conflict` (409).
  - `request.state.request_id: str`, which reads `X-Request-ID` from the request or generates a uuid4 hex, and is echoed in the response header.
  - Fixture `client` (an unauthenticated `TestClient`).

- [ ] **Step 1:** `git init`. Add dependencies with `uv add fastapi uvicorn[standard] pydantic-settings sqlalchemy psycopg[binary] alembic pyjwt` and `uv add --dev pytest httpx ruff`. In `docker-compose.yml`, define `db` (postgres:16, creating databases `priorauth` and `priorauth_test` through an init script) and `api` (built from the Dockerfile, running `alembic upgrade head && uvicorn app.main:create_app --factory --host 0.0.0.0`).
- [ ] **Step 2: Write failing tests** in `tests/test_skeleton.py`:

```python
def test_health_echoes_request_id(client):
    r = client.get("/v1/health", headers={"X-Request-ID": "abc123"})
    assert r.status_code == 200 and r.headers["X-Request-ID"] == "abc123"

def test_generates_request_id(client):
    assert len(client.get("/v1/health").headers["X-Request-ID"]) == 32

def test_unknown_route_is_problem_json(client):
    r = client.get("/v1/nope")
    assert r.status_code == 404
    assert r.headers["content-type"].startswith("application/problem+json")
    assert r.json()["request_id"] == r.headers["X-Request-ID"]
```

- [ ] **Step 3:** Run `uv run pytest tests/test_skeleton.py -v`. Expected: FAIL (`create_app` is not defined).
- [ ] **Step 4:** Implement `create_app()` with the middleware and handlers for `DomainError`, Starlette `HTTPException` and `RequestValidationError`. Map each Pydantic error to a `FieldError` with `field` = loc joined by `.` minus the leading `body`, `code` = `INVALID_FIELD`, and `message` = Pydantic's msg. The logging middleware logs one line per request, containing only the fields listed in Global Constraints.
- [ ] **Step 5:** Run `uv run pytest tests/test_skeleton.py -v`. Expected: PASS.
- [ ] **Step 6:** Commit: `feat: project skeleton with problem+json errors and request ids`

---

### Task 2: Schema, migration, DB-enforced invariants

**Files:**
- Create: `app/db/session.py`, `app/db/models.py`, `alembic.ini`, `migrations/env.py`, `migrations/versions/0001_initial.py`, `tests/test_db_invariants.py`
- Modify: `tests/conftest.py` (adds the `db` fixture)

**Interfaces:**
- Produces:
  - `get_db() -> Iterator[Session]`.
  - ORM classes `Member, Practice, Provider, MemberPracticeLink, Coverage, Reviewer, User, DenialReason, PriorAuthRequest, RequestProcedure, AuditEvent, PhiAccessLog, SubmissionAttempt, Notification`, with columns exactly as in spec §6. Additional columns: `prior_auth_requests.idempotency_body_hash text`, `notifications.acknowledged_at` (in place of `delivered_at`), and `request_procedures.code_system` inferred by the code (Task 5).
  - `PriorAuthRequest.procedures: list[RequestProcedure]` (ordered by id).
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
def test_in_review_requires_assignee(db, request_row): ...
def test_units_over_30_need_confirmation(db, request_row): ...    # units=31, units_confirmed=False → IntegrityError
def test_denied_needs_reason(db, request_row): ...
def test_audit_events_are_append_only(db): ...                    # update → match="append-only table"; delete → same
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
  - `scripts.seed.seed(db: Session, today: date) -> None`, idempotent (it truncates the seed tables first).
  - `app.auth.Role(StrEnum)` with the four roles.
  - `@dataclass(frozen=True) CurrentUser(user_id: str, role: Role, member_id: str | None, practice_id: str | None, reviewer_id: str | None)`.
  - `get_current_user(request, db) -> CurrentUser`: decodes the HS256 bearer token (`sub`, `role`, `exp`), loads `users`, and raises `Unauthenticated` if the header is missing or malformed, the token is expired or badly signed, the user is unknown, or the token role ≠ the DB role.
  - `require_role(*roles: Role) -> Callable[..., CurrentUser]`, a FastAPI dependency that raises `Forbidden(code="WRONG_ROLE")`.
  - `scripts.make_token.make_token(user_id: str, role: str, hours: int = 24) -> str`.
  - Fixtures: `seeded` (runs `seed(db, date(2026, 11, 25))`), `frozen_now` (overrides `get_now` to `2026-11-25T18:00:00Z`; tests can set `frozen_now.value`), `as_user(user_id) -> TestClient` (with Bearer header, sharing the test `db` through a `get_db` override).
- Seed contents (exact ids, since later tests rely on them). `T` = `today`:
  - Practices: `prac_maine` (America/New_York), `prac_denver` (America/Denver), `prac_hawaii` (Pacific/Honolulu).
  - Providers: `prov_smith` (at prac_maine), `prov_lee` (prac_maine), `prov_kai` (prac_hawaii), `prov_ortiz` (prac_denver).
  - Members, links and coverage:
    - `mem_alice`: maine; coverage from T−365, open-ended.
    - `mem_bob`: denver; coverage T−365 to T+30.
    - `mem_carol`: hawaii; coverage from T+60, open-ended.
    - `mem_dan`: maine and hawaii; coverage from T−365, open-ended.
    - `mem_eve`: denver; no coverage.
    - `mem_frank`: no links; coverage from T−365, open-ended.
  - Reviewers: `rev_nurse` (RN, no provider), `rev_doc` (MD, no provider), `rev_smith` (MD, provider `prov_smith`).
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

- [ ] **Step 1: Write failing tests** in `tests/test_auth.py`. Each one mounts a throwaway route on a test app guarded by `require_role(Role.admin)`:

```python
def test_valid_token_yields_principal(...): assert current_user.practice_id == "prac_maine"   # for u_maine_1
def test_missing_header_401(...):       assert r.status_code == 401 and r.json()["errors"] == [] and r.json()["type"].endswith("UNAUTHENTICATED")
def test_expired_token_401(...): ...
def test_bad_signature_401(...): ...
def test_role_mismatch_with_db_401(...): ...   # token says admin for u_alice
def test_wrong_role_403(...):           assert r.json()["type"].endswith("WRONG_ROLE")
def test_seed_is_idempotent(db): seed(db, T); seed(db, T); assert db.scalar(select(func.count()).select_from(Member)) == 6
```

- [ ] **Step 2:** Run `uv run pytest tests/test_auth.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement `seed`, `auth.py` and `make_token`. The seed CLI uses `date.today()`. The `make_token` CLI looks up the role from the DB and prints the token.
- [ ] **Step 4:** Run the tests. Expected: PASS.
- [ ] **Step 5:** Commit: `feat: seed data, jwt identity, role guards`

---

### Task 4: Audit and PHI-access recording

**Files:**
- Create: `app/services/audit.py`, `tests/test_audit.py`

**Interfaces:**
- Consumes: `CurrentUser`, models.
- Produces:
  - `record(db: Session, current_user: CurrentUser, action: str, request_id: UUID | None, details: dict) -> AuditEvent`: adds the event without committing (the caller's transaction owns it). `action` is one of `submitted`, `claimed`, `reassigned`, `decided`, `notification_acknowledged`.
  - `log_phi_access(db: Session, current_user: CurrentUser, route: str, http_request_id: str, request_ids: list[UUID] = [], attempt_ids: list[int] = []) -> None`.
- [ ] **Step 1: Write failing tests:** `test_record_adds_event_with_actor_and_db_time` (actor_user_id and actor_role match, and `occurred_at` is set by the DB) and `test_log_phi_access_stores_ids`.
- [ ] **Step 2:** Run them. Expected: FAIL. **Step 3:** Implement. **Step 4:** Run them. Expected: PASS.
- [ ] **Step 5:** Commit: `feat: audit and phi access recording`

---

### Task 5: Submission validation rules (pure domain)

**Files:**
- Create: `app/services/medical_codes.py`, `app/services/submission.py` (validation part), `app/api/schemas/office.py` (input models), `tests/test_submission_rules.py`

**Interfaces:**
- Produces:
  - `codes.normalize_code(raw: str) -> str` (strip, then upper).
  - `codes.classify_procedure_code(code: str) -> Literal["CPT","HCPCS"] | None`, with CPT `^\d{4}[0-9FT]$` and HCPCS `^[A-V]\d{4}$`.
  - `codes.is_valid_icd10(code: str) -> bool`, with `^[A-TV-Z][0-9][0-9A-Z](\.[0-9A-Z]{1,4})?$`.
  - `schemas.office.ProcedureIn(code: str, units: int, units_confirmed: bool = False)`.
  - `SubmissionIn(member_id: str, diagnosis_code: str, date_of_service: date, procedures: list[ProcedureIn], clinical_note: str | None = None)`. Pydantic checks types only; every business rule lives in the domain.
  - `submission.local_today(tz: str, now: datetime) -> date`.
  - `submission.validate_submission(db: Session, practice: Practice, payload: SubmissionIn, today: date) -> list[FieldError]`, which returns all errors. Field paths: `member_id`, `date_of_service`, `diagnosis_code`, `procedures`, `procedures[<i>].code`, `procedures[<i>].units`, `clinical_note`. Error codes and messages follow spec §7 exactly. Messages name the offending value and say how to fix it. If the member isn't linked, skip the coverage check.
  - The upper bound is `add_one_year(today)`, the same month and day next year, with Feb 29 → Feb 28.

- [ ] **Step 1: Write failing tests**, one per rule plus the edge cases. Use `seeded` with `today = date(2026, 11, 25)`:

```python
def test_valid_submission_has_no_errors(): assert validate(...) == []
def test_member_not_linked():            codes == ["MEMBER_NOT_LINKED"]             # mem_frank from prac_maine
def test_unlinked_member_skips_coverage_check(): "NO_ACTIVE_COVERAGE" not in codes
def test_no_coverage():                  ["NO_ACTIVE_COVERAGE"]                      # mem_eve from prac_denver
def test_coverage_ended_message_names_end_date(): "Coverage ended 2026-12-25" in msg  # mem_bob, DOS 2027-01-05
def test_coverage_not_started():         ["NO_ACTIVE_COVERAGE"]                      # mem_carol, DOS T+10
def test_open_ended_coverage_active():   []                                          # mem_alice, DOS T+300  (Review Focus 2)
def test_date_today_allowed():           []
def test_date_in_past():                 ["DATE_IN_PAST"]; "retro review" in msg
def test_date_exactly_one_year_ok():     []   # 2027-11-25
def test_date_beyond_one_year():         ["DATE_TOO_FAR"]; "2027-11-25" in msg
def test_feb29_plus_one_year(): assert add_one_year(date(2028,2,29)) == date(2029,2,28)
def test_local_today_hawaii_vs_maine():
    now = datetime(2026,11,26,8,0,tzinfo=UTC)
    assert local_today("America/New_York", now) == date(2026,11,26)
    assert local_today("Pacific/Honolulu", now) == date(2026,11,25)
def test_no_procedures():                ["NO_PROCEDURES"]
def test_invalid_procedure_code():       field == "procedures[0].code", code == "INVALID_PROCEDURE_CODE"   # "9921"
def test_cpt_category_ii_and_iii_and_hcpcs_valid(): []   # "0001F", "0042T", "G0283"
def test_lowercase_padded_codes_accepted(): []           # " g0283 ", "j45.909"  (Review Focus 1)
def test_duplicate_procedure():          ["DUPLICATE_PROCEDURE"]   # duplicates detected after normalizing
def test_zero_units():                   ["INVALID_UNITS"]
def test_31_units_need_confirmation():   ["UNITS_NEED_CONFIRMATION"]; "units_confirmed" in msg
def test_31_units_confirmed_ok():        []
def test_30_units_ok():                  []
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
- Create: `app/api/office.py` (POST only for now), `app/api/schemas/common.py`, `tests/test_submit_api.py`
- Modify: `app/services/submission.py`, `app/main.py` (mount the provider router)

**Interfaces:**
- Consumes: `validate_submission`, `local_today`, `record`, `require_role(Role.office)`, `get_now`.
- Produces:
  - `submission.submit(db: Session, current_user: CurrentUser, payload: SubmissionIn, idempotency_key: str | None, http_request_id: str, now: datetime) -> tuple[PriorAuthRequest, bool]`, where the bool is `created`. It raises `ValidationFailed(errors=...)` or `Conflict(code="IDEMPOTENCY_KEY_REUSED")`.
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
def test_rejected_submission_does_not_reserve_key(...): fix the body, reuse the key → 201
def test_non_office_role_403(...)    # u_alice
def test_malformed_json_422_problem(...): field == "procedures.0.units" for units="abc"   (Review Focus 5)
```

- [ ] **Step 2:** Run them. Expected: FAIL. **Step 3:** Implement. **Step 4:** Run them. Expected: PASS.
- [ ] **Step 5:** Commit: `feat: submit endpoint with idempotency and attempt log`

---

### Task 7: Visibility and provider read endpoints

**Files:**
- Create: `app/services/visibility.py`, `tests/test_visibility.py`
- Modify: `app/api/office.py`

**Interfaces:**
- Produces:
  - `visible_requests_query(current_user: CurrentUser) -> Select[tuple[PriorAuthRequest]]`:
    - member: `member_id = current_user.member_id`
    - office: `practice_id = current_user.practice_id`
    - reviewer: `assigned_reviewer_id = current_user.reviewer_id OR decided_by_reviewer_id = current_user.reviewer_id`
    - admin: all
  - `get_visible_request(db: Session, current_user: CurrentUser, request_id: UUID) -> PriorAuthRequest`, which raises `NotFound`.
  - Routes `GET /v1/office/requests` (query `status?`, `limit=50`, `offset=0`) and `GET /v1/office/requests/{id}`. Both call `log_phi_access`.
- [ ] **Step 1: Write failing tests:** `test_office_sees_own_practice_requests_including_colleagues` (u_maine_2 sees u_maine_1's request), `test_office_cannot_see_other_practice_request_for_shared_patient` (mem_dan: a Hawaii request is invisible to Maine, which gets 404), `test_list_logs_one_phi_access_row_with_all_ids`, `test_detail_logs_phi_access`.
- [ ] **Step 2:** Run them. Expected: FAIL. **Step 3:** Implement. **Step 4:** Run them. Expected: PASS.
- [ ] **Step 5:** Commit: `feat: request visibility and provider reads`

---

### Task 8: Reviewer queue, claim, conflict of interest

**Files:**
- Create: `app/services/review.py`, `app/api/reviewer.py`, `app/api/schemas/reviewer.py`, `tests/test_review_claim.py`
- Modify: `app/main.py`

**Interfaces:**
- Produces:
  - `has_conflict_of_interest(db: Session, reviewer_id: str, member_id: str) -> bool`: true if the reviewer's `practice_id` is in `member_practice_links` for that member.
  - `list_queue(db: Session, reviewer_id: str, limit: int, offset: int) -> list[PriorAuthRequest]`: status `submitted`, ordered by `submitted_at`, conflicted requests excluded in SQL.
  - `claim(db: Session, current_user: CurrentUser, request_id: UUID, now: datetime) -> PriorAuthRequest`. It checks the conflict first and raises `Forbidden(code="REVIEWER_CONFLICT")`. It then runs an atomic `UPDATE prior_auth_requests SET status='in_review', assigned_reviewer_id=:r, assigned_at=:now WHERE id=:id AND status='submitted' RETURNING id`; zero rows means `NotFound` if the request doesn't exist, otherwise `Conflict(code="ALREADY_CLAIMED")`. It writes audit `claimed`.
  - `schemas.reviewer.ReviewerRequestOut` = `OfficeRequestOut` fields plus `assigned_reviewer_id` and per-procedure `rationale`.
  - Routes: `GET /v1/reviewer/queue`, `POST /v1/reviewer/requests/{id}/claim`, `GET /v1/reviewer/requests`, `GET /v1/reviewer/requests/{id}`. The GETs log PHI access.
- [ ] **Step 1: Write failing tests:**
  - `test_queue_oldest_first`
  - `test_queue_hides_conflicted_requests_from_rev_smith`: mem_alice is linked to prac_maine, where prov_smith works.
  - `test_queue_conflict_via_any_linked_practice`: a Hawaii request for mem_dan is hidden from rev_smith, because Dan is also linked to Maine.
  - `test_claim_moves_to_in_review_and_audits`
  - `test_claim_conflicted_403`
  - `test_second_claim_409_already_claimed`
  - `test_concurrent_claims_only_one_wins`: two threads with separate committed sessions on a `TEST_DATABASE_URL` engine (not the rollback fixture). Marked `@pytest.mark.slow`, it seeds its own rows and truncates them afterwards.
  - `test_claimed_request_leaves_queue`
  - `test_reviewer_cannot_see_unassigned_request_detail_404`
- [ ] **Step 2:** Run them. Expected: FAIL. **Step 3:** Implement. **Step 4:** Run them. Expected: PASS.
- [ ] **Step 5:** Commit: `feat: reviewer queue and claim with conflict check`

**End of Day 1 checkpoint:** `uv run pytest` is all green, and `docker compose up` plus the seed command lets you submit and claim with curl.

---

### Task 9: Decisions

**Files:**
- Create: `tests/test_decide.py`
- Modify: `app/services/review.py`, `app/api/reviewer.py`, `app/api/schemas/reviewer.py`

**Interfaces:**
- Produces:
  - `schemas.reviewer.ProcedureDecisionIn(procedure_id: int, outcome: Literal["approved","denied"], denial_reason_code: str | None = None, rationale: str | None = None)` and `DecisionIn(decisions: list[ProcedureDecisionIn])`.
  - `review.decide(db: Session, current_user: CurrentUser, request_id: UUID, body: DecisionIn, now: datetime) -> PriorAuthRequest`. Checks, in order:
    1. visible (`NotFound`)
    2. `status == 'in_review'`, else `Conflict(code="INVALID_STATE")`
    3. assignee == current_user, else `Forbidden(code="NOT_ASSIGNEE")`
    4. body checks, collecting all errors into `ValidationFailed`:
       - `UNKNOWN_PROCEDURE` (`decisions[i].procedure_id`)
       - `DUPLICATE_DECISION`
       - `DECISION_INCOMPLETE` (field `decisions`, message lists the missing procedure codes)
       - `DENIAL_REASON_REQUIRED`
       - `UNKNOWN_DENIAL_REASON`

    Then lock the row (`SELECT ... FOR UPDATE`) and re-check the status. Update the procedures **before** the request row (because of the trigger in Task 2). Set status `approved`, `denied` or `partially_approved`, plus `decided_at` and `decided_by_reviewer_id`. Write audit `decided` (details: a list of `{procedure_id, code, outcome, denial_reason_code}`, without rationale) and a `notifications` row (`kind='decision'`, `practice_id` = the request's practice). All of this happens in one transaction.
  - Route `POST /v1/reviewer/requests/{id}/decision` returns 200 with `ReviewerRequestOut`.
- [ ] **Step 1: Write failing tests:**
  - `test_all_approved_status_approved`
  - `test_all_denied_status_denied`
  - `test_mixed_partially_approved`
  - `test_decision_records_decider_and_time`
  - `test_decision_audit_event_has_outcomes_no_rationale`
  - `test_deny_without_reason_422`
  - `test_unknown_reason_422`
  - `test_incomplete_decision_422_lists_missing_codes`
  - `test_duplicate_decision_422`
  - `test_unknown_procedure_422`
  - `test_not_assignee_403`
  - `test_unclaimed_request_409_invalid_state`
  - `test_second_decision_409_and_single_decided_event` (Review Focus 3)
  - `test_decision_creates_notification_for_practice`
  - `test_failed_decision_leaves_no_partial_state`: after a 422, all procedure outcomes are still NULL and there's no `decided` event.
- [ ] **Step 2:** Run them. Expected: FAIL. **Step 3:** Implement. **Step 4:** Run them. Expected: PASS.
- [ ] **Step 5:** Commit: `feat: per-procedure decisions, final and audited`

---

### Task 10: Member endpoints and leak guard

**Files:**
- Create: `app/api/member.py`, `app/api/schemas/member.py`, `tests/test_member.py`
- Modify: `app/main.py`

**Interfaces:**
- Produces:
  - `schemas.member.MemberRequestOut`: `id, status, date_of_service, submitted_at, decided_at, practice_name, procedures: list[MemberProcedureOut(code, units, outcome, denial_reason: str | None)]`. `denial_reason` is the **member_label**. There are no note, rationale, reviewer or diagnosis fields. Set `model_config = ConfigDict(extra="forbid")` on the output models.
  - Routes `GET /v1/member/requests` and `GET /v1/member/requests/{id}`, both logging PHI access.
- [ ] **Step 1: Write failing tests:**
  - `test_member_sees_own_requests_only`: u_alice gets 404 on Bob's request.
  - `test_member_sees_per_procedure_outcome_and_label`: `"Not medically necessary"`.
  - `test_member_payload_never_contains_internal_fields`: walk the JSON recursively and assert none of the keys `clinical_note`, `rationale`, `assigned_reviewer_id`, `decided_by_reviewer_id`, `denial_reason_code` appear, and that the note and rationale *text values* don't appear anywhere in `r.text`. This needs a decided request with a note and a rationale.
- [ ] **Step 2:** Run them. Expected: FAIL. **Step 3:** Implement. **Step 4:** Run them. Expected: PASS.
- [ ] **Step 5:** Commit: `feat: member view without internal fields`

---

### Task 11: Admin: oversight, reassignment, audit trail, support, workload

**Files:**
- Create: `app/services/admin.py`, `app/api/admin.py`, `app/api/schemas/admin.py`, `tests/test_admin.py`
- Modify: `app/main.py`

**Interfaces:**
- Produces:
  - `admin.reassign(db: Session, current_user: CurrentUser, request_id: UUID, reviewer_id: str, reason: str, now: datetime) -> PriorAuthRequest`. It is allowed from `submitted` (which becomes `in_review`) or `in_review`. It raises:
    - `ValidationFailed` with field `reviewer_id` (`UNKNOWN_REVIEWER`, `ALREADY_ASSIGNED`) or field `reason` (`REASON_REQUIRED`)
    - `Forbidden(code="REVIEWER_CONFLICT")`
    - `Conflict(code="INVALID_STATE")` for terminal requests

    It writes audit `reassigned` with details `{from, to, reason}`.
  - `admin.reviewer_workload(db: Session) -> list[tuple[Reviewer, int]]`: every reviewer, with a count of `in_review` requests assigned to them (0 included).
  - `admin.search_submission_attempts(db: Session, http_request_id: str | None, practice_id: str | None, user_id: str | None, since: datetime | None, until: datetime | None, limit: int) -> list[SubmissionAttempt]`, newest first.
  - Schemas: `AdminRequestOut` (everything, including rationale and reviewer ids), `AuditEventOut`, `SubmissionAttemptOut`, `ReviewerWorkloadOut(reviewer_id, name, open_requests)`.
  - Routes:
    - `GET /v1/admin/requests` (filters `status`, `practice_id`, `reviewer_id`, `member_id`)
    - `GET /v1/admin/requests/{id}`
    - `POST /v1/admin/requests/{id}/reassign`
    - `GET /v1/admin/requests/{id}/audit`
    - `GET /v1/admin/submission-attempts`
    - `GET /v1/admin/reviewers/workload`

    Every GET except workload logs PHI access, with `attempt_ids` for attempts.
- [ ] **Step 1: Write failing tests:**
  - `test_admin_sees_all_requests`
  - `test_reassign_moves_ownership_and_audits`
  - `test_old_assignee_can_no_longer_decide_403`
  - `test_reassign_to_conflicted_reviewer_403`
  - `test_reassign_unknown_reviewer_422` (Review Focus 4)
  - `test_reassign_to_current_assignee_422` (Review Focus 4)
  - `test_reassign_decided_request_409`
  - `test_audit_trail_full_lifecycle_in_order`: actions == `["submitted","claimed","reassigned","decided"]`, each with an actor and a timestamp.
  - `test_support_finds_rejected_attempt_by_request_id`
  - `test_support_finds_attempts_by_practice_and_window`
  - `test_workload_counts_open_per_reviewer_including_zero`
  - `test_non_admin_403_on_every_admin_route`: parametrized over the routes.
- [ ] **Step 2:** Run them. Expected: FAIL. **Step 3:** Implement. **Step 4:** Run them. Expected: PASS.
- [ ] **Step 5:** Commit: `feat: admin oversight, reassignment, audit trail, support lookup, workload`

---

### Task 12: Office notifications

**Files:**
- Create: `app/services/notifications.py`, `tests/test_notifications.py`
- Modify: `app/api/office.py`, `app/api/schemas/office.py`

**Interfaces:**
- Produces:
  - `list_notifications(db: Session, practice_id: str, unacknowledged: bool, limit: int) -> list[Notification]`, oldest first.
  - `acknowledge(db: Session, current_user: CurrentUser, notification_id: int, now: datetime) -> Notification`: `NotFound` if it belongs to another practice; idempotent if already acknowledged; writes audit `notification_acknowledged`.
  - `NotificationOut(id, kind, request_id, request_status, created_at, acknowledged_at)`.
  - Routes `GET /v1/office/notifications?unacknowledged=true` and `POST /v1/office/notifications/{id}/acknowledge`.
- [ ] **Step 1: Write failing tests:**
  - `test_decision_notification_visible_to_submitting_practice`
  - `test_other_practice_cannot_see_or_ack_404`
  - `test_ack_removes_from_unacknowledged`
  - `test_ack_twice_is_ok`
- [ ] **Step 2:** Run them. Expected: FAIL. **Step 3:** Implement. **Step 4:** Run them. Expected: PASS.
- [ ] **Step 5:** Commit: `feat: decision notifications for offices`

---

### Task 13: Partner-ready API docs

**Files:**
- Create: `docs/partner-guide.md`, `tests/test_openapi.py`
- Modify: the schema modules (add `json_schema_extra` examples), the routers (`responses=` listing problem+json for 401/403/404/409/422, plus `summary` and `description`), and `app/main.py` (title "Prior Authorization API", version "1.0.0", tag per audience).

**Interfaces:**
- Produces:
  - The `ERROR_CODES: dict[str, str]` registry in `app/errors.py`, mapping every code to a one-line description. It is the single source for both the guide's table and the OpenAPI description.
- [ ] **Step 1: Write failing tests:**
  - `test_every_route_documents_problem_responses`: for every operation in `/openapi.json`, its `responses` include `422` or `4xx` entries with content type `application/problem+json`.
  - `test_every_error_code_used_is_registered`: grep `app/` for `code="..."` and the `code=` literals in `FieldError(...)`, and assert each one is in `ERROR_CODES`.
  - `test_partner_guide_lists_every_error_code`
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3:** Write the guide's sections: Authentication, Request lifecycle (status diagram), Submitting (with a full example request and a 422 response), Idempotency and retries, Error format and code table, Reading results, Notifications polling, Versioning (`/v1`), Support (quote `X-Request-ID`). Add the OpenAPI metadata.
- [ ] **Step 4:** Run them. Expected: PASS.
- [ ] **Step 5:** Commit: `docs: partner guide and complete openapi errors`

---

### Task 14: README and final verification

**Files:**
- Create: `README.md`

- [ ] **Step 1:** Write the README:
  - **How to run:** prerequisites (Docker, uv); `cp .env.example .env`; `docker compose up -d`; `docker compose exec api python -m scripts.seed`; `docker compose exec api python -m scripts.make_token u_maine_1`; curl examples for submit → claim → decide → member view → admin audit; `uv run pytest`.
  - **Architecture:** the audience routers, the domain layer, DB invariants, and how to add the auditor role (a new router, schemas, Role value and visibility branch).
  - **Decisions and assumptions**, as "Requirement → what was unclear → decision" for every item in spec §7–§12 and §18: timezone "today", same-day, one year, the units override, format-only codes, conservative conflict, practice-level office visibility, member denial label, 404 vs 403, PHI access log, poll-based notifications, no ordering provider, idempotency rules.
  - **Running on AWS:** ECS/App Runner + RDS, env vars, migrations as a one-off task. No IaC included.
  - **How I used AI:** leave a heading with a `<!-- author fills in -->` placeholder. This section must be in the author's own words.
- [ ] **Step 2: Verify:** `uv run ruff check . && uv run pytest -v`. Expected: 0 lint errors, all tests pass. Then, from a clean state, `docker compose down -v && docker compose up -d --build`, run the seed, and walk through the README curl sequence by hand. Expected: each response matches the README.
- [ ] **Step 3:** Commit: `docs: readme with run steps and decisions`
