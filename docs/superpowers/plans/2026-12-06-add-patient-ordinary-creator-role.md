# Ordinary Reception Creator Role Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans. Steps use checkbox (`- [ ]`) syntax.

**Goal:** Ensure the inactive ordinary Add Patient source never equates workspace access with authority to create native Patient records.

**Architecture:** Share fixed Reader and Creator role names in a pure registration module. Preserve current REC selection and the previously reviewed ACL shape, but bind Create to the distinct, explicitly assigned Creator role; require both supplemental grants and count every effective role.

**Tech Stack:** Existing Clinic UI Python gate, Frappe authority adapter, unit tests.

**Spec:** `docs/superpowers/specs/2026-12-06-add-patient-ordinary-reception-design.md`

## Global constraints

- Exact native roles: `Clinic Reception Patient Creator`, `Clinic Reception Patient Reader`. Keep base role `Healthcare Administrator` in intended REC workspace mapping. Do not change or provision any role, user, site data, map, gate, or setting in this local source slice.
- No U1, status contract, UI, bootstrap, operation dispatch, or endpoint hookup. Both ordinary helpers remain inactive; no Git mutations or UAT writes.
- Preserve every effective role in ACL parity, including REC base and the complete `All`, `Guest`, `Desk User` set. Do not filter out conflicting base or standard grants.

## Review focus

- Positive REC selection alone cannot create a candidate or replace a separately held Creator role.
- Neither supplemental role is a valid REC mapping. Unsupported or multiple held REC-base matches fail rather than choosing by order.
- Stale cached Creator cannot rescue absence from direct roles. Extra applicable rights in base or automatic roles fail locked, fresh and cached parity, including when just one of those sources differs.

### Task 1: Separate workspace selection and Creator permission

**Files:** add `frappe-apps/clinic_ui/clinic_ui/core/patient_registration_roles.py` (only `ORDINARY_RECEPTION_CREATOR_ROLE` and `ORDINARY_RECEPTION_READER_ROLE`). Change existing ordinary paths only in `endpoints/patient_registration_gate.py` and `runtime/patient_registration_authority.py`; test at `frappe-apps/clinic_ui/tests/unit/test_patient_registration_gate.py`, `test_patient_registration_authority.py`.

**Interfaces:** The existing binder still returns `OrdinaryRegistrationBinding`, now with `create_role=ORDINARY_RECEPTION_CREATOR_ROLE`. Require one distinct held REC base mapping and both supplementary roles in strict server-derived roles; reject supplemental mapping. The existing `ordinary_patient_acl_current(... create_role=...)` rejects any role other than fixed Creator, requires both fixed roles in locked direct roles and repeats exact effective profile. It keeps the full-role comparison and its cache cleanup, lock order, existing unsupported states and row limits.

- [ ] Red: base + Reader + Creator succeeds (base is not the creator). Missing Creator, missing Reader, no REC base, supplemental REC map and ambiguous base reject. ACL tests: stale positive Creator after direct role removal, extra grant from the base or `Desk User`, rejection of substituting base as Creator. Preserve exact two rows and no active caller.
- [ ] Run `PYTHONPATH=frappe-apps/clinic_ui python3 -m pytest -q frappe-apps/clinic_ui/tests/unit/test_patient_registration_gate.py frappe-apps/clinic_ui/tests/unit/test_patient_registration_authority.py` and record RED before code.
- [ ] Implement exact role separation using the shared constants and preserving U1, status and all prior cache checks. Do not add new configuration or a grant installer.
- [ ] Rerun the two files above plus `test_patient_registration_endpoint.py` and `test_production_read_adapter.py`; report exact command, statuses, counts, hashes and no active caller. Independent scoped review before the next plan.

**UAT remains separate.** A fresh, intentionally scoped disposable profile must prove direct persisted System User state, base + Reader control denies native Create, three-role ordinary actor is granted only the intended applicable Patient rows, and bound native effects on that System User. If the fresh site's base or automatic roles grant anything extra, stop for a policy decision. Never adjust those shared roles to make this proof pass.
