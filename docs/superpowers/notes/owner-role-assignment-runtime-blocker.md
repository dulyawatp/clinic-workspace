# Owner role assignment runtime blocker

The Owner role-assignment facade is **disabled in the composed production
`Gateway`**. `OwnerAssignmentGatewayMixin._assignment_ready()` returns `None`;
offline gateway doubles override it only to test the storage and endpoint
contract. A production preview cannot issue a receipt, and confirmation returns
unavailable before receipt locking, claim, or native `User.save()`.

## Why it is disabled

- The facade obtains `frappe.db._conn`, the request's shared connection. Its
  `commit()` or `rollback()` therefore also affects unrelated work in the
  caller's transaction. Receipt issuance previously committed during preview;
  confirmation rollback could discard unrelated request writes.
- `SHOW CREATE TABLE` attests only the dedicated review table's definition. It
  does not establish visibility/absence of database triggers on the review,
  `tabUser`, or `tabHas Role` tables.
- Frappe `User.save()` runs native validation and post-save callbacks. A SQL
  savepoint would not establish that queued Frappe callback state is scoped to
  that savepoint, nor roll back effects already emitted outside the database.
  The facade cannot claim that those non-database effects are reversible.
- The owner authority and assignment catalog are resolved before the receipt
  and target locks. The current facade cannot prove that authority revocation
  or catalog drift is serialized against the final write.
- The endpoint's outer request lifecycle may commit or roll back the same
  connection. No dedicated request/transaction context is currently enforced
  for this capability.

## Requirements before enabling

1. Provide an enforceable isolated request/transaction boundary: no unrelated
   pending writes at entry, no outer commit/rollback that can include unrelated
   work, and receipt plus native `User` rows in that same transaction. Do not
   use a second connection for the receipt.
2. Recheck named Owner authority and the exact live catalog under the
   serialization boundary used for the target write.
3. Prove trigger visibility and absence for the relevant tables; fail closed
   if the database principal cannot establish complete visibility.
4. Audit the pinned Frappe `User.save()` callback queues and any external
   effects. Do not assume savepoint rollback covers callbacks or external
   effects. Verify callback behavior and rollback/commit markers on an
   isolated disposable site before making the native mutation reachable.
5. Preserve strict post-save readback and reconcile uncertain commits without
   replay.

The offline facade/store tests validate data contracts only. Their fake store
readiness and transaction model do not satisfy these production requirements.
