# Ordinary Reception Tx B Authority Fence Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans. Steps use checkbox (`- [ ]`) syntax.

**Goal:** Prove in local tests that only the definite winner can reach current ordinary REC authority on its exact locked pending operation and concrete native DB connection.

**Architecture:** Add ordinary-only reauthorization to the gate and an inactive ordinary port that reuses the established native claim/lock/rollback primitives. Protect its state transitions and leave native write/commit unavailable; do not wire a route, enable a flag, or change the historical U1 port behavior.

**Tech Stack:** Existing Clinic UI Python/Frappe adapter, exact mysqlclient connection identity, dedicated native registration store.

**Spec:** `docs/superpowers/specs/2026-12-06-add-patient-ordinary-reception-design.md`

## Global constraints

- Local source and test-double evidence only. No active ordinary caller, native mutation staging, capability, network/runtime/DB action, site settings, grants, UI, or Git mutations.
- Exact dedicated store and original actor/site/SID, request, payload digest, fixed Creator, distinctly selected REC base, and pending row; no historical/store fallback.
- No generic insert permission bypass, raw logging, claim retry, regular return after unsafe rollback, or broader user/session/ACL guarantee. U1 and status semantics unchanged.

## Review focus

- An equal operation argument or a failed/unknown claim commit is not a lock proof; connection reconnection may change the server thread while keeping a Python driver object.
- A config refresh is one read, not a lease: switch/secret/base/site/actor drift before reauthorization must deny, and concurrent operator cutover needs later drained proof.
- No storage or binding fallbacks, no unverified native stage. Framework-role cache cannot rescue a direct Creator removal or unsupported native ACL.

### Task 1: Inactive exact ordinary claim fence and reauthorization

**Modify:** `frappe-apps/clinic_ui/clinic_ui/endpoints/patient_registration_gate.py`, `.../runtime/patient_registration_port.py`.

**Test:** `frappe-apps/clinic_ui/tests/unit/test_patient_registration_gate.py`, `test_patient_registration_port.py`.

**Gate interface:** Add bound `rec_base_role: str` to `OrdinaryRegistrationBinding`, from the one native REC map match already checked. Implement `reauthorize_enrolled_registration_create(gateway, binding, locked_operation, csrf_token) -> bool` for the inactive port. Reject invalid binding/shape or any mismatched exact operation first. Refresh site config before checking exact ordinary marker, literal switch, separate decoded secret (constant-time compare), and selected REC/native cookie/epoch/POST/CSRF. Use `_selected_registration_actor(..., current_actor=True)` for enabled System User and direct current Has Role locks. Require same actor/site/SID, exact prior REC base match and both supplemental roles; then call `ordinary_patient_acl_current` with current locked roles and the fixed Creator. Return `False` on disagreement/exception. This helper alone cannot prove any transaction lock.

**Port interface:** `OrdinaryPatientRegistrationPort` as a scoped inactive specialization of `NativePatientRegistrationPort`, receiving the exact ordinary `binding`, mandatory `ProductionRegistrationStore` bound to the same concrete request DB connection, existing readiness/settings guards, and CSRF. Reuse existing claim/acknowledged commit/lock/rollback primitives, but record per-instance one-way results in this order: definitely new claim `is True` → definite quiescent Tx A commit `is True` → same exact pending row lock `is True` → same-context ordinary reauthorization. Preserve the conflict return without allowing later write/lock. Require the same `frappe.local.db` concrete adapter, same driver object and unchanged mysqlclient `thread_id()` before/after boundaries and authorizer; verify never on the global proxy identity. Deny interleaving, a second attempt or uncertain prior result; invalidate tracked proof on denial/connection drift/rollback, with normal safe rollback semantics even when proof fails. Keep ordinary `stage_write_and_receipt` and `commit_write` explicitly refused; no endpoint imports or instantiates this port. Historical port behavior unchanged.

- [ ] Red: test valid exact ordinary reauth path with expected calls, short-circuit invalid binding and operation; verify refreshed config denies switch/secret/base/session/role/CSRF differences and ACL refusal. Port tests: exact winner sequences, bogus lock/equal operation without proof, conflict/unknown claim or ack, same driver with changed thread ID, adapter switch, authorization error, rollback terminal and ordinary stage/commit denied. Preserve existing U1 tests.
- [ ] Run `PYTHONPATH=frappe-apps/clinic_ui python3 -m pytest -q frappe-apps/clinic_ui/tests/unit/test_patient_registration_gate.py frappe-apps/clinic_ui/tests/unit/test_patient_registration_port.py` and capture meaningful RED before source edits.
- [ ] Implement only the local inactive sequence and gate reuse. Do not create another public status/write surface.
- [ ] Rerun those tests plus authority, dispatch and transaction unit files. Record exact commands, exit/counts and scoped source hashes; independently review before effect/ack wiring.

**Later gate:** A fresh valid System User no-DML lock/profile proof is separate. Before actual ordinary writes, also implement/review the scoped hook/effects witness, generation-bound duplicate acknowledgement, browser recovery capability, and operator-reviewed scope. This plan cannot turn on registration.
