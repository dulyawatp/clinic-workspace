# Ordinary Reception Create Binding Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans. Steps use checkbox (`- [ ]`) syntax.

**Goal:** Derive an inert, preclaim ordinary Reception operation binding from exact enrollment, configuration, and native session evidence.

**Architecture:** Add a binder beside, not inside, the U1 write gate. This binder is not callable from an existing whitelisted route or bootstrap and takes no Tx B locks. A later plan supplies the native ACL predicate, locked-operation proof and dispatch.

**Tech Stack:** Existing Clinic UI Python gate and Clinic/Frappe session adapter.

**Spec:** `docs/superpowers/specs/2026-12-06-add-patient-ordinary-reception-design.md`

## Global constraints

- No endpoint, capability, legacy route, current status behavior, store, Tx B, frontend or live settings changes. Ordinary create is unreachable even with valid settings.
- Exact ordinary single-clinic marker `clinic_ui_production_patient_registration`, separate literal `True` write switch `clinic_ui_production_patient_registration_write_enabled`, and separate `clinic_ui_production_patient_registration_operation_secret` (exactly 64 lowercase hex digits, decoded to 32 bytes). No secret fallback or U1 interpretation.
- Ordinary binder's `RegistrationContext.owner_only` is `False`. Existing U1 authorization and exact key/receipt behavior stay unchanged. No Git mutation or unrelated filesystem edits.

## Review focus

- Never treat an existing current role cache as permission to bypass the direct native role and strict session checks.
- Reject an ambiguous REC mapping, including a Reader role also nominated as the create role, rather than selecting by ordering.
- Do not log or expose bindings, secrets, operation digests, or native identities.
- Source and test evidence are preclaim only: no claim, adapter authorization, native insert, or session/permission race guarantee.

### Task 1: Inactive preclaim binder

**Modify:** `frappe-apps/clinic_ui/clinic_ui/endpoints/patient_registration_gate.py`.

**Tests:** `frappe-apps/clinic_ui/tests/unit/test_patient_registration_gate.py` and `test_patient_registration_endpoint.py` (second only if a focused ordinary-create-unreachable assertion is needed).

**Interface:** `bind_enrolled_registration_create(gateway, body, csrf_token) -> OrdinaryRegistrationBinding`. Return a frozen, `repr=False` binding with `context: RegistrationContext`, `operation: RegistrationOperation`, `create_role: str`. Reuse the exact ordinary status marker test without changing status semantics; deny U1. Use existing `common.begin`, actual POST, strict selected REC with native SID/epoch via `_selected_registration_actor(gateway, current_actor=False)`, and exact gateway CSRF. Require the current role set contains `Clinic Reception Patient Reader` and intersects the configured REC names in exactly one role, different from Reader. Use the existing role-map parser. Require valid canonical registration create body and its non-reserved key (`clinic-ui-` prefix refused), derive digest using existing `operation_digest` with the *new* decoded secret, bind the authenticated actor/site/SID and `kind="create"`. This is candidate identification, not mutation authority: do not acquire current-actor User/Has Role locks here, invoke a port, or wire it into `register()`, status, or bootstrap.

- [ ] Red: prove valid binding without U1 settings; verify opaque repr, exact key/digest/actor/role, no authority locks; reject wrong or ambiguous REC and Reader missing; strict marker, flag and secret mutations; CSRF, method, invalid/reserved payload key. Assert existing endpoint still denies an ordinary create even with new marker, switch and secret.
- [ ] Run from root: `PYTHONPATH=frappe-apps/clinic_ui python3 -m pytest -q frappe-apps/clinic_ui/tests/unit/test_patient_registration_gate.py frappe-apps/clinic_ui/tests/unit/test_patient_registration_endpoint.py`. Inspect RED failure for missing binder/behavior before production edits.
- [ ] Implement only the binder and shared read-only exact marker predicate.
- [ ] Rerun those files plus `test_patient_registration_service.py` and `test_production_read_adapter.py` from the same directory. Record exact command, exit, counts and scope; independent diff review before considering any next stage.

**Activation is not part of this plan.** The next plan must keep mutations off until Tx B has a definite pending-claim lock on the exact connection, current User/Has Role, role/cache parity, supported native permissions and effect profile, plus a separately reviewed run on the pinned synthetic site. A current-role predicate alone is not a session-revocation or absent-row locking guarantee.
