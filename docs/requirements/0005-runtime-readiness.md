# 0005: Partial outage containment

Status: pending-verification

- Owner: API application lifecycle
- Created: 2026-12-17
- Related ADRs: 0001 and 0004

## Problem and scope

A successful in-memory version response did not imply that a worker could
serve the console or finish requests. The exact stalled thread was not
captured. Detect a stalled worker pool or state lock, avoid accepting new work
indefinitely, and keep the console shell reachable. Do not change account
selection, credentials, upstream traffic, or retry policy. Do not cancel or
replay accepted work, migrate data, or restart processes automatically.

## Owners and interfaces

| Concern | Owner | Interface and failure behavior |
| --- | --- | --- |
| Local capacity | Application lifespan | One bounded periodic check per app, independent of incoming probe traffic |
| State lock | AccountService | Bounded availability check without loading records; log slow result updates after release |
| Transaction waits | Account Repository | Transaction-local limits, normal rollback on error |
| Admission and HTTP | API application | Anonymous, non-cacheable readiness; reject new submissions with 503 on sustained failure; retain the version contract |
| Static files | Console asset handler | Separate capacity for ordinary small assets; retain file headers and path checks |
| Container health | Deployment probe | Check application readiness and the actual console entry page, not upstream services |

Runtime diagnostics contain only counts, durations and code locations. They
must not contain request data, local variables or a copy of persisted state.
The frontend has no new interactions. Existing persistence ownership and
transaction boundaries remain unchanged; no ADR or migration is needed.

## Acceptance and verification

- Saturate a small worker pool and hold the state lock separately: verify the
  readiness status, submission response, static file delivery and recovery.
- A transient delay must not open the submission circuit. No queued probe or
  extra worker should accumulate on timeout or shutdown.
- Verify sanitized diagnostics and exercise valid and invalid HTTP probe results.
- Check rollback and database timeout isolation, then run the backend suite.
- Check the built container in staging before rollout. Roll back the image and
  any deployment health overrides together; no data conversion is required.

## Verification state

Local tests exercised worker exhaustion, lock contention, admission and
recovery, shutdown, redaction, container probe failures, SQLite rollback and
transaction-local limits in PostgreSQL 18.7. A loopback Uvicorn smoke check
with one occupied worker kept the homepage accessible and reported failed
readiness until release. Docker image execution and production rollout have
not been verified.
