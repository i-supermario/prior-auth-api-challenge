#!/usr/bin/env bash
# End-to-end smoke test against the running stack: real HTTP requests, real tokens, real DB.
# Usage: docker compose up -d --build && docker compose exec api python -m scripts.seed
#        scripts/smoke.sh                      (API defaults to http://localhost:8000/v1)
# Stops at the first unexpected status or value. Safe to re-run: each run uses fresh keys.
set -euo pipefail

API=${API:-http://localhost:8000/v1}
RUN=$(date +%s)
DOS=$(python3 -c "import datetime; print(datetime.date.today() + datetime.timedelta(days=14))")

tok() { docker compose exec -T api python -m scripts.make_token "$1"; }
json() { python3 -c "import sys, json; d = json.load(sys.stdin); print($1)" <<<"$BODY"; }
fail() { echo "FAIL: $*"; echo "  last response: $BODY"; exit 1; }
ok() { echo "ok   $*"; }

# call EXPECTED_STATUS METHOD PATH TOKEN [JSON_BODY] [extra curl args...]; sets BODY and STATUS
call() {
  local expected=$1 method=$2 path=$3 token=$4 data=${5:-}
  shift $(($# < 5 ? $# : 5))
  local args=(-s -o /tmp/smoke_body.$$ -w '%{http_code}' -X "$method" "$API$path")
  [[ -n $token ]] && args+=(-H "Authorization: Bearer $token")
  [[ -n $data ]] && args+=(-H "Content-Type: application/json" -d "$data")
  STATUS=$(curl "${args[@]}" "$@")
  BODY=$(cat /tmp/smoke_body.$$)
  [[ $STATUS == "$expected" ]] || fail "$method $path: expected $expected, got $STATUS"
}
trap 'rm -f /tmp/smoke_body.$$' EXIT

OFFICE=$(tok u_maine_1) REVIEWER=$(tok u_rev_nurse) OTHER_REVIEWER=$(tok u_rev_doc)
SMITH=$(tok u_rev_smith) MEMBER=$(tok u_alice) ADMIN=$(tok u_admin)
SUBMISSION='{"member_id":"mem_alice","diagnosis_code":"M54.50","date_of_service":"'$DOS'",
  "procedures":[{"code":"97110","units":12},{"code":"97140","units":8}],
  "clinical_note":"Synthetic smoke-test note."}'

call 200 GET /health ""
ok "health"

# --- Identity and roles
call 401 GET /office/requests ""
[[ $(json "d['type']") == *UNAUTHENTICATED ]] || fail "missing token should be UNAUTHENTICATED"
call 403 GET /reviewer/queue "$MEMBER"
[[ $(json "d['type']") == *WRONG_ROLE ]] || fail "member on reviewer route should be WRONG_ROLE"
ok "401 without a token, 403 for the wrong role"

# --- Submit, idempotency, rejection
call 201 POST /office/requests "$OFFICE" "$SUBMISSION" -H "Idempotency-Key: smoke-$RUN"
ID=$(json "d['id']")
[[ $(json "d['status']") == submitted ]] || fail "new request should be submitted"
ok "office submits ($ID)"

call 200 POST /office/requests "$OFFICE" "$SUBMISSION" -H "Idempotency-Key: smoke-$RUN"
[[ $(json "d['id']") == "$ID" ]] || fail "replay should return the original request"
ok "same key + same body replays the original (200)"

call 409 POST /office/requests "$OFFICE" '{"member_id":"mem_dan","diagnosis_code":"M54.50","date_of_service":"'$DOS'","procedures":[{"code":"97110","units":1}]}' -H "Idempotency-Key: smoke-$RUN"
[[ $(json "d['type']") == *IDEMPOTENCY_KEY_REUSED ]] || fail "different body should be IDEMPOTENCY_KEY_REUSED"
ok "same key + different body is rejected (409)"

call 422 POST /office/requests "$OFFICE" '{"member_id":"mem_alice","diagnosis_code":"bad","date_of_service":"2020-01-01","procedures":[{"code":"97110","units":50}]}'
CODES=$(json "' '.join(sorted(e['code'] for e in d['errors']))")
[[ $CODES == "DATE_IN_PAST INVALID_DIAGNOSIS_CODE NO_ACTIVE_COVERAGE UNITS_NEED_CONFIRMATION" ]] || fail "expected all four errors, got: $CODES"
REJECTED_ID=$(json "d['request_id']")
ok "a bad submission returns every error at once (422: $CODES)"

call 200 GET "/admin/submission-attempts?http_request_id=$REJECTED_ID" "$ADMIN"
[[ $(json "d[0]['outcome']") == rejected ]] || fail "support should find the rejected attempt"
ok "support finds the rejected attempt by its request_id"

# --- Review: queue, conflict of interest, claim, decide
call 200 GET "/reviewer/queue?limit=100" "$REVIEWER"
[[ $(json "'$ID' in [r['id'] for r in d]") == True ]] || fail "request should be in the queue"
call 200 GET "/reviewer/queue?limit=100" "$SMITH"
[[ $(json "'$ID' in [r['id'] for r in d]") == False ]] || fail "Dr. Smith treats Maine patients and must not see it"
ok "queue shows the request, but not to the conflicted reviewer"

call 200 POST "/reviewer/requests/$ID/claim" "$REVIEWER"
[[ $(json "d['status']") == in_review ]] || fail "claimed request should be in_review"
P1=$(json "d['procedures'][0]['id']") P2=$(json "d['procedures'][1]['id']")
call 409 POST "/reviewer/requests/$ID/claim" "$OTHER_REVIEWER"
[[ $(json "d['type']") == *ALREADY_CLAIMED ]] || fail "second claim should be ALREADY_CLAIMED"
ok "reviewer claims it; a second claim is rejected (409)"

call 200 POST "/reviewer/requests/$ID/decision" "$REVIEWER" '{"decisions":[{"procedure_id":'$P1',"outcome":"approved"},
  {"procedure_id":'$P2',"outcome":"denied","denial_reason_code":"NOT_MEDICALLY_NECESSARY","rationale":"Criteria not met."}]}'
[[ $(json "d['status']") == partially_approved ]] || fail "one approve + one deny should be partially_approved"
ok "reviewer decides per procedure (partially_approved)"

# --- Who sees what
call 200 GET "/member/requests/$ID" "$MEMBER"
LEAKS=$(json "[k for k in ('clinical_note', 'rationale', 'assigned_reviewer_id', 'denial_reason_code') if k in str(d)]")
[[ $LEAKS == "[]" ]] || fail "member view leaks internal fields: $LEAKS"
[[ $(json "d['procedures'][1]['denial_reason']") == "Not medically necessary" ]] || fail "member should see the plain-language reason"
ok "member sees outcomes and a plain-language reason, no internal fields"

call 200 GET "/office/notifications?unacknowledged=true&limit=100" "$OFFICE"
NOTE=$(json "[n['id'] for n in d if n['request_id'] == '$ID'][0]")
call 200 POST "/office/notifications/$NOTE/acknowledge" "$OFFICE"
[[ $(json "d['acknowledged_at']") != None ]] || fail "notification should be acknowledged"
ok "office gets the decision notification and acknowledges it"

# --- Audit
call 200 GET "/admin/requests/$ID/audit" "$ADMIN"
ACTIONS=$(json "' '.join(e['action'] for e in d)")
[[ $ACTIONS == "submitted claimed decided notification_acknowledged" ]] || fail "audit trail: $ACTIONS"
ok "admin sees the full audit trail ($ACTIONS)"

call 200 GET /admin/reviewers/workload "$ADMIN"
ok "reviewer workload"

echo "PASS: all smoke checks against $API"
