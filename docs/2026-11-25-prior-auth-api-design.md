# Prior Authorization API — Design

Date: 2026-11-25 · Updated 2026-11-29 to match the code · Source requirements: [CHALLENGE.md](CHALLENGE.md)
(this doc covers every item in the brief; it is a superset, not a subset)

## 1. Intent

A backend API for the Utilization Management (UM) team's prior authorization
process: provider offices submit requests, reviewers decide them, members and
offices see outcomes, admins keep work moving. It is a take-home challenge built
in **2 days, from an empty repo**, and the author must walk reviewers through
every line and make a live change in a 45-minute session.

So the overriding qualities are: **correct on the compliance rules, easy to read,
easy to change.** The tech lead's words: "We'll be living with this code for
years, and the UM team changes its mind often."

### Success looks like
- Every requirement in the brief is met, including both wishlist items.
- Every ambiguity is decided and written down in the README.
- An auditor can reconstruct any request's full history from the database alone,
  and the database itself makes "approved with no approver" impossible.
- A partner's IT team can integrate from the generated docs plus a short guide.
- `docker compose up` + one seed command gives a working system with sample tokens.

### Non-goals
Retro review, appeals, any UI, sign-up/login, endpoints to manage seed data
(members, providers, reviewers, coverage, links), real AWS deployment, validation
against licensed CPT/HCPCS/ICD-10 code sets, the auditor role (design must make
it cheap to add, but don't build it), request withdrawal/editing after submit.

### Anti-goals (would be failure even if it "works")
- Clinical notes or reviewer rationale reachable by a member through any endpoint.
- A state change without a matching audit event, or an audit event that can be
  edited or deleted.
- PHI in application logs.
- Role checks scattered as `if role == ...` branches inside shared handlers.
- Validation that stops at the first error.

## 2. Approach (chosen)

Considered:
- **A. FastAPI + SQLAlchemy 2.0 + Alembic + Pydantic — chosen.** Per-audience
  routers with per-audience response schemas; a service layer (one class per area)
  over pure rule functions; Postgres constraints enforce invariants. Costs ~half a day of plumbing; everything is
  explicit and explainable.
- B. Django + DRF — fastest start, but more framework magic to defend line by
  line, and logic tends to spread across serializers/models/signals.
- C. FastAPI + raw SQL — maximally transparent, but hand-written row mapping
  for ~10 tables eats time better spent on validation, tests, and docs.

## 3. Stack

Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2.0 (sync, typed `Mapped[]`
models), Alembic, psycopg 3, PostgreSQL 16, PyJWT, pytest against a real
Postgres (docker compose), `uv` for dependencies, ruff. A Dockerfile and
env-var-only config (12-factor) make it runnable on ECS/App Runner + RDS;
no deployment is done.

## 4. Code layout

```
app/
  main.py              # app factory: routers, error handlers, middleware, lifespan
  config.py            # settings from env
  auth.py              # JWT → CurrentUser; require_role and the four role guards
  errors.py            # DomainError and subclasses, each with an HTTP status and code
  request_context.py   # route template + X-Request-ID, for audit and PHI logs
  db/models.py         # SQLAlchemy models and the RequestStatus/Outcome/AuditAction enums
  db/session.py        # one engine per process; get_db yields a session per request
  api/                 # HTTP only: one router per audience, role guard on the router
    office.py  reviewer.py  member.py  admin.py
    errors.py          # problem+json handlers
    middleware.py      # request id, one PHI-free log line, 500 safety net
  services/            # use cases; each class gets session, user, context, audit via DI
    submission.py      # SubmissionService
    review.py          # ReviewService: queue, claim, decide
    request_reads.py   # RequestReadService: list/get for every role, PHI-logged
    notifications.py   # NotificationService
    admin.py           # AdminService: reassign, audit trail, attempts, workload
    audit.py           # AuditService: audit events + PHI access log
  rules/               # pure business rules: no session; services fetch the data
    submission.py  decision.py  reassignment.py
    visibility.py      # visible_requests_query(user): the one "who sees what" query
    conflict_of_interest.py
    medical_codes.py   # CPT / HCPCS / ICD-10 formats
  schemas/             # request/response and query models, per audience
migrations/            # Alembic
scripts/seed.py, scripts/make_token.py
tests/
docs/partner-guide.md
```

Rules:
- **Each audience owns its router and its schemas.** A new audience (auditors) =
  a new router + schema module + role, without touching the others.
- **Routes do HTTP only.** A route asks for one service (`service: ReviewServiceDep`)
  and calls one method of the same name; `response_model` picks the fields.
- **Services run every query and commit.** Rules in `rules/` get plain values and
  never touch the database; visibility and conflict of interest only *build* SQL
  conditions that the services run.

## 5. Identity

- Tokens are HS256 JWTs with `sub` (user id), `role`
  (`member|office|reviewer|admin`), `exp`. Secret from env.
- `scripts/make_token.py <user_id>` prints a token for a seeded user; README lists
  ready-made ones.
- The `users` table maps a user id to role and affiliation (member_id,
  practice_id, or reviewer_id). The token says *who*; the database says *what
  they're attached to*. A token whose role disagrees with the DB is rejected (401).
- Each router applies its guard once, `APIRouter(dependencies=[Depends(office_only)])`;
  wrong role → 403.

## 6. Data model

Seeded (no management endpoints):
- `members(id, name, dob)`
- `providers(id, name)` — an office or hospital; owns one or more practices
- `practices(id, name, timezone, provider_id)` — a doctor's practice, belonging to
  exactly one provider; IANA tz, e.g. `America/New_York`, `Pacific/Honolulu`
- `member_practice_links(member_id, practice_id)` — the patient–practice links
- `coverages(id, member_id, start_date, end_date nullable)` — inclusive dates
- `reviewers(id, name, credential, practice_id nullable)` — a reviewing
  physician who also sees patients has their practice_id
- `users(id, role, member_id, practice_id, reviewer_id)` — CHECK exactly the
  affiliation matching the role is set
- `denial_reasons(code, member_label, description)` — fixed list, e.g.
  `NOT_MEDICALLY_NECESSARY`, `INSUFFICIENT_DOCUMENTATION`, `NOT_COVERED`,
  `EXPERIMENTAL`

Transactional:
- `prior_auth_requests(id uuid, member_id, practice_id, submitted_by_user_id,
  diagnosis_code, date_of_service, clinical_note nullable, status,
  assigned_reviewer_id nullable, assigned_at, submitted_at, decided_at,
  decided_by_reviewer_id, idempotency_key)` — UNIQUE (practice_id, idempotency_key)
- `request_procedures(id, request_id, code, code_system ('CPT'|'HCPCS'), units,
  units_confirmed bool, outcome nullable ('approved'|'denied'),
  denial_reason_code nullable, rationale nullable)` — UNIQUE (request_id, code)
- `audit_events(id bigserial, request_id nullable, actor_user_id, actor_role,
  action, occurred_at default now(), details jsonb)`
- `submission_attempts(id, http_request_id, practice_id, user_id, received_at,
  outcome ('accepted'|'rejected'), errors jsonb, payload jsonb,
  prior_auth_request_id nullable)`
- `notifications(id, practice_id, request_id, kind, created_at, acknowledged_at nullable)`

### Status machine
`submitted → in_review → approved | denied | partially_approved`

- `submitted`: in the queue, no assignee.
- `in_review`: claimed; `assigned_reviewer_id` set.
- Terminal states are final (no transitions out).
- Admin reassignment keeps `in_review` and changes the assignee.

### Invariants enforced by Postgres (not just app code)
- Terminal status ⇒ `decided_at` and `decided_by_reviewer_id` NOT NULL (CHECK).
- `in_review` ⇒ `assigned_reviewer_id` NOT NULL (CHECK).
- Each procedure: `outcome='denied'` ⇒ `denial_reason_code` NOT NULL;
  `outcome IS NULL` ⇔ request not terminal (enforced in the decide transaction,
  verified by test).
- `units BETWEEN 1 AND 999`, `units > 30 ⇒ units_confirmed` (CHECK).
- `audit_events` is append-only: a trigger raises on UPDATE/DELETE.
- Once a request is terminal, a trigger rejects updates to it and its procedures.

## 7. Submitting a request (provider office)

`POST /v1/office/requests` with optional `Idempotency-Key` header.

Body: `member_id`, `diagnosis_code`, `date_of_service`, `procedures[]`
(`code`, `units`, `units_confirmed?`), `clinical_note?`.

Validation collects **all** errors, each with a JSON-pointer-ish `field`, a stable
machine `code`, and a human `message` that says what to fix:

| Rule | code | example message |
|---|---|---|
| member linked to submitting practice | `MEMBER_NOT_LINKED` | "Member M123 is not linked to your practice. Ask our provider services team to add the link." |
| active coverage on DOS | `NO_ACTIVE_COVERAGE` | "Member M123 has no active coverage on 2027-02-01. Coverage ended 2026-12-31." |
| DOS not in the past | `DATE_IN_PAST` | "Date of service 2026-11-20 is before today (2026-11-25, America/Denver). Past services go through retro review." |
| DOS ≤ one year out | `DATE_TOO_FAR` | "...must be on or before 2027-11-25." |
| at least one procedure | `NO_PROCEDURES` | |
| code format | `INVALID_PROCEDURE_CODE` | "'9921' is not a valid CPT (5 digits, or 4 digits + F/T) or HCPCS (letter + 4 digits) code." |
| duplicate code in one request | `DUPLICATE_PROCEDURE` | "Combine into one line with total units." |
| units ≥ 1 | `INVALID_UNITS` | |
| units > 30 without confirmation | `UNITS_NEED_CONFIRMATION` | "40 units for 97110 is unusually high. If correct, resubmit with units_confirmed: true." |
| ICD-10 format | `INVALID_DIAGNOSIS_CODE` | "'J45.90912' is not a valid ICD-10-CM code (e.g. J45.909)." |
| note length ≤ 10,000 chars | `NOTE_TOO_LONG` | |

Decisions:
- **"Today" is the submitting practice's local date** (practice timezone). Same-day
  DOS is allowed (not yet happened). One year = same calendar date next year
  (Feb 29 → Feb 28).
- **>30 units is a soft rule**: rejected unless the office sets `units_confirmed`.
- Code checks are format-only (no licensed code sets).
- Response 201 with the created request. Same idempotency key + same practice →
  return the original request (200), no new row or audit event; same key with a
  different body → 409.

Every submission, accepted or rejected, writes a `submission_attempts` row. A
rejection rolls back first, then records and commits the attempt, so it is kept
and its idempotency key stays free; an accepted attempt commits together with its
request. Errors use
`application/problem+json` (RFC 9457) with `type`, `title`, `status`,
`request_id`, `errors[]`.

## 8. Reviewing (reviewer)

- `GET /v1/reviewer/queue` — `submitted` requests, oldest first, **excluding any
  the reviewer has a conflict with**. Summary fields plus clinical detail (needed
  to choose).
- `POST /v1/reviewer/requests/{id}/claim` — atomic
  `UPDATE ... WHERE status='submitted' AND assigned_reviewer_id IS NULL`; 409 if
  someone else got it; 403 + `REVIEWER_CONFLICT` if conflicted.
- `GET /v1/reviewer/requests` and `/{id}` — requests assigned to or decided by
  this reviewer.
- `POST /v1/reviewer/requests/{id}/decision` — body: one entry per procedure
  (`procedure_id`, `outcome`, `denial_reason_code?`, `rationale?`). Must cover
  every procedure exactly once; deny requires a reason code; only the current
  assignee; only `in_review`. Sets request status (all approved → `approved`,
  all denied → `denied`, else `partially_approved`), `decided_at`,
  `decided_by_reviewer_id`, writes the audit event and a notification, all in one
  transaction.

**Conflict rule (decision):** a reviewer with a `practice_id` is conflicted on a
member if that practice is linked to the member. This is deliberately
conservative (it excludes every patient of the practice, not only ones the
reviewer saw) because the requirement is "never". It is checked on queue listing,
on claim, on decision (links can change after a claim) and on admin reassignment.

## 9. Who sees what

| Audience | Sees | Never sees |
|---|---|---|
| Member | own requests: status, DOS, procedure codes/units, per-procedure approved/denied, denial reason *member label* | clinical note, rationale, reviewer identity, internal reason description |
| Provider office | requests **its practice** submitted (any user in the practice), full detail incl. own note, outcomes, reason codes | rationale, reviewer identity |
| Reviewer | queue + own assigned/decided, full clinical detail | — |
| Admin | everything, including audit trail and submission attempts | — |

Decisions:
- "Offices see the requests they submitted" = the practice, not the individual
  user; another practice's request for the same patient is not visible.
- Members see a plain-language denial category (e.g. "Not medically necessary")
  because a denial with no reason is unhelpful and denial notices usually carry
  one; free-text rationale stays internal.
- Enforcement: separate response schemas per audience (the member schema has no
  note/rationale fields) plus a query-level filter, `rules/visibility.py`. A test
  asserts no member response contains those keys.
- Not-visible requests return **404**, not 403, so existence isn't leaked.

## 10. Admin

- `GET /v1/admin/requests` (filters: status, practice, reviewer, member) and `/{id}`.
- `POST /v1/admin/requests/{id}/reassign` — body `reviewer_id`, `reason`; only
  `in_review` (or `submitted`, to assign directly); conflict check applies.
- `GET /v1/admin/requests/{id}/audit` — the full ordered history.
- `GET /v1/admin/submission-attempts` — support lookup by `http_request_id`,
  practice, user, or time window; shows the errors returned.
- `GET /v1/admin/reviewers/workload` — open (`in_review`) count per reviewer
  (wishlist).

## 11. Audit (compliance)

- `AuditService.record_event(...)` is called inside the same transaction as every
  state change: `submitted`, `claimed`, `reassigned`, `decided` (with per-procedure
  outcomes in `details`), `notification_acknowledged`.
- **PHI access log (my call):** every GET that returns PHI (detail *and* list
  endpoints, queue, audit trail, submission attempts) writes **one** row to a
  separate append-only `phi_access_log(id, actor_user_id, actor_role, route,
  http_request_id, request_ids uuid[], attempt_ids bigint[], occurred_at)`.
  One row per HTTP read keeps lists cheap; it's in a separate table so the
  per-request `audit_events` timeline stays about state changes. Each reading
  service calls `AuditService.log_phi_access`; a test checks that every PHI GET
  writes exactly one row.
- Actor = user id + role from the verified token; time = DB `now()`.
- Append-only enforced by trigger; the decision columns are additionally
  enforced by CHECK constraints, so "approved with no approver" is impossible
  even with a bug in the app.

## 12. Support

- Middleware assigns/echoes `X-Request-ID` on every response; error bodies
  include it. Offices can quote it.
- `submission_attempts` keeps the payload and returned errors for every attempt
  (PHI stays in the access-controlled DB).
- Application logs carry request id, route, status, user id — **never PHI**
  (no bodies, no names, no notes).

## 13. Partners

- All routes under `/v1`. Breaking changes → `/v2`.
- OpenAPI at `/docs` with examples on the request schemas; every error code is
  listed in the partner guide.
- `docs/partner-guide.md`: getting a token, idempotency keys and safe retries,
  the error format and full code table, the request lifecycle, notifications.

## 14. Notifications (wishlist)

- The decision transaction inserts a `notifications` row for the submitting practice.
- `GET /v1/office/notifications?unacknowledged=true` and
  `POST /v1/office/notifications/{id}/acknowledge`.
- Webhook push to partner systems is **out of scope**; the outbox table is what a
  future delivery worker would drain (noted in README).

## 15. Testing

pytest against real Postgres (transaction-per-test rollback). Focus on the rules
a grader will poke: each validation error (and that all are returned together),
timezone edge (Hawaii vs Maine at the date boundary), coverage boundaries,
units 30/31/confirmed, idempotency replay, claim race (two claims → one 409),
conflict on queue/claim/reassign, decision completeness and deny-without-reason,
finality (second decision rejected, DB trigger rejects direct update), CHECK
constraint blocks terminal-without-decider, member responses never contain
note/rationale, 404 for invisible requests, audit events present for every
transition.

## 16. Seed data

Synthetic only: ~3 practices (Maine, Colorado, Hawaii timezones) under 2 providers,
~8 members with varied coverage (active, ended, future-starting), links incl. a
member linked to two practices, 3 reviewers (one is a practicing physician
linked to a practice to exercise the conflict rule), 1 admin, users for each.

## 17. README must contain
How to run (compose up, migrate, seed, get a token, curl examples); the decisions
in §7–§12 listed plainly as "requirement → ambiguity → decision"; how AI was used
(prompts, where it was wrong, what was changed). The README's AI section is the
author's to write from real experience.

## 18. Builder's calls (record in README)
- No ordering/rendering provider on a request: the brief doesn't ask for one;
  the practice is the submitter.
- Rejected submissions don't consume an idempotency key.
- Store a hash of the request body with the idempotency key for the 409 check.
- If the member isn't linked, skip the coverage check (don't reveal coverage to
  an unlinked practice).

## 19. Left to the builder
Exact module/function names, pagination style (limit/offset is fine), Pydantic
example values, test fixture design, exact regexes (within §7's formats),
day-by-day ordering.
