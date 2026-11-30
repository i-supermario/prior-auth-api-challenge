# Walkthrough

An end-to-end demo with curl: submit, claim, decide, the member view, the office notification and the admin audit trail. Start the stack and seed it first (see the [README](../README.md)).

Needs `python3` (used to pull ids out of JSON). Coverage is seeded relative to the day you run the seed, so re-run it if the stack has been up for days. Run these in one shell session, in order. Dates are relative to today; the `date -v+14d` form is macOS/BSD. On GNU/Linux use `date -d '+14 days' +%F`.

```bash
API=localhost:8000/v1
tok() { docker compose exec -T api python -m scripts.make_token "$1"; }
OFFICE=$(tok u_maine_1); REVIEWER=$(tok u_rev_nurse); MEMBER=$(tok u_alice); ADMIN=$(tok u_admin); SMITH=$(tok u_rev_smith)
json() { python3 -c "import sys,json; d=json.load(sys.stdin); print($1)"; }   # tiny jq stand-in

# 1. Office submits (201). Date of service is two weeks out; the Idempotency-Key makes retries safe.
DOS=$(date -v+14d +%F)      # GNU: date -d '+14 days' +%F
curl -s -X POST $API/office/requests -H "Authorization: Bearer $OFFICE" \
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
curl -s "$API/office/notifications?unacknowledged=true" -H "Authorization: Bearer $OFFICE" | tee /tmp/notes.json
N=$(json "d[0]['id']" < /tmp/notes.json)
curl -s -X POST $API/office/notifications/$N/acknowledge -H "Authorization: Bearer $OFFICE"

# 7. Admin reads the audit trail and the reviewer workload.
curl -s $API/admin/requests/$ID/audit -H "Authorization: Bearer $ADMIN"
curl -s $API/admin/reviewers/workload -H "Authorization: Bearer $ADMIN"
```

Error handling and support lookup: a bad submission returns every problem at once (`application/problem+json`), and the admin can look up the attempt by the `request_id` in that response.

```bash
curl -s -X POST $API/office/requests -H "Authorization: Bearer $OFFICE" -H "Content-Type: application/json" \
  -d '{"member_id":"mem_alice","diagnosis_code":"bad","date_of_service":"2020-01-01","procedures":[{"code":"97110","units":50}]}'
curl -s "$API/admin/submission-attempts?limit=1" -H "Authorization: Bearer $ADMIN"
```
