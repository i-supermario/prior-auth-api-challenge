# Prior Authorization API: partner guide

For IT teams at provider groups connecting their own systems. This page
describes the API's behavior; base URLs and credentials are provided during onboarding
(see Getting access). The interactive reference is at `/docs` on each environment (OpenAPI
at `/openapi.json`). Data in every example is synthetic.

- Base path: `/v1`. Health check: `GET /v1/health` (no token).
- Format: JSON in, JSON out, UTF-8. Timestamps are ISO 8601 UTC. Ids of requests are UUIDs.
- Your integration uses the **provider office** role (`/v1/provider/...`).

## Contents

0. [Getting access](#getting-access)
1. [Authentication](#1-authentication)
2. [Request lifecycle](#2-request-lifecycle)
3. [Submitting a request](#3-submitting-a-request)
4. [Idempotency and retries](#4-idempotency-and-retries)
5. [Error format and code table](#5-error-format-and-code-table)
6. [Reading results](#6-reading-results)
7. [Notifications polling](#7-notifications-polling)
8. [Versioning](#8-versioning)
9. [Support](#9-support)

## Getting access

| Item | Value |
|---|---|
| Sandbox base URL | `<SANDBOX_BASE_URL>` (provided during onboarding) |
| Production base URL | `<PRODUCTION_BASE_URL>` (provided during onboarding) |
| Support | `<SUPPORT_CONTACT>` (provided during onboarding) |

- **Credentials:** one `provider_office` user per practice. A group with several practices gets one user per practice; each user sees only its own practice's requests.
- **Tokens:** bearer JWTs (HS256, claims `sub`, `role`, `exp`) issued to you by the UM identity service during onboarding. Ask support for a new one before the old one expires.
- **Local development only:** `python -m scripts.make_token <user_id>` mints a token against a locally seeded database. It does not work against sandbox or production.
- **Contacting support:** send the `X-Request-ID` of the call, the time (with time zone), and your practice id. See section 9.

## 1. Authentication

Send `Authorization: Bearer <token>` on every call except `/v1/health`.

Tokens are HS256-signed JWTs with three claims (issued as described in Getting access).

| Claim | Meaning |
|---|---|
| `sub` | Your user id (for example `u_maine_1`) |
| `role` | `provider_office` for partner integrations (others: `member`, `reviewer`, `admin`) |
| `exp` | Expiry, Unix seconds. Request a new token before it passes. |

Rules:

- The token must be valid, unexpired, and its `role` must match the role we hold for `sub`. Otherwise: `401 UNAUTHENTICATED`.
- A valid token for another role calling a provider endpoint: `403 WRONG_ROLE`.
- Your user belongs to one practice. You only ever see that practice's requests. A request you cannot see answers `404 NOT_FOUND`, the same as one that does not exist.

Local development: with the database seeded, `python -m scripts.make_token u_maine_1` prints a token for the seeded Maine Family Clinic office user (`--hours N` sets the lifetime, default 24).

```bash
export TOKEN=$(python -m scripts.make_token u_maine_1)
curl -H "Authorization: Bearer $TOKEN" http://localhost:8000/v1/provider/requests
```

## 2. Request lifecycle

```
                           +--> approved
submitted --> in_review ---+--> denied
                           +--> partially_approved
```

| Status | Meaning |
|---|---|
| `submitted` | Accepted and waiting for a reviewer. |
| `in_review` | A reviewer has claimed it. |
| `approved` | Every procedure approved. Final. |
| `denied` | Every procedure denied. Final. |
| `partially_approved` | Some approved, some denied. Final. |

Decisions are made per procedure line. A decided request never changes again.
`decided_at` is set when it reaches a final status.

## 3. Submitting a request

`POST /v1/provider/requests`, success is `201` with the created request.

| Field | Type | Rules |
|---|---|---|
| `member_id` | string | Must be linked to your practice. |
| `diagnosis_code` | string | ICD-10-CM. |
| `date_of_service` | `YYYY-MM-DD` | Today or later, up to one year out (see below). Member needs active coverage that day. |
| `procedures[]` | array | At least one line, no repeated codes. |
| `procedures[].code` | string | CPT or HCPCS. |
| `procedures[].units` | integer | 1 to 999. Above 30 also needs `units_confirmed: true`. |
| `procedures[].units_confirmed` | boolean | Optional, default `false`. |
| `clinical_note` | string | Optional, at most 10,000 characters. |

**Code formats.** Codes are trimmed and upper-cased before checking, so `m54.50` and ` 97110 ` are fine. Format is checked, not whether the code exists.

| Code | Format | Example |
|---|---|---|
| CPT | 5 digits, or 4 digits followed by `F` or `T` | `97110`, `0001F` |
| HCPCS | letter `A` to `V` followed by 4 digits | `J1745` |
| ICD-10-CM | letter (not `U`), digit, letter or digit; optionally `.` and 1 to 4 letters or digits | `M54.50`, `J45.909` |

**Dates.**

- "Today" is the date **in your practice's time zone** (an IANA zone such as `America/Denver`), not UTC.
- A date of service of today is accepted.
- The latest date is the same calendar date next year. From 29 February that is 28 February.
- Earlier dates fail with `DATE_IN_PAST` (past services go through retro review); later ones with `DATE_TOO_FAR`.

**Errors come in two phases.** Within each phase, every problem is returned together, never just the first. Field paths use brackets for array positions: `procedures[0].units`, `procedures[1].code`.

1. **Shape and type.** The body must be a JSON object with the right fields and types. Any problems (a missing required field, `"units": "abc"`, a bad date format) come back together as `INVALID_FIELD` errors, and the business rules are not run.
2. **Business rules.** Once the body parses, we run every rule (coverage, dates, codes, units, note length) and return all failures together.

So a body with a shape error can still show rule errors after you fix it: expect at most two round trips.

Phase 1 example (`422`, `errors[]` only):

```json
[
  {"field": "member_id", "code": "INVALID_FIELD", "message": "Field required"},
  {"field": "procedures[0].units", "code": "INVALID_FIELD", "message": "Input should be a valid integer, unable to parse string as an integer"}
]
```

Phase 2 example is the rejection shown below.

Example request:

```http
POST /v1/provider/requests HTTP/1.1
Authorization: Bearer <token>
Content-Type: application/json
Idempotency-Key: 5d0c1f3e-8a47-4b8e-9a52-0c7d2b61e4a9
X-Request-ID: 3b7e9c1a5d2f4e60

{
  "member_id": "mem_alice",
  "diagnosis_code": "M54.50",
  "date_of_service": "2026-12-02",
  "procedures": [
    {"code": "97110", "units": 12},
    {"code": "97140", "units": 40, "units_confirmed": true}
  ],
  "clinical_note": "Six weeks of physical therapy for low back pain."
}
```

Response `201`:

```json
{
  "id": "b86d96dd-bfb7-4ea1-9751-0f6e4b536fed",
  "member_id": "mem_alice",
  "practice_id": "prac_maine",
  "status": "submitted",
  "diagnosis_code": "M54.50",
  "date_of_service": "2026-12-02",
  "clinical_note": "Six weeks of physical therapy for low back pain.",
  "submitted_at": "2026-11-25T18:00:00Z",
  "decided_at": null,
  "procedures": [
    {"id": 1, "code": "97110", "code_system": "CPT", "units": 12, "outcome": null, "denial_reason_code": null},
    {"id": 2, "code": "97140", "code_system": "CPT", "units": 40, "outcome": null, "denial_reason_code": null}
  ]
}
```

Example phase 2 rejection (`422`): the date has passed, the first code has 4 digits, and 40 units were sent without confirmation. All three are reported together.

```json
{
  "type": "urn:priorauth:error:VALIDATION_FAILED",
  "title": "VALIDATION_FAILED",
  "status": 422,
  "detail": "The submission has errors",
  "request_id": "3b7e9c1a5d2f4e60",
  "errors": [
    {
      "field": "date_of_service",
      "code": "DATE_IN_PAST",
      "message": "Date of service 2026-11-20 is before today (2026-11-25, America/New_York). Past services go through retro review."
    },
    {
      "field": "procedures[0].code",
      "code": "INVALID_PROCEDURE_CODE",
      "message": "'9711' is not a valid CPT (5 digits, or 4 digits + F/T) or HCPCS (letter + 4 digits) code."
    },
    {
      "field": "procedures[1].units",
      "code": "UNITS_NEED_CONFIRMATION",
      "message": "40 units for 97140 is unusually high. If correct, resubmit with units_confirmed: true."
    }
  ]
}
```

Branch on `errors[].code` and `errors[].field`, not on `message`; messages are for people and may be reworded. A field with the wrong JSON type (for example `"units": "abc"`) is reported as `INVALID_FIELD` at the same bracket path.

## 4. Idempotency and retries

Network failures leave you not knowing whether a submission arrived. Send an `Idempotency-Key` header on **every** `POST /v1/provider/requests` so a retry can never create a second request. Use a fresh UUID per logical submission and reuse it only to retry that same submission.

| You send | You get |
|---|---|
| New key | `201`, request created. |
| Same key, same body | `200` with the original request. No new request, nothing else changes. |
| Same key, different body | `409 IDEMPOTENCY_KEY_REUSED`. |
| No key | `201`, and a retry creates a duplicate. |

Details:

- Keys are scoped to your practice. Another practice using the same string does not collide with you.
- "Same body" is compared after trimming and upper-casing codes, so a retry with different letter case still matches.
- A replay is answered before the rules run, so it still returns `200` after the date of service has passed.
- **A rejected submission does not reserve its key.** After a `422`, fix the body and resend with the same key.
- Retry on network errors, timeouts and `5xx` with the same key (and back off). Do not retry `4xx` unchanged: change something first.

## 5. Error format and code table

Every error, from any endpoint, is `application/problem+json` ([RFC 9457](https://www.rfc-editor.org/rfc/rfc9457)):

| Field | Meaning |
|---|---|
| `type` | `urn:priorauth:error:<CODE>`. Stable. |
| `title` | The code. |
| `status` | HTTP status, repeated. |
| `detail` | Human-readable summary. |
| `request_id` | Echo of `X-Request-ID`. Quote it to support. |
| `errors[]` | Field-level problems: `field`, `code`, `message`. Empty when the error is not about specific fields. |

HTTP statuses used: `200`, `201`, `400`, `401`, `403`, `404`, `405`, `409`, `422`, `500`, and rarely another `4xx` (`HTTP_ERROR`).

Codes your integration can meet are listed first; reviewer and administrator codes are included so the table is complete.

| Code | HTTP | Appears in | Meaning |
|---|---|---|---|
| `UNAUTHENTICATED` | 401 | `type`, `title` | Missing, malformed, invalid or expired bearer token. |
| `WRONG_ROLE` | 403 | `type`, `title` | Your role cannot use this endpoint. |
| `NOT_FOUND` | 404 | `type`, `title` | No such resource, or you are not allowed to see it. |
| `VALIDATION_FAILED` | 422 | `type`, `title` | The request has errors; see `errors[]` for every one. |
| `INVALID_FIELD` | 422 | `errors[].code` | A field has the wrong type or shape (for example `units` is not a number). |
| `BAD_REQUEST` | 400 | `type`, `title` | The request could not be understood. |
| `FORBIDDEN` | 403 | `type`, `title` | The request is not permitted. |
| `METHOD_NOT_ALLOWED` | 405 | `type`, `title` | That HTTP method is not supported on this path. |
| `CONFLICT` | 409 | `type`, `title` | The request conflicts with the current state. |
| `HTTP_ERROR` | 4xx | `type`, `title` | Any other HTTP-level error. |
| `INTERNAL_ERROR` | 500 | `type`, `title` | Unexpected server error; quote `request_id` to support. |
| `IDEMPOTENCY_KEY_REUSED` | 409 | `type`, `errors[].code` | This Idempotency-Key was already used with a different body. |
| `MEMBER_NOT_LINKED` | 422 | `errors[].code` | The member is not linked to your practice (or does not exist). |
| `NO_ACTIVE_COVERAGE` | 422 | `errors[].code` | The member has no active coverage on the date of service. |
| `DATE_IN_PAST` | 422 | `errors[].code` | Date of service is before today in your practice's time zone. |
| `DATE_TOO_FAR` | 422 | `errors[].code` | Date of service is more than one year out. |
| `NO_PROCEDURES` | 422 | `errors[].code` | At least one procedure is required. |
| `INVALID_PROCEDURE_CODE` | 422 | `errors[].code` | Procedure code is not a valid CPT or HCPCS format. |
| `DUPLICATE_PROCEDURE` | 422 | `errors[].code` | The same procedure code appears on more than one line. |
| `INVALID_UNITS` | 422 | `errors[].code` | Units must be between 1 and 999. |
| `UNITS_NEED_CONFIRMATION` | 422 | `errors[].code` | More than 30 units needs `units_confirmed: true`. |
| `INVALID_DIAGNOSIS_CODE` | 422 | `errors[].code` | Diagnosis code is not a valid ICD-10-CM format. |
| `NOTE_TOO_LONG` | 422 | `errors[].code` | Clinical note is longer than 10,000 characters. |
| `ALREADY_CLAIMED` | 409 | `type`, `title` | Another reviewer already claimed this request. |
| `INVALID_STATE` | 409 | `type`, `title` | The request's status does not allow this action. |
| `NOT_ASSIGNEE` | 403 | `type`, `title` | Only the assigned reviewer can decide this request. |
| `REVIEWER_CONFLICT` | 403 | `type`, `title` | The reviewer treats this patient and cannot review the request. |
| `UNKNOWN_PROCEDURE` | 422 | `errors[].code` | The decision names a procedure that is not on the request. |
| `DUPLICATE_DECISION` | 422 | `errors[].code` | A procedure was decided more than once. |
| `DECISION_INCOMPLETE` | 422 | `errors[].code` | Every procedure needs a decision. |
| `DENIAL_REASON_REQUIRED` | 422 | `errors[].code` | A denial needs a denial reason code. |
| `UNKNOWN_DENIAL_REASON` | 422 | `errors[].code` | The denial reason code does not exist. |
| `REASON_NOT_ALLOWED` | 422 | `errors[].code` | An approval cannot carry a denial reason. |
| `RATIONALE_TOO_LONG` | 422 | `errors[].code` | Rationale is longer than 10,000 characters. |
| `REASON_REQUIRED` | 422 | `errors[].code` | A reassignment reason is required. |
| `REASON_TOO_LONG` | 422 | `errors[].code` | Reassignment reason is longer than 1000 characters. |
| `UNKNOWN_REVIEWER` | 422 | `errors[].code` | No such reviewer. |
| `ALREADY_ASSIGNED` | 422 | `errors[].code` | The request is already assigned to that reviewer. |

Field-level codes arrive inside `errors[]` of a `422 VALIDATION_FAILED` response. The submit-rule codes (`MEMBER_NOT_LINKED` through `NOTE_TOO_LONG`) are the ones your submission code will see; the reviewer and administrator codes only occur on `/v1/reviewer` and `/v1/admin` endpoints.

## 6. Reading results

| Call | Returns |
|---|---|
| `GET /v1/provider/requests/{id}` | One request. `404 NOT_FOUND` if it is not your practice's. |
| `GET /v1/provider/requests` | Your practice's requests, newest first. Query: `status` (`submitted`, `in_review`, `approved`, `denied`, `partially_approved`), `limit` (1 to 100, default 50), `offset` (default 0). |

Read the outcome from `status` and from each line in `procedures[]`:

- `outcome` is `null` until decided, then `approved` or `denied`.
- A denied line carries `denial_reason_code`: `NOT_MEDICALLY_NECESSARY`, `INSUFFICIENT_DOCUMENTATION`, `NOT_COVERED` or `EXPERIMENTAL`.
- Reviewer rationale and reviewer identity are not exposed to provider offices.

Example of a decided request (fields not shown are as in section 3):

```json
{
  "id": "b86d96dd-bfb7-4ea1-9751-0f6e4b536fed",
  "status": "partially_approved",
  "decided_at": "2026-11-27T16:05:00Z",
  "procedures": [
    {"id": 1, "code": "97110", "code_system": "CPT", "units": 12, "outcome": "approved", "denial_reason_code": null},
    {"id": 2, "code": "97140", "code_system": "CPT", "units": 40, "outcome": "denied", "denial_reason_code": "NOT_COVERED"}
  ]
}
```

## 7. Notifications polling

When a request is decided we create one notification for your practice. There is no webhook; poll.

| Call | Behavior |
|---|---|
| `GET /v1/provider/notifications?unacknowledged=true` | Oldest first. `limit` 1 to 100, default 50. Without `unacknowledged=true`, acknowledged ones are included too. |
| `POST /v1/provider/notifications/{id}/ack` | Marks it handled. Idempotent: repeating it is safe and keeps the first `acknowledged_at`. `404 NOT_FOUND` for an id that is not your practice's. |

Notification:

```json
{
  "id": 7,
  "kind": "decision",
  "request_id": "b86d96dd-bfb7-4ea1-9751-0f6e4b536fed",
  "request_status": "partially_approved",
  "created_at": "2026-11-27T16:05:00Z",
  "acknowledged_at": null
}
```

Loop:

1. `GET /v1/provider/notifications?unacknowledged=true`.
2. For each, fetch `GET /v1/provider/requests/{request_id}` and store the result.
3. `POST .../ack` for each one you stored.
4. Sleep, repeat. If a poll returns a full page (`limit` items), poll again immediately.

Unacknowledged notifications stay in the list, so a crash between steps 2 and 3 only repeats work. Deduplicate on notification `id`. `request_status` is the request's status at read time.

## 8. Versioning

All routes are under `/v1`. Within `/v1` we only add things (new optional fields, new endpoints, new error codes), so ignore JSON fields you do not recognize and treat unknown error codes as the generic error for their HTTP status. A breaking change ships as `/v2`; `/v1` keeps running alongside it.

## 9. Support

Every response carries an `X-Request-ID` header, and every error body repeats it as `request_id`.

- Send your own `X-Request-ID` (any string you can find in your logs, such as a UUID) and we use it as is. Without one we generate it.
- Log it on your side for every call.
- When you contact support (`<SUPPORT_CONTACT>`), send the `X-Request-ID`, the time of the call with its time zone, and your practice id.
- The id lets us find the exact call, including a rejected submission and the errors it received.
- For a `500 INTERNAL_ERROR`, the `request_id` is all we need.
