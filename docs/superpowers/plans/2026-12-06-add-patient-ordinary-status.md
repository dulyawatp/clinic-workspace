# Ordinary Reception Registration Status Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans. Steps use checkbox (`- [ ]`) syntax.

**Goal:** Let a still-authorized Reception actor read only their exact dedicated receipt while ordinary writes remain unimplemented.

**Architecture:** Route the existing status endpoint between immutable historical U1 and an opted-in, read-only enrolled REC lane. Reuse native scope and receipt sealing; the ordinary branch has no mutation port.

**Tech Stack:** Existing Clinic UI Python/Frappe application and reviewed MariaDB receipt schema.

**Spec:** `docs/superpowers/specs/2026-12-06-add-patient-ordinary-reception-design.md`

## Global constraints

- No changes to existing API request keys, CSRF transport, browser capabilities, U1 policy, core write service, legacy table, or live sites.
- Config is exactly `clinic_ui_production_patient_registration: {"version":1,"site":"<exact enrolled site>"}`. This slice does not read the write switch or publish write capability.
- `clinic_ui_patient_registration_operation` is the only ordinary store. No fallback, DDL, write port, operation secret, or mutation call.
- Use exact current enrolled REC browser status authorization and native read/generation helper. Never send raw identifiers, generations, or details for missing/pending/unreadable receipts.
- Leave changes unstaged; review and pin before any isolated deployment. Native/browser acceptance and Visit Charges need their later phase plan.

## Review focus

- Wrong actor/SID/epoch/token, selected role, site, method, or header must deny before receipt access.
- U1 must retain legacy path; malformed non-U1 settings or absent schema cannot reinterpret a receipt.
- Write switch off, missing write secret, and absent native Create must not strand authorized status; a changed Patient generation must be indistinguishable from no receipt.
- Ordinary status must not dispatch, append a pending claim, reconcile by deleting/re-keying, or expose native Patient ID.

### Task 1: Read-only enrolled status

**Modify:** `frappe-apps/clinic_ui/clinic_ui/endpoints/patient_registration_gate.py` and `.../endpoints/patient_registration.py`.

**Tests:** `frappe-apps/clinic_ui/tests/unit/test_patient_registration_gate.py`, `test_patient_registration_endpoint.py`; reuse existing receipt and production-read adapter tests for lower-level contracts.

**Interfaces:** In the gate implement `authorize_enrolled_registration_status(gateway, operation_key, csrf_token) -> str` (server-derived actor or deny). Start legitimate requests with `common.begin`, validate exact setting and non-U1 site, existing POST check and standard non-reserved key, `_selected_registration_actor(..., current_actor=True)`, then exact CSRF. Reuse the existing selected session helper; verify it supplies enrollment and the strict session checks. Branch in existing `registration_status(gateway, operation_key, csrf_token=None)`: exact U1 site always uses unmodified historical code; any other site enters the ordinary gate and denies absent/malformed marker. For authorized ordinary status, use the live request-bound `ProductionRegistrationStore`, require canonical `schema_ready()`, and call only `read_status_receipt(site=gateway.site, actor=actor, operation_key=operation_key)`. Reuse `read_receipt_reference` for exact `RegistrationReceipt` saved creation and current native proof. Respond through `_respond`; `{"status":"status_only"}` for unavailable receipt/reference and `{"status":"committed","workspace_patient_id":ref}` for a valid receipt, matching the existing wire shape. Unsupported setup/authorization denies. Do not introduce a mutable alternate port.

- [ ] Red: add targeted tests proving valid status resolves with no secret/write switch/Create, and exact store scope and sealed-only DTO. Test missing/pending/invalid or stale/unreadable reference same result; no legacy store or mutation methods. Reject wrong site/role/session/epoch/method/key/CSRF and malformed marker before ledger access. Prove clean deny when dedicated schema fails; keep U1 legacy branch compatibility including presence of misplaced ordinary marker.
- [ ] Run focused tests from root with `PYTHONPATH=frappe-apps/clinic_ui python3 -m pytest -q frappe-apps/clinic_ui/tests/unit/test_patient_registration_gate.py frappe-apps/clinic_ui/tests/unit/test_patient_registration_endpoint.py`. Inspect failing cases; no fixture or privilege workaround.
- [ ] Implement the one read-only branch and gate; match existing `status` result helper output rather than adding a new public contract.
- [ ] Rerun above plus `test_patient_registration_receipt.py`, `test_patient_registration_store.py`, `test_patient_registration_service.py`, `test_production_read_adapter.py` in the same unit directory. Keep exact commands, exits and test counts. Independent review verifies isolated scope and no write path. No runtime or site change in Task 1.
