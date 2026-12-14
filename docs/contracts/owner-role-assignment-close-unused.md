# Owner role-assignment: close unused review contract

This is a separate, explicit user opt-in. Reconciliation remains a read-only
GET and never closes or deletes a receipt.

## Close an unused review

`POST /api/method/clinic_ui.api.owner_staff.close_unused_role_assignment`

Headers: authenticated Owner session, current session epoch/workspace context,
and the normal Frappe CSRF header.

JSON body (exact shape):

```json
{"reviewId":"<64 lowercase hexadecimal characters>"}
```

Successful terminal proof:

```json
{"message":{"status":"not_applied","reviewId":"<same review id>"}}
```

The server binds the receipt lookup to the authenticated actor and current site,
locks the current receipt row using the same lock as confirmation, and closes
only a `pending` row whose database UTC expiry has passed and whose request
digest, requested additions, outcome, and prior receipt-modified value are
NULL. The update is conditional on all those facts. This endpoint does not
touch the target User, issue a receipt, retry confirmation, delete a row, or
clear browser state on its own. Invalid, live, dispatched, malformed, or
unavailable cases do not produce a terminal result; the client must retain its
barrier unless it receives the exact success response.

## Read-only reconciliation

`GET /api/method/clinic_ui.api.owner_staff.reconcile_role_assignment?review_id=<id>`

Only an existing, durably `closed` receipt with no request digest, additions,
or outcome may produce:

```json
{"message":{"status":"not_applied","reviewId":"<same review id>"}}
```

Previously validated `applied` / `not_applied` evidence for a dispatched
request is unchanged. Pending, in-flight, malformed, and unavailable receipts
remain `unknown`. The UI must not automatically call the close POST; it should
offer it as a separate user action and clear its session barrier only after a
validated terminal response.

## Staged v1 → v2 migration (not run)

`deploy/clinic-site-template/migrate_owner_role_assignment_review_v1.py`
defaults to dry-run and accepts only the exact reviewed v1 `SHOW CREATE TABLE`
definition with no table triggers. Drift or an existing backup refuses the
migration. Before `--apply`, the operator must take and verify a UAT database
backup; the artifact additionally creates a dated table copy and verifies its
row count before replacing the state CHECK constraint. It never deletes the v1
table or backup. No DDL, configuration, UAT write, or deployment is performed
by this change.

Rollout order: deploy the source that understands v2 while leaving assignment
readiness fail-closed against the still-v1 table; take and verify the UAT
backup; run and review dry-run; apply only with the explicit external-backup
confirmation and a previously unused dated backup-table name; then independently
verify the v2 definition, backup row count, and readiness before any separate
operator-controlled activation. Existing v1 rows remain unchanged; this
migration only adds the closed-state shape to the constraint.
