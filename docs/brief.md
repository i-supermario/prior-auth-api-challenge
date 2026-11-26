# Original brief (verbatim requirements, Oxbridge Health Engineering Challenge)

## Note from tech lead
- Stack: Python and PostgreSQL. Runnable on AWS; no deploy needed. Framework/libraries our call.
- AI tools: use them.
- Identity: identity service issues a token with user ID and role. Fake it. No sign-up/login.
- Data: seed members, providers, reviewers, coverage, patient–practice links. No screens/endpoints to manage it.
- We'll live with this code for years; UM team changes its mind often.
- Unclear/contradictory requirements: make a call and write it down.

## Who uses it
Members; provider offices; reviewers (nurses and physicians); operations admins. Each group has its own roadmap, changes independently, on different teams; new groups coming (auditors next).

## Submitting
- Offices submit only for patients linked to their practice.
- A request: one or more procedures (CPT or HCPCS, each with units), a diagnosis (ICD-10), planned date of service. Optional clinical note.
- No procedures that already happened (retro review, out of scope). Not more than a year out.
- Patient must have active coverage on the date of service.
- Offices nationwide, Maine to Hawaii.
- More than 30 units for a single procedure is almost always a typo.
- When rejected, tell offices exactly what to fix.

## Reviewing
- Reviewers pick up new requests from the queue; theirs until they decide or an admin hands it to someone else.
- A reviewer must never review a request for a patient they treat.
- Approve/deny each procedure individually; any denial needs a reason; submit decision for the whole request at once.
- Decisions are final; appeals out of scope.

## Who sees what
- Members: their requests and whether each procedure was approved. Clinical notes and reviewer reasoning are internal; members must never see them.
- Offices: the requests they submitted.
- Admins: everything.

## Compliance
- Audited regularly: for any request, show every step — who did what, when.
- An audit found a request "approved" with no record of who approved it. Must not happen again.
- HIPAA-covered entity.

## Support
- When an office says "my submission didn't go through," support must find out what happened.

## Partners
- Large provider groups connect their systems directly; their IT builds from our documentation alone.

## Wishlist
- Offices notified when a decision is made.
- Team leads see how many open requests each reviewer has.

## Deliverable
Private copy of template repo, synthetic data only, README with: how to run; decisions and assumptions (unclear/contradictory items and what was decided); how AI was used. Followed by a 45-minute walkthrough with a live change.
