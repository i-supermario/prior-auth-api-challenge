# Prior Authorization API

A FastAPI + PostgreSQL backend for the Utilization Management team's prior-authorization workflow. Provider offices submit requests for procedures, reviewers claim and decide them, members see the outcome, and admins oversee everything, with an append-only audit trail and PHI-access log. Synthetic data only; identity is faked with signed JWTs.

The original challenge text is in [docs/CHALLENGE.md](docs/CHALLENGE.md) (verbatim requirements in [docs/brief.md](docs/brief.md)). Partners integrating their own systems should read [docs/partner-guide.md](docs/partner-guide.md). The full design is in [docs/superpowers/specs/2026-11-25-prior-auth-api-design.md](docs/superpowers/specs/2026-11-25-prior-auth-api-design.md). Interactive API docs: <http://localhost:8000/docs> once running.

## How to run

Prerequisites: Docker (with Compose v2), [uv](https://docs.astral.sh/uv/), and `python3` (only used below to pull ids out of JSON).

```bash
docker compose up -d --build                          # Postgres 16 + API (migrations run on start)
docker compose exec api python -m scripts.seed        # synthetic data; safe to re-run
curl localhost:8000/v1/health                         # {"status":"ok"}
```

Compose binds host ports 5432 (Postgres) and 8000 (API): stop a local Postgres first, or remap the ports in `docker-compose.yml`.

Configuration comes only from environment variables (`DATABASE_URL`, `TEST_DATABASE_URL`, `JWT_SECRET`, `LOG_LEVEL`); no `.env` file is read. [.env.example](.env.example) documents them. `JWT_SECRET` has no default: compose sets it for the containers and the tests set it for themselves, but any other host-side command (for example `uv run alembic upgrade head`) needs it exported first: `export JWT_SECRET=dev-only-change-me-not-for-production-use`. The other variables have built-in defaults that match `.env.example` and the local compose setup; override one by exporting it in your shell.

Reset to a clean slate with `docker compose down -v` (the audit tables are append-only, so we drop the volume rather than truncate).

### Seeded users

Mint a token with `docker compose exec -T api python -m scripts.make_token <user_id>` (HS256 JWT with `sub`, `role`, `exp`; add `--hours N` to change the 24h default). The role in the token must match the role stored for that user.

| Role | User ids | Notes |
|---|---|---|
| `provider_office` | `u_maine_1`, `u_maine_2` (Maine Family Clinic, New York time), `u_denver_1`, `u_hawaii_1` | Both Maine users share one practice and see each other's requests. |
| `reviewer` | `u_rev_nurse` (RN), `u_rev_doc` (MD), `u_rev_smith` (MD) | `u_rev_smith` is also Dr. Smith at the Maine clinic, so is conflicted on Maine patients (Alice, Dan). |
| `member` | `u_alice`, `u_bob`, `u_carol`, `u_dan`, `u_eve`, `u_frank` | `mem_alice` is linked to Maine, `mem_bob` and `mem_eve` to Denver, `mem_carol` to Hawaii, `mem_dan` to Maine and Hawaii. `mem_frank` has coverage but no practice link. |
| `admin` | `u_admin` | |

Coverage is seeded relative to the day you run the seed (Alice and Dan are covered from a year ago; Bob's ends in 30 days; Carol's starts in 60 days). If you leave the stack running across days, re-run the seed.

### Walkthrough: submit, claim, decide, member view, office notification, admin audit trail

Run these in one shell session, in order. Dates are relative to today; the `date -v+14d` form is macOS/BSD. On GNU/Linux use `date -d '+14 days' +%F`.

```bash
API=localhost:8000/v1
tok() { docker compose exec -T api python -m scripts.make_token "$1"; }
OFFICE=$(tok u_maine_1); REVIEWER=$(tok u_rev_nurse); MEMBER=$(tok u_alice); ADMIN=$(tok u_admin); SMITH=$(tok u_rev_smith)
json() { python3 -c "import sys,json; d=json.load(sys.stdin); print($1)"; }   # tiny jq stand-in

# 1. Office submits (201). Date of service is two weeks out; the Idempotency-Key makes retries safe.
DOS=$(date -v+14d +%F)      # GNU: date -d '+14 days' +%F
curl -s -X POST $API/provider/requests -H "Authorization: Bearer $OFFICE" \
  -H "Idempotency-Key: demo-1" -H "Content-Type: application/json" \
  -d '{"member_id":"mem_alice","diagnosis_code":"M54.50","date_of_service":"'$DOS'",
       "procedures":[{"code":"97110","units":12},{"code":"97140","units":8}],
       "clinical_note":"Six weeks of PT."}' | tee /tmp/submit.json
ID=$(json "d['id']" < /tmp/submit.json)

# 2. Reviewer sees it in the queue; Dr. Smith (conflicted on Maine patients) does not.
curl -s $API/reviewer/queue -H "Authorization: Bearer $REVIEWER"
curl -s $API/reviewer/queue -H "Authorization: Bearer $SMITH"        # []

# 3. Reviewer claims it (status becomes in_review) and reads the procedure ids.
curl -s -X POST $API/reviewer/requests/$ID/claim -H "Authorization: Bearer $REVIEWER" | tee /tmp/claim.json
P1=$(json "d['procedures'][0]['id']" < /tmp/claim.json); P2=$(json "d['procedures'][1]['id']" < /tmp/claim.json)

# 4. Reviewer decides per procedure: approve the first, deny the second (needs a reason code).
curl -s -X POST $API/reviewer/requests/$ID/decision -H "Authorization: Bearer $REVIEWER" \
  -H "Content-Type: application/json" \
  -d '{"decisions":[{"procedure_id":'$P1',"outcome":"approved"},
       {"procedure_id":'$P2',"outcome":"denied","denial_reason_code":"NOT_MEDICALLY_NECESSARY","rationale":"Criteria not met."}]}'

# 5. Member sees plain-language outcomes: no note, rationale, reason code or reviewer.
curl -s $API/member/requests/$ID -H "Authorization: Bearer $MEMBER"

# 6. Office polls for the decision notification, then acknowledges it.
curl -s "$API/provider/notifications?unacknowledged=true" -H "Authorization: Bearer $OFFICE" | tee /tmp/notes.json
N=$(json "d[0]['id']" < /tmp/notes.json)
curl -s -X POST $API/provider/notifications/$N/ack -H "Authorization: Bearer $OFFICE"

# 7. Admin reads the audit trail and the reviewer workload.
curl -s $API/admin/requests/$ID/audit -H "Authorization: Bearer $ADMIN"
curl -s $API/admin/reviewers/workload -H "Authorization: Bearer $ADMIN"
```

Error handling and support lookup: a bad submission returns every problem at once (`application/problem+json`), and the admin can look up the attempt by the `request_id` in that response.

```bash
curl -s -X POST $API/provider/requests -H "Authorization: Bearer $OFFICE" -H "Content-Type: application/json" \
  -d '{"member_id":"mem_alice","diagnosis_code":"bad","date_of_service":"2020-01-01","procedures":[{"code":"97110","units":50}]}'
curl -s "$API/admin/submission-attempts?limit=1" -H "Authorization: Bearer $ADMIN"
```

### Run the tests

The tests use the `priorauth_test` database, created by the compose Postgres on first start (`docker/initdb`). Keep `docker compose up -d db` running, then:

```bash
uv sync
uv run pytest -q
uv run ruff check . && uv run ruff format --check .
```

## Architecture

```
            member        provider_office      reviewer         admin          (auditor: next)
               |                |                 |               |                  |
         app/api/member   app/api/provider  app/api/reviewer  app/api/admin     app/api/auditor
          + schemas         + schemas         + schemas        + schemas          + schemas
               \                |                 |               /                  /
                +---------------+--------+--------+--------------+------------------+
                                         |
                 app/domain/  submission, review, visibility, notifications, admin, audit, codes
                                         |
                 PostgreSQL: CHECKs, triggers, unique indexes (the last line of defence)
```

- **Audience routers** (`app/api/member.py`, `provider.py`, `reviewer.py`, `admin.py`). One router, one set of response schemas per audience, each with its own `/v1/<audience>` prefix. Teams can change their audience's responses without touching the others. The member schemas are an explicit whitelist (`extra="forbid"`) so internal fields cannot leak by accident. Handlers are thin: authenticate, call the domain, commit, map to the audience's schema.
- **Domain layer** (`app/domain/`). All business rules live here and know nothing about HTTP: submission validation, claim and decide, conflict-of-interest, who may see what (`visibility.py`), notifications, admin reassignment, audit and PHI logging. Domain functions add and flush but never commit; the router owns the transaction, so a failed call commits nothing.
- **Database invariants.** Rules that must never be violated are enforced by Postgres, not only by code: a decided request must have `decided_at` and `decided_by`; decided requests and their procedures are final (triggers); `audit_events` and `phi_access_log` are append-only (UPDATE, DELETE and TRUNCATE blocked); an atomic claim (`UPDATE ... WHERE status='submitted'`); units 1..999; unique idempotency key per practice. Every state change writes its audit row in the same transaction.
- **Errors.** Every error is `application/problem+json` with `{type, title, status, detail, request_id, errors:[{field, code, message}]}`.

**Adding the auditor role** needs no change to the other audiences' routers or schemas, but it does touch a few shared files: (1) add `auditor` to `Role` in `app/auth.py`; (2) add `app/api/auditor.py` with its own prefix and `require_role(Role.auditor)`, and include it in `create_app()`; (3) add `app/api/schemas/auditor.py` with the fields auditors may see; (4) add an `auditor` branch to `visible_requests` in `app/domain/visibility.py` (for example read-only access to all requests); (5) add an Alembic migration that extends the `user_affiliation_matches_role` CHECK on `users` (it currently allows only the four existing roles), plus an affiliation column if auditors need one; then seed auditor users. Its handlers should call the same `log_phi_access` as the other routers.

## Decisions and assumptions

Each entry is: requirement, what was unclear, decision.

1. **"No procedures that already happened", with offices from Maine to Hawaii.** Whose "today"? Decision: today is the submitting practice's local date (`practices.timezone`); a same-day date of service is allowed. A single UTC cutoff would wrongly reject Hawaii's evening or Maine's morning.
2. **"Not more than a year out."** Decision: the latest date of service is the same calendar date next year; Feb 29 maps to Feb 28.
3. **"More than 30 units is almost always a typo."** Almost always, not always. Decision: a soft rule. Over 30 is rejected with `UNITS_NEED_CONFIRMATION` unless that line sends `units_confirmed: true`. Hard bounds are 1..999 (backed by a DB CHECK).
4. **CPT/HCPCS/ICD-10 validity.** No licensed code sets available. Decision: format-only validation, case- and whitespace-insensitive, normalized before storing.
5. **"Tell them exactly what to fix."** Decision: every error has a `field` (bracket paths like `procedures[0].units`), a stable `code`, and a message naming the value and the fix. Validation is two-phase: all shape errors together, then all business-rule errors together.
6. **"Never review a patient they treat."** Does this cover colleagues' patients? Decision: conservative. A reviewer who is a provider at any practice linked to the member is conflicted. Enforced at the queue, claim, decision, and admin reassignment.
7. **"Theirs until they decide or an admin hands it to someone else."** Decision: claim is atomic; only admins reassign; the previous assignee loses visibility (404).
8. **"Members see whether each procedure was approved; notes and reasoning stay internal."** Decision: members get a plain-language denial category (`member_label`) and never the note, rationale, internal reason code, or reviewer identity. An explicit whitelist mapper does this, and tests grep the raw response for leaks.
9. **"Offices see the requests they submitted."** The user or the practice? Decision: the practice. Another practice's request for a shared patient stays invisible.
10. **404 vs 403.** A request the caller cannot see answers 404, not 403, so existence does not leak. The wrong role for an audience's endpoints answers 403 `WRONG_ROLE`. One exception: claiming an existing submitted request the reviewer could not otherwise see can answer 403/409, since reviewers discover requests through the queue anyway.
11. **"Approved with no record of who approved" must be impossible.** Decision: Postgres CHECKs (terminal status implies `decided_at` and `decided_by`), triggers that make decided rows final, and append-only audit tables.
12. **HIPAA.** Every PHI read is logged in `phi_access_log` (one row per HTTP call, including lists). Application logs carry no PHI: only request id, method, route template, status, user id and duration.
13. **Support: "my submission didn't go through."** Decision: every submit attempt, accepted or rejected (including shape errors), is stored in `submission_attempts` with the `X-Request-ID`; admins look it up by that id.
14. **Partners.** `/v1` versioning; `Idempotency-Key` per practice (same body returns the original, different body returns 409 `IDEMPOTENCY_KEY_REUSED`; rejected submissions do not reserve the key); OpenAPI with problem+json for every error; a [partner guide](docs/partner-guide.md).
15. **Notifications (wishlist).** Decision: poll and acknowledge (acknowledging is idempotent). Webhooks are out of scope; the `notifications` table is the outbox a future worker would drain.
16. **Workload (wishlist).** Admin endpoint listing open (`in_review`) requests per reviewer, including reviewers with zero.
17. **Ordering/rendering provider.** The brief does not ask for one, so a request records the submitting practice, not a provider.
18. **Unknown member id.** Answers `MEMBER_NOT_LINKED`, the same as a real member at another practice, so existence is not revealed. Coverage is not checked for unlinked members.
19. **Decisions.** Denying needs a reason code from a fixed list; approved lines may not carry one; rationale is optional and internal.
20. **Identity.** Faked as an HS256 JWT (`sub`, `role`, `exp`). The database is the source of truth for role and affiliation; the token's role must match it.
21. **Seed.** Idempotent upsert. Dev reset is `docker compose down -v`, because append-only tables cannot be truncated.

## Known limitations

- Submit attempts with non-JSON bodies, and unexpected 500s, are not recorded in `submission_attempts`.
- `JWT_SECRET` is required, and the value in `docker-compose.yml` and `.env.example` is public. Any non-local environment must set a real secret (32+ bytes).
- Audit timestamps come from the database clock; business timestamps (`submitted_at`, `decided_at`) use the app clock via `get_now()`. They can differ slightly.
- Identity is a stand-in for the identity service; there is no login, token revocation or refresh.
- No webhooks, no rate limiting, no infrastructure-as-code.

## Running on AWS

Not deployed and no IaC is included; the shape would be:

- **Compute:** build the `Dockerfile`, push to ECR, run on ECS Fargate (behind an ALB) or App Runner. Container command: `uvicorn app.main:create_app --factory --host 0.0.0.0 --port 8000 --no-access-log` (uvicorn's access log prints query strings, which can hold PHI such as `member_id`; the app logs its own PHI-free line per request). Health check path: `/v1/health`.
- **Database:** RDS for PostgreSQL 16 in private subnets, security group open only to the service.
- **Environment variables:** `DATABASE_URL` (`postgresql+psycopg://user:pass@<rds-endpoint>:5432/priorauth`), `JWT_SECRET` (the key shared with the identity service), `LOG_LEVEL`. Inject the secrets from Secrets Manager or SSM Parameter Store, not the image.
- **Migrations:** run `alembic upgrade head` as a one-off ECS task (same image and env) before each rollout, rather than at container start, so several tasks never race. (The compose file runs it at start for local convenience.)
- **Do not run the seed in production**; the synthetic data is for development.
- **Logs:** stdout goes to CloudWatch; they contain no PHI by design.

## How I used AI

<!-- author fills in: what I asked AI to do, where it got things wrong, what I changed -->
