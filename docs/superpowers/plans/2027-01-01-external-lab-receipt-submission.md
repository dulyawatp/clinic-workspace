# External Lab Receipt Submission Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Submit the tracking document at receipt and allow only the prescribing Doctor to interpret and review it afterward.

**Architecture:** Implement the controller before granting Submit. Reuse existing validation from both native lifecycle paths. Package the metadata separately; neither commit enables a Workflow.

**Tech Stack:** Frappe 16.54.0, ERPNext 16.52.1, Marley 16.6.1, Python, pytest.

**Spec:** [Approved option C](../specs/2027-01-01-external-lab-receipt-submission-design.md)

## Global Constraints

- Only `Clinic External Lab Request`; no core changes, permission bypass, custom locks or SQL.
- No staff assignments, File hooks, Cancel/Amend, shared Workflow changes, deployment or UAT writes in this increment.
- Same person may receive and review with both roles and exact prescriber identity. No separate-person rule.
- Confirm only evidence actually viewed. Changed evidence requires redisplay and fresh confirmation, even without a state change. This is a release gate, not something the controller can prove alone.

## Review Focus

1. Direct submission of Ordered or Sent must not skip receipt.
2. A submitted edit must still enforce clinical identity and terminal protection.
3. Combined roles must work for the prescriber, not a different doctor.
4. An altered report link or forged audit stamp must fail.
5. Metadata must not make other fields editable or extend unrelated privileges.

---

Paths below are relative to the repository root. Set:

```sh
D=frappe-apps/clinic_ui/clinic_ui/clinic_ui/doctype/clinic_external_lab_request
T=frappe-apps/clinic_ui/tests/unit
export PYTHONPATH=frappe-apps/clinic_ui:deploy/clinic-site-template
```

### Task 1: Validate the submission lifecycle

**Files:** `$D/clinic_external_lab_request.py`, `$T/test_external_lab_validation.py`, `$T/test_external_lab_schema.py`.

**Interfaces:** `ClinicExternalLabRequest.validate(self) -> None` and `before_update_after_submit(self) -> None` call common `_validate_request(self) -> None` using `get_doc_before_save()` and native `docstatus`.

- [ ] Extend `_previous` to preserve actual prior status; set proposed status separately. In `test_preparation_then_transition_uses_persisted_inputs_and_stamps_audit` assert receipt `(1, RECEPTION_ACTOR)` for `(docstatus, received_by)` and review `(1, ACTOR)` via the submitted hook. Exercise separate interpretation save first.
- [ ] Add `test_wrong_state_status_pair`, `test_submitted_review_authority`, `test_submitted_evidence_immutable`. Assert rejection for wrong prior/current status, skipped or backward transitions, edits after Reviewed, non-prescriber with both roles, moved report, changed order/practitioner, altered receipt and forged review fields. Assert success for the same dual-role prescriber receiving then reviewing. Keep the AST test restricted to exactly the two lifecycle hooks and reviewed helper calls.
- [ ] Run `python3 -B -m pytest -q "$T"/test_external_lab*.py`; confirm failures for missing submitted hook and invalid transitions currently accepted.
- [ ] Enforce Ordered/Sent = 0, Received/Reviewed = 1. Only Sent → Received changes 0 → 1. Keep initial blank-to-Ordered handling, reject submitted inserts, and require saved evidence before transitions. Preserve existing role, exact order, encounter, report and server audit checks. Do not call save or submit from hooks.
- [ ] Rerun the focused command; require all green and independent review. Commit only the three files: `git commit -m "Validate external lab receipt and submitted review" -- "$D/clinic_external_lab_request.py" "$T/test_external_lab_validation.py" "$T/test_external_lab_schema.py"`.

### Task 2: Package the narrow native permissions

**Files:** `$D/clinic_external_lab_request.json`, `$T/test_external_lab_schema.py`.

**Interfaces:** Task 1 hooks; native DocType metadata consumed by Frappe sync.

- [ ] Extend `test_external_lab_identity` and `test_external_lab_permissions` with these assertions. Replace the old zero-Submit assertion, update both `RIGHTS` entries and the exact metadata and field allowlists, retaining all other checks:

```python
assert meta["is_submittable"] == meta["protect_attached_files"] == 1
assert not meta.get("queue_in_background")
assert {f["fieldname"] for f in meta["fields"] if f.get("allow_on_submit")} == {
    "interpretation", "workflow_state", "reviewed_by", "reviewed_at",
}
assert all(r["submit"] == 1 and not r["cancel"] and not r["amend"] for r in rows)
```

- [ ] Run `python3 -B -m pytest -q "$T/test_external_lab_schema.py"`; expect missing flags and Submit disabled.
- [ ] Set those metadata flags, keep audit fields read-only, and grant Submit only to `Clinic External Lab Reception` and `Clinic External Lab Doctor`. Preserve every other right and existing role provisioning.
- [ ] Run focused tests then `python3 -B -m pytest -q frappe-apps/clinic_ui/tests deploy/clinic-site-template` once on the reconciled tree. Check `git diff --check`, review the exact permission delta independently, then stage only the JSON and schema test and commit by path. Push reviewed milestones to the feature branch only.

## Separate acceptance gate before exposure

Qualify installed and upgrade metadata, effective permissions, native Workflow self-approval for the exact prescriber and synchronous receipt. Prove same-state evidence changes invalidate confirmation in the actual Clinic UI; `apply_workflow` reloads the saved document. If native version handling cannot bind the viewed evidence, stop for approval before custom concurrency logic. Do not treat an offline test as UAT.

Require authorized site configuration and backups before testing two orders per visit, wrong actors, private original retention against deletion/replacement/detachment/publication, revoked access, correction history and interrupted actions. Read back before retry. Verify unchanged orders, stock and ledgers. Keep activation blocked until these checks and correction authority are resolved.
