# Prior Authorization API

FastAPI + PostgreSQL backend for prior authorization. Provider offices submit requests, reviewers claim and decide them, members see the outcome, and admins oversee everything. Every change is audited. Synthetic data only; identity is faked with signed JWTs.

## How to run

Needs Docker (Compose v2) and [uv](https://docs.astral.sh/uv/). Ports 5432 and 8000 must be free.

```bash
docker compose up -d --build                     # Postgres + API, migrations run on start
docker compose exec api python -m scripts.seed   # synthetic data, safe to re-run
curl localhost:8000/v1/health                    # {"status":"ok"}
```

API docs: <http://localhost:8000/docs>. Reset everything with `docker compose down -v`.

Get a token for any seeded user, then call the API with it:

```bash
TOKEN=$(docker compose exec -T api python -m scripts.make_token u_maine_1)
curl localhost:8000/v1/office/requests -H "Authorization: Bearer $TOKEN"
```

| Role | Users |
|---|---|
| office | `u_maine_1`, `u_maine_2`, `u_denver_1`, `u_hawaii_1` |
| reviewer | `u_rev_nurse`, `u_rev_doc`, `u_rev_smith` (conflicted on Maine patients) |
| member | `u_alice`, `u_bob`, `u_carol`, `u_dan`, `u_eve`, `u_frank` |
| admin | `u_admin` |

Run the tests (needs `docker compose up -d db`):

```bash
uv sync && uv run pytest -q
```

Host-side commands other than the tests (such as `uv run alembic upgrade head`) need `export JWT_SECRET=dev-only-change-me-not-for-production-use`. Other settings are in [.env.example](.env.example).

More: [curl walkthrough](docs/walkthrough.md) · [partner guide](docs/partner-guide.md) · [design](docs/2026-11-25-prior-auth-api-design.md) · [build plan](docs/2026-11-25-prior-auth-api.md) · [original challenge](docs/CHALLENGE.md)

## Layers

```
app/api/        routes: HTTP only (params, status codes, response models). Each router
                checks the role once (APIRouter dependencies); each route asks for one
                service by its alias, e.g. `service: ReviewServiceDep`, makes one call,
                and returns what the service returned; `response_model` picks the fields.
                A route and its service method share one name (claim_request, ...).
app/services/   business rules. One class per area (SubmissionService, ReviewService,
                RequestReadService, NotificationService, AdminService). FastAPI builds
                each from its constructor's dependencies (SessionDep, CurrentUserDep,
                AuditServiceDep, ...), and it does the whole unit of work and commits.
                A service reads the clock once, when it is built, so one request uses one
                "now". Tests freeze the clock with time-machine (tests/conftest.py).
                AuditService writes the audit trail and the PHI access log in the same
                transaction; it is injected like any other service.
                Tests can also construct a service directly with plain values.
app/rules/      stateless business rules the services share: validation, visibility,
                conflict of interest, medical code formats. Pure functions: they get
                plain values and never touch the database. Visibility and conflict of
                interest build SQL conditions; the services run every query themselves.
app/schemas/    request and response models, shared by both layers.
app/db/         SQLAlchemy models (the data layer) and the session: one engine (connection
                pool) per process; `get_db` yields one session per request. No repository
                layer: SQLAlchemy already is one.
migrations/     the schema, including the CHECK constraints and triggers that enforce the
                compliance rules even if app code is wrong.
```

## Decisions and assumptions

1. **"Today" is the practice's local date**, so Hawaii and Maine are both judged fairly. A same-day date of service is allowed.
2. **"Not more than a year out"** means the same calendar date next year (Feb 29 maps to Feb 28).
3. **Over 30 units is a soft rule:** rejected unless that line sends `units_confirmed: true`. Hard limits are 1 to 999.
4. **Code validation is format-only** (CPT, HCPCS, ICD-10), because licensed code sets aren't available.
5. **"Tell them exactly what to fix":** every error names the field (`procedures[0].units`), a stable code, and the fix. All errors come back at once.
6. **Conflict of interest is conservative:** a reviewer whose own practice is linked to the patient can't review them, even if they never saw that patient. Checked at queue, claim, decision and reassignment.
7. **Claims are atomic;** only admins reassign. The previous reviewer then loses access.
8. **Members never see** the clinical note, rationale, internal reason code or reviewer. They get a plain-language denial category.
9. **Offices see their practice's requests,** not only their own user's.
10. **Hidden requests answer 404,** so existence doesn't leak. The wrong role answers 403.
11. **"Approved with no record of who" is impossible:** the database requires a decider on every decided request, decisions are final, and audit tables are append-only.
12. **HIPAA:** every read of patient data is logged in `phi_access_log`. Application logs contain no patient data.
13. **Support:** every submit attempt, accepted or rejected, is stored with its `request_id`, so admins can look it up.
14. **Partners:** `/v1` versioning, an `Idempotency-Key` header for safe retries, OpenAPI docs, and a partner guide.
15. **Notifications** are polled and acknowledged; no webhooks.
16. **Workload** shows open requests per reviewer, including reviewers with zero.
17. **Requests record the practice,** not an individual provider, since the brief doesn't ask for one.
18. **An unknown member** gets the same error as a member at another practice.
19. **A denial needs a reason code** from a fixed list; rationale is optional and internal.
20. **Identity** is a stand-in JWT (`sub`, `role`, `exp`); the database is the source of truth for role.
21. **A provider is an office or hospital; a practice is a doctor's practice.** A provider has many practices; each practice belongs to exactly one provider. Office users (role `office`) belong to a practice. A reviewer who also sees patients is linked to their practice, which drives the conflict check.
22. **One role per user.** A person who is both a doctor and a reviewer has two accounts. Roles are checked in one place (`require_role`), so moving to multiple roles or permissions later changes `get_current_user`, not the endpoints.

## How I used AI

<!-- author fills in: what I asked AI to do, where it got things wrong, what I changed -->
