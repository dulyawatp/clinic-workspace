# Ordinary Add Patient Native Effect Profile Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans. Steps use checkbox (`- [ ]`) syntax.

**Goal:** Add an exact, fail-closed ordinary effect-profile check that does not rely on U1's fixture-specific Call Log suffix veto.

**Architecture:** Reuse read-only settings/automation checks with a source and effective-hook fingerprint from the already-reviewed Phase 1 proof. This does not enable writes, prove browser authorization or replace the exact Patient/Customer/Contact receipt readback in the port.

**Tech Stack:** Existing Frappe/Python native adapter and Python standard library, no new dependency.

**Spec:** `docs/superpowers/specs/2026-12-06-add-patient-ordinary-reception-design.md:17–32`.

## Global constraints

- Source only. Do not change the U1 settings guard (including suffix veto), dispatch, config defaults, site state, dependency pins, or Git. Do not add a new configurable allowlist and do not use the U1 site-provided hook digest as authority for the new profile.
- Pin the exact reviewed effective hook graph and the real sources of its callable chain and Patient/Customer/Contact controller MRO, including the actual Call Log normalizer source/identity. Compare graph before resolving functions. Reuse exact Phase 1 evidence, trim only host/app-root path prefixes, and refuse if the pinned layout/function identity or settings do not match; do not pin arbitrary caller input or silently relax an unverifiable fallback.
- Native units are limited to changed behavior; no runtime or integration check until the one settled UAT session. Profile attestation is separate from native fixture side-effect approval, bound actor permissions, exact store and receipt, and native lock/callback proof.

### Task 1: Exact ordinary effect-profile guard

**Files:** `frappe-apps/clinic_ui/clinic_ui/runtime/patient_registration_safety.py`, `frappe-apps/clinic_ui/tests/unit/test_patient_registration_safety.py` (only ordinary additions; extract a private helper only if U1 semantics and ordering remain exact).

- [ ] Use the pinned prior native Phase 1 private runtime manifest's **automation** section (controller class/MRO records, applicable `*`/Patient/Customer/Contact events, resolved hook source paths + SHA-256, Call Log `strip_number` file hash) and the reviewed runner's `automation_manifest` implementation as an anchor. Derive one canonical composite digest from that exact evidence, excluding machine-specific path prefixes and preserving relative code paths/class ordering and event order. Graph pin precedes resolution. Do not expose raw artifacts, DB details, secrets, data, or absolute paths in code.
- [ ] Implement `ordinary_registration_settings_safe(gateway, fields) -> bool`: literal approved healthcare/contact safety (link Customer, no fees/message, no Google sync defaults, no effective scoped Workflow/Assignment Rule/Notification/Server Script), strict non-test/non-install MariaDB profile, exact installed fingerprint. Reuse existing checks, verify validated mobile shape, don't query Call Log by suffix here. All disagreements and exceptions refuse. Keep existing U1 `registration_settings_safe` unchanged. If the evidence shape cannot exactly represent callable/controller behavior, leave guard refusing rather than inventing a substitute and report the mismatch.
- [ ] RED/GREEN only new `-k ordinary_effect_profile` unit cases: exact synthetic manifest profile accepts without suffix lookup; graph mismatch short-circuits before resolution; loaded hook/controller/normalizer or safety-setting drift denies. Confirm default-off/no ordinary runtime caller by source inspection; log exact commands/counts/hashes. No new live probe.

### Task 2: Stage exact ordinary effects through the existing native transaction fence

**Files:** `runtime/patient_registration_port.py`, `runtime/patient_registration_effects.py`, `runtime/frappe_gateway.py` and only focused matching unit tests. Endpoint/capability and deployment remain out of scope here. Ordinary port is created only by trusted server code in a later task.

- [ ] Stage only from `duplicates_checked`, on the same operation, context, adapter, driver/thread, attempt owner and dedicated store. Recompute the canonical payload's exact operation digest/key before prepare; fail on changed values or gates. Recheck the reviewed ordinary effect-profile guard immediately before native preparation/insert and before staging the receipt. Do not bypass native `doc.insert()` permissions or native hooks. Treat unexpected result, shape and connection failures as unverified; dispatcher performs rollback/status.
- [ ] Use the existing native effect verifier (exact new linked Customer, one fresh Contact, expected phone and optional email and only two allowed links; no Customer CRUD permission) and exact id/generation receipt. For ordinary insert/readback use uncached dict name filters and exact returned names; preserve U1 defaults and legacy witness unchanged. Do not reuse U1's fixed business-record sentinels or table census as a production assumption. No permission expansion, compensating delete, or client-provided identifiers.
- [ ] Permit one final `commit_registration_write` only from an exactly verified `staged` phase under the same boundary; retain existing fencing, status-only uncertainty and unsafe rollback semantics. Never dispatch from an expired phase or bypass the port guard.
- [ ] RED/GREEN only `-k ordinary_effect_stage` in affected unit files; test positive stage order and exactly once commit with fakes, refused prior phase, changed payload, denied/mismatched effect/receipt, and connection drift. Rename or update the existing ordinary fake stage description if its callback never reaches stage; only test it when affected. No tests from Task 1 or past combined suites rerun. Real exact lock, callback, effects and email-present evidence all belong to the single later UAT session.

### Task 3: Connect the existing live routes and capability, default off

**Files:** `endpoints/patient_registration_gate.py`, `endpoints/patient_registration.py`, `endpoints/session.py` and their relevant scoped unit files. No product UI change, no deployment. The port/effects/profile implementation is a dependency, not a writable scope.

- [ ] Add an ordinary read-only configuration/capability predicate: exact enrolled non-U1 site, literal write switch and dedicated secret, same native actor and valid session, exact fresh direct roles vs framework (no authority locks), one REC base and both fixed supplemental roles, native Create, and dedicated store schema readiness at the caller. Bootstrap already established the selected REC role, so use that result; do not require an extra authenticated routing round trip at bootstrap. Wire only the established `write.patient.register` capability. No status, synthetic `write.patient.create`, broad grants, or ordinary readiness from U1 keys.
- [ ] Route ordinary POST on non-U1 sites only to the existing binder (strict selected REC, CSRF and bound payload); after binding check dedicated `ProductionRegistrationStore.schema_ready` and the reviewed profile, construct `OrdinaryPatientRegistrationPort` with mandatory scoped preflight/settings callbacks and invoke `register_ordinary_patient`. All failures before dispatch deny, uncertain results remain status-only, unsafe cleanup is an error, and no ordinary-to-U1 fallback. Preserve exact U1 POST/status behavior.
- [ ] Ordinary registration Genders requires strict selected REC, native session, same ordinary eligibility and dedicated schema, without Tx B locks. Preserve existing normalized `{value,label}` shape, list cap and U1 Genders; status remains independent of write availability.
- [ ] RED/GREEN only `-k ordinary_registration_route` in the impacted unit files. Cover default-off, no-Creator/selected-role rejection, exact candidate reaches the guarded port, U1 dispatch not touched by ordinary and ordinary Genders/capability correctly wired. Adjust the previous obsolete assertion that an otherwise authorized ordinary request can *never* reach the production port; keep the denied/default-off control distinct. Do not rerun earlier isolated proof or integration cases. No live activation: exact native loaded guard, effective automation/callback proof, scoped fixture approval and the single settled UAT session remain required.
