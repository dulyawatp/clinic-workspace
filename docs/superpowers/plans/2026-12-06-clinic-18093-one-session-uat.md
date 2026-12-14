# Clinic 18093 One-Session UAT Implementation Plan

> **For agentic workers:** Use subagent-driven development or executing-plans. Keep a single release ledger; reconcile each lane before moving to a dependent task.

**Goal:** Serve one exact customer-like candidate on `18093` and verify all six Clinic workflows in one UAT session.

**Architecture:** Assemble from pinned source and explicitly reviewed overlays, not the dirty worktree or prior synthetic image. Keep the existing U1 bench intact as rollback; the prepared synthetic candidate is the only new site served on `18093`.

**Spec:** [Clinic handover and UAT execution decision](../../assessments/2026-12-05-production-handover.md#uat-execution-decision--2026-12-06).

## Constraints and review focus

- No `18443`, extra published target, interim integration, pilot data copy, permission bypass, broad schema sync, production change or remote operation.
- Source revision labels do not prove packaged bytes. Require a reviewed input manifest, exact build/run image identities and correct frontend/backend/worker import and asset origins. Verify any overlap in overlay chains before packaging.
- The current native site is reserved for U1. Use a fresh synthetic site under the existing `18093` entry point; keep the exact old service healthy/available to restore after cutover.
- Retain ordinary-role and negative controls, exact same-Patient handoff, no unintended financial/outbound effects, and explicit results per workflow. Reuse applicable earlier evidence and do not replay unchanged unit or UAT cases.

### 1. Freeze the source inputs (offline)

- [ ] Inventory exact archive base, frontend and dependency/lock inputs, Clinic UI and Photos production trees, and runtime entry points for frontend/backend/workers. Record each previously approved overlay with manifest path, latest SHA, and applicable earlier checkpoints. Flag missing, conflicting or unapproved bytes; no implicit copy from the worktree.
- [ ] Reconcile blockers, then authorize a closed release input manifest. Only then assemble one artifact from that manifest. Verify packaged bytes, startup origin, exact dependency/native app versions, and required artifact checks once. Keep the previous synthetic image as reference evidence only.

### 2. Prepare and switch only `18093`

- [ ] Before touching a site, review the exact synthetic roles, fixture effects, native schema/config, new enrollment identity and rollback pin. Preserve all old volumes/project identities; direct any setup only at the new synthetic site with no port during internal preparation. Missing scope, approval or parity stops the operation.
- [ ] Bind only the verified candidate to `18093`. Verify default-off, published identity, serving processes and rollback route without running workflow writes. Leave the old site unchanged; do not alter U1 routing to make the candidate pass.

### 3. Run the single integration session

- [ ] Follow the six-workflow checklist in `.superpowers/sdd/2026-12-06-add-patient-ordinary-reception/18093-acceptance-matrix.md` on the exact approved release and synthetic configuration. Record `pass`, `fail`, `blocked` or `not run` separately per workflow, with attributable native evidence, and use same Patient through the billing handoff. On a required failure, stop dependent writes and rerun only affected checks after an approved repair.

### Approved Desk handoff and readiness gates

Keep six workflows and seven participating identities: Reception, Doctor,
Pharmacy, Cashier, Manager, Clinic Admin and a separately named Owner. Reception
can register Patients; use an existing actor without native Patient Create
for the negative case rather than changing a Reception account mid-session.
For partial PO receipt and Admin master edits, use Clinic followed by native
Frappe Desk on the same site and session. This does not certify an in-Clinic
write for either action. Other workflow requirements are unchanged.

- [ ] Prepare approved synthetic appointment settings and native master
  fixtures without creating workflow outcomes in advance. Record native
  readback and unchanged workflow/outbound counts. Verify that the test
  Appointment Type has the agreed positive Default Duration (30 minutes for
  `UAT Consultation`); the practitioner schedule's slot length does not
  prove the linked Appointment Type's duration.
- [ ] Reconcile actions with actual native roles. Distinguish missing native
  grants from missing Clinic routes. Do not give Doctor invoice authority for
  charge review or make Clinic Admin an Owner to provision staff. Keep native
  role changes and named Owner provisioning explicit.
- [ ] At cutover verify read-only executable filesystems, exact running image
  and assets, sole loopback publication and rollback. Start no workflow writes
  until the settled release and all six workflows are ready.
- [ ] In the one session, record the Pharmacy handoff to the native PO and
  verify the partial receipt, per-line stock/batch deltas and remaining
  quantity. Record the Admin handoff to the native master and verify the
  ordinary actor and changed fields. Label those actions **Desk**.

### Approved final scope and evidence budget

- [ ] Native preparation: grant Pharmacy only Batch and Purchase Order Read
  beyond current roles; Manager uses Company scope for Patient Appointment.
  Provision the named synthetic Owner with the existing native operator
  command, map the dedicated Owner native role to MGR on this site, and
  verify the effective access in both workspaces. No ordinary account gets
  System Manager, no Doctor invoice or Lab execution permission. Confirm
  existing account and business/outbound counts except for expected staff
  setup effects. Capture the exact changed native grants and rollback.
- [ ] Clinic Lab: run failing then passing focused tests for the actual
  enrolled linked Encounter action and the native Lab prescription to Service
  Request path. Verify it rejects inaccessible templates and preserves exact
  Encounter identity, authorization, and existing native effects.
- [ ] Clinic Pharmacy: run failing then passing focused tests for native,
  warehouse-specific low stock/reorder read, including an unreadable threshold
  that must not become a false low-stock classification. Leave partial PO
  receipt and transfer to same-site Desk; Manager submits the PO.
- [ ] After reconciling all writers, freeze the exact reviewed source and
  frontend deltas, build once as needed, verify installed origins and bytes,
  then run once on the settled pin. In the matrix, distinguish Clinic from
  Desk, and mark actual staff reassignment not certified unless the
  approved participant set contains a safe target. Fill all required and
  case-relevant optional fields with complete synthetic data; read back and
  compare submitted values through normal UI/native records.
# Approved Doctor/Cashier UAT prices — `18093` only

These are synthetic fixture inputs, not live master data or a successful UAT result. Use THB, one unit per service. Keep the existing nonbillable Lab order as a negative control.

| Service | Approved unit price (THB) |
| --- | ---: |
| Practitioner consultation | 500 |
| CBC | 250 |
| Blood glucose | 120 |
| Lipid panel | 450 |
| UAT Synthetic Lab Order Only | Nonbillable; must not appear on invoice |

For a case containing all four billable services, the expected line subtotal before any native tax or discount is THB 1,320 (Lab THB 820). This is a test oracle only. Compare the actual lines and totals returned by ERPNext; do not put these values in Clinic pricing logic. Price approval alone does not authorize creating fixtures outside Clinic UI, changing role permissions or issuing a draft before its data is ready.
