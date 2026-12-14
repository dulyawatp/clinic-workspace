# Add Patient Native Atomicity Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans. Steps use checkbox (`- [ ]`) syntax.

**Goal:** Establish whether native Add Patient can safely create a new linked Customer as part of one atomic registration.

**Architecture:** Use an owner-private proof harness on a fresh synthetic enrollment. Use the installed native controller, pinned hook manifest and reviewed dormant receipt store; do not route real traffic or replace the runtime gate in this phase. Record an explicit proceed/stop decision for the ordinary registration implementation.

**Tech Stack:** Pinned Clinic image; Frappe 16.54.0, ERPNext 16.52.1, Marley `dda107b26e3a0fe1dbd65c7257371235de054a04`, MariaDB 11.8.9.

**Spec:** `docs/superpowers/specs/2026-12-06-add-patient-native-atomicity-design.md`

## Global Constraints

- Fresh, loopback-only, isolated synthetic site, distinct volumes and account; no `18093`, existing test sites, production, or shared data changes.
- Do not use privileged authority for the native Patient insert. Operator setup may prepare the isolated actor and fixtures; assert the actual ordinary actor and effective native Create at the operation.
- No Customer picker, existing Customer reuse, general Customer grants or side effects beyond the linked trio, two links and one receipt. Keep all registration routes disabled; never reuse U1 or weaken the existing Call Log guard.
- Pin exact file/image versions, hook list, site defaults and reviewed ledger schema. No fresh deployment, source staging/commit or external publication without separate approval.

## Review Focus

- An early Contact hook commit survives the outer rollback; check independent committed visibility while the exact transaction is still open.
- A matching historical Call Log may be changed without an extra row; compare the existing row's exact private fingerprint before and after.
- A late failure after receipt staging must not leave a success receipt or any registration row.
- Similar Customer names must not cause reuse or changes to an existing native Customer.
- An absent or disabled native hook/setting produces misleading evidence; verify the exact activated configuration before running.

### Task 1: Prepare an attributable native test

**Inputs:** `deploy/clinic-site-template/install_reception_registration_store.py`; `.superpowers/sdd/2026-12-05-native-release-readiness/registration-storage-native.md`; `frappe-apps/clinic_ui/clinic_ui/runtime/patient_registration_port.py`, `patient_registration_transaction.py`, `patient_registration_store.py`, and `patient_registration_safety.py` in the same runtime directory.

- [ ] Prepare an owner-private source/overlay manifest and an enrolled disposable site. Pin actual image IDs, native versions, relevant controller and hook bytes, site schema, site configuration and the reviewed dedicated ledger; assert legacy receipt storage untouched. Do not archive dirty source wholesale. Stop on unsupported prerequisites.
- [ ] Seed distinct synthetic inputs for one success, one late post-insert failure and one post-receipt-staging failure, with a matching Call Log per input and a pre-existing Customer whose name could collide. Record independent baseline snapshots of affected tables and protected records; confirm fee/message automation off, native Customer linkage on, and the ordinary actor has no general Customer CRUD added by the test.
- [ ] Build a private proof runner (not a whitelisted endpoint). For a known uncommitted control change, verify the independent reader does not see it and does see a committed control change. For the actual tests run the same native Patient insert/effects contract used by registration (not a reimplementation of the Customer/Contact hooks); inspect hook order and observed synthetic matching inputs without altering hook execution. Record script path/hash and exact commands/exits.

### Task 2: Prove commit, rollback and no early visibility

**Inputs:** Task 1 exact site, manifest, actors, synthetic cases and proof runner. **Output:** Sanitized `native-atomicity-report.md` in the ignored plan workspace.

- [ ] Run the two failure controls with distinct operation identities. Observe visibility independently after native insert and again before rollback after receipt staging where applicable. Require zero committed Patient/Customer/Contact/links from each case, no committed receipt, unchanged pre-existing Customer and matching Call Log, and no appointment, fee, invoice, payment or message side effects. Stop on partial writes, leaked visibility or uncertain execution; preserve evidence, do not retry.
- [ ] Only if failures roll back exactly, run the success case once. Require the independent connection to see no new business rows before commit and exactly one of each expected record and receipt afterward. Compare identity, link targets, contact detail fields, and protected table digests; require the created Patient’s `customer` to be the newly committed Customer, not the existing one.
- [ ] Reconcile raw logs and scope. Mark PASS for this native prerequisite only, or BLOCKED with the first mismatch and why opening registration is unsafe. A PASS informs the later plan for ordinary authorization, duplicate acknowledgement, status recovery and the same-Patient Visit Charges acceptance; it is not an endpoint or release sign-off.
