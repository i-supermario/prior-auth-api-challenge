# Architecture and operations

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

## Adding the auditor role

This needs no change to the other audiences' routers or schemas, but it does touch a few shared files: (1) add `auditor` to `Role` in `app/auth.py`; (2) add `app/api/auditor.py` with its own prefix and `require_role(Role.auditor)`, and include it in `create_app()`; (3) add `app/api/schemas/auditor.py` with the fields auditors may see; (4) add an `auditor` branch to `visible_requests` in `app/domain/visibility.py` (for example read-only access to all requests); (5) add an Alembic migration that extends the `user_affiliation_matches_role` CHECK on `users` (it currently allows only the four existing roles), plus an affiliation column if auditors need one; then seed auditor users. Its handlers should call the same `log_phi_access` as the other routers.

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
