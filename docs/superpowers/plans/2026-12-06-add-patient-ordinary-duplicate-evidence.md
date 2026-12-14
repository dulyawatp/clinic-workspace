# Ordinary Add Patient Duplicate Evidence Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans. Steps use checkbox (`- [ ]`) syntax.

**Goal:** Bind ordinary duplicate acknowledgement to the exact record generations so re-created Patients do not inherit acknowledgement.

**Architecture:** Add separate ordinary acknowledgement helpers, a generation-aware arm in the existing native scan, and a service helper for masked response/validation. Do not change the active historical U1 calls or expose an ordinary route in this task. Subsequent ordinary dispatch uses the same helper before claim and after Tx B authorization, with a fresh scan each time.

**Tech Stack:** Existing Clinic UI Python registration code; no new dependency.

**Spec:** `docs/superpowers/specs/2026-12-06-add-patient-ordinary-reception-design.md:17–32`.

## Global constraints / review focus

- No runtime, deployment, grants, real-site operations or Git changes. U1 v1 token bytes, three-column query, masking, existing default behavior and routes remain unchanged. No token-driven protocol selection or v1 fallback for ordinary writes.
- Keep current native filtered search, exact document Read, one-second statement timeout, `LIMIT 6`, five per arm and union, and mobile-first masked DTO. Malformed, missing, unreadable, overflow or generation disagreement refuses the whole review; never treat as no match.
- Use existing proof that exact generation lookup is a dict filter `{"name": native_id}`, `fields=["name", "creation"]`, `as_dict=True`, `cache=False`, `order_by=None`. Verify returned name and exact captured naive native datetime, including microseconds; no name-only reread/sealing or case-folded ID.

### Task 1: Add ordinary duplicate proof and unit-test only new behavior

**Edit** `core/patient_registration_ack.py`, `runtime/patient_duplicate_review.py`, and `runtime/patient_registration_service.py` under `frappe-apps/clinic_ui/clinic_ui/`, and their same-named unit test files under `frappe-apps/clinic_ui/tests/unit/`.

- [ ] Add focused `ordinary_generation` test cases: v2 token stable when reordered, unavailable/false under stale generation or v1 token; same-name replacement and two-arm generation disagreement refuse at scan; service seals only captured generation and renders masked evidence, with no raw details. Include one v1 golden/signature control only if a shared implementation actually changes.
- [ ] Run RED then GREEN only for those unit cases: `PYTHONPATH=frappe-apps/clinic_ui python3 -m pytest -q frappe-apps/clinic_ui/tests/unit/test_patient_registration_ack.py frappe-apps/clinic_ui/tests/unit/test_patient_duplicate_review.py frappe-apps/clinic_ui/tests/unit/test_patient_registration_service.py -k ordinary_generation`. No prior unrelated suite or live test.
- [ ] Implement `issue_generation_duplicate_ack(secret, site, actor, payload_digest, candidates)` and `validate_generation_duplicate_ack(secret, site, actor, payload_digest, fresh_candidates, token)`: distinct framed HMAC domain, exact sorted unique ID/generation/reason tuples (1–5), ASCII `isoformat(timespec="microseconds")` for naive native datetime only, unchanged 64-lowercase-hex opaque format, constant-time compare. Add `review_native_contacts_with_generation(frappe, fields)` and a private ordinary service helper; reuse existing narrow scan/opaque sealing where possible without changing legacy semantics.
- [ ] Record exact command, exit, count, affected paths and hashes. Reviewer inspects the change and evidence, not a duplicate test run. Remaining integration cases go in one actual UAT session on the settled release, not this task.

### Task 2: Bind ordinary duplicate evidence to both sides of Tx A

**Edit** `runtime/patient_registration_service.py`, `runtime/patient_registration_port.py`, and their corresponding unit files only. Use the existing gated ordinary binder from `endpoints/patient_registration_gate.py`. No endpoint hookup; ordinary native stage and commit still refuse.

- [ ] Add `register_ordinary_patient(port, binding, body, *, duplicate_ack=None)`: require the exact valid server binding; current preflight context must be the binding's exact context, and validated normalized body must reproduce its operation. Reuse gender validation, lookup and receipt helpers. Look up the key before scanning; only a definitely new key scans; conflict denies, pending/unknown go status-only, committed replay re-reads its receipt without native ID or another claim.
- [ ] Before claim, use `_ordinary_duplicate_evidence`: a review DTO returns directly, exact `True` continues, anything else rejects. In the ordinary `_DispatchPort` specialization, repeat the query after exact claim lock, current authority and settings. With no acknowledgement, require fresh empty results without building a review response; with one, require exact fresh v2 match. Keep no earlier candidates across Tx A. On late drift/failure the dispatcher cleans up and returns status-only; propagate unsafe rollback. Initial committed result may display the exact authorized native ID once, only after exact receipt validation.
- [ ] Make the ordinary native port run the late evidence callback inside its existing phase, owner, connection and operation checks, advancing only on exact `True`; require a callback to advance. Do not change the U1 service, shared status, effect guard, or stage/commit refusal. No new runtime config.
- [ ] RED/GREEN only `-k ordinary_dispatch` in `test_patient_registration_service.py` and `test_patient_registration_port.py`: stale before claim never claims, stale after lock never stages, replay/conflict/unknown don't scan or dispatch, and late connection/owner drift cannot advance even if evidence callback returns true. Verify a positive path reaches the existing stage boundary with authorized current evidence; tests use fakes, so do not claim actual commit or UAT. Record exact command/exits/path hashes. Do not repeat Task 1's tests.
