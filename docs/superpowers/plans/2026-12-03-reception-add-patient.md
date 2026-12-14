# Reception Add Patient Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Authorized staff add a Patient from `/clinic/patients/new` with server duplicate review, one payload-bound native write, and a result shown only after a complete re-read.

**Architecture:** Extend the native create contract narrowly (`core/patient_write.py` → `endpoints/patients_write.py` → `runtime/frappe_gateway.py`) only after review. Enrolled-live currently publishes no `write.patient.create`; propose a strict POST/CSRF create-only REC gate with native create/read checks, without changing shared legacy DOC/NUR create/edit policy or grants. Receipt uses exact native identity server-side; route/post-save handoff uses the existing sealed workspace ref.

**Tech Stack:** Python `unittest` in `frappe-apps/clinic_ui` (Frappe bench); React/TypeScript and Vitest in `app/`.

**Spec:** `docs/superpowers/specs/2026-12-03-reception-add-patient-design.md`. Executors read both.

## Global Constraints

- Local implementation is allowed only in the isolated worktree and only through the gates below. Each gate must be approved in writing before its task starts. Rollout is a separate authorization.
- No further UAT DDL, schema, deployment, grant/permission change, standalone Contact, second fixture or invoice work is authorized by the installed index pair. UAT index migration is complete; its actual-index evidence does not close P9 permission-filtered caller-plan verification or authorize feature rollout. U1 remains separately gated and comes last.
- Do not touch production code paths, tests, or the patient write ledger beyond what a task names.
- No commits until the parent approves the reviewed diff.
- Required on create: `first_name`, `sex` (native), and `mobile` (Clinic create policy). Optional on top of that: `last_name`, `dob`, `email`, `custom_nickname`. Email and nickname never replace mobile.
- Phone: Thai national numbers normalizing to 9–10 digits; formatted equivalents only when they normalize to the same digits; no country-code guessing, no `+66` handling.
- No patient identity in URLs, `history.state`, `localStorage`, `sessionStorage`, logs, fixtures.
- **Contact behavior (spec §4.5 D24–D29):** ordinary approved flow creates exactly one native Contact linked to the new Patient, through Marley `set_contact` only. The upstream Contact insert/save uses `ignore_permissions=True`; it is not checked against Contact permissions. Clinic adds no bypass, direct Contact API, Contact grant or new CRUD grant. Patient write requires Clinic role/CSRF and ordinary native Patient permission.
- **UAT-only Customer exception (spec D30–D34):** one controlled, separately authorized UAT run may create exactly one new native Customer linked to the single synthetic Patient, through the native Patient controller only. This is not ordinary create/update behavior or a production exemption. No other Customer is created/reused/mutated; no Clinic Customer write/bypass/grant.
- **UAT approval (U1):** exactly one synthetic Patient, one native Customer, and one distinct native Contact with exactly two Dynamic Links (one Patient, one Customer; no others). Read-only UAT prerequisites first, then separate explicit approval for exact candidate and any required UAT migration/deployment, then separate controlled UAT go. Do not provision a disposable site.
- No extra Address, secondary Contact, User/website user, invite, message leakage, fee, invoice or financial movement. No further role/grant or permission changes beyond the already approved single UAT-only Patient `Custom DocPerm` Create flag; no appointment, photo/consent, mandatory change, repo default, or production change.
- Incompatible existing `custom_nickname` metadata is a no-go.
- Canonical profile route shape unchanged; its live `id` is the existing sealed `workspace_patient_id`, never raw native docname.
- Five modified invoice files stay untouched.
- Schema mismatch fails closed. No extra feature flag by default.

## Review Focus

Each line names the test that pins it.

1. **Unknown or extra create keys are refused**, and mobile is validated. `CreateValidationTests.test_unknown_and_privileged_fields_are_refused` (`tests/unit/test_patient_write.py:62`), extended by `test_mobile_accepts_formatted_thai_equivalents` and `test_mobile_refuses_unsupported_formats` (Task 1).
2. **Operation key is valid, stable per payload, and never a fresh UUID per click.** `test_registration_requires_valid_operation_key` (Task 1), `test_operation_key_is_stable_for_unchanged_payload` (Task 5, `patient-create-page.test.tsx`).
3. **Success only after a complete re-read, exact Contact/Customer shape, and sanitized messages.** `CreateEndpointTests.test_created_result_returns_the_native_docname` (`tests/unit/test_endpoints_patient_write.py:82`), `test_missing_post_commit_detail_is_uncertain_without_a_latch` (:261), plus local test-double checks for distinct Contact count, both link shapes and `_success` sanitation.
4. **Live Reception never persists patient data.** `test_live_reception_never_persists_patient_data` (Task 5, `patient-create-page.test.tsx`).
5. **Duplicate evidence is masked and scoped to the actor.** `test_duplicate_review_returns_masked_candidates_only` (Task 3, `tests/unit/test_endpoints_patient_write.py`).

## Preflight (gates each task; no code change)

- [ ] **P1 — Installed Patient metadata (read-only, approved UAT).** Confirm Section 3.1 of the spec. Gate: Tasks 1–2.
- [ ] **P2 — Baseline.** Base is `694a49c` (published merged base, `origin/sit-integration`), and this worktree is `feat/reception-add-patient` at `694a49c`. Check `git rev-parse --short HEAD` = `694a49c` before any task. Check direct dependencies of `PatientCreatePage.tsx`, `PatientDirectoryPage.tsx`, `ReceptionHomePage.tsx`, `patients_write.py`. Gate: all tasks. Remote merge gates stay in place. This is not release authorization.
- [ ] **P3 — Schema/candidate preflight.** Local unit/test-double verification first. Then read-only UAT prerequisite check of exact installed candidate, schema and indexes. Current evidence: candidate not deployed; nickname and ledger schema absent; mobile/email indexes installed. No UAT write on current build. No further migration or candidate deployment is authorized by this preflight.
- [ ] **P4 — Local native behavior and isolation tests.** Do not provision a disposable site. Unit/test doubles cover Contact-only shape (one distinct Contact, one Patient link) and Customer-present UAT shape (one distinct Contact, exactly two links: Patient + Customer), rollback, duplicate request, native identity and no-extra-effects. One UAT record cannot prove injected rollback; no fault injection in shared UAT by default.
- [ ] **P5 — Read-only UAT prerequisite.** Verify `custom_nickname` metadata, installed mobile/email indexes, active `Healthcare Settings.link_customer_to_patient` and active Clinic Customer-link guard. Latest evidence: nickname/ledger schema absent; contact indexes now installed; current setting triggers Customer work. Do not change shared settings. Fail closed until candidate readiness and read-back are reviewed.
- [ ] **P6 — Oracle ruling G1 (dispatch and status; selected design, runtime proof open).** Tx A commits only the exact `(site, actor, create, operation_key)` pending claim with the HMAC digest of canonical `(kind, operation_key, fields)`. Only the definite first winner enters Tx B, which locks that row and atomically commits native Patient + intended Contact + receipt; the one native Customer participates only in the separately authorized UAT case. Ambiguous responses are status-only. Never reclaim, delete, re-key or dispatch again. No site-wide latch. Historical helper references (not runtime proof): `core/patient_write_ledger.py:168–201, 691–814`. Gate Task 4.
- [ ] **P7 — Oracle ruling G2 (selected unpublished receipt/ref contract).** Enrolled-live route identity is sealed `workspace_patient_id` (site/name/creation), as sealed by `directory.py:165–206` / `production_patient_ref.py:46–56`, and verified by view against immutable creation (`patients.py:72–98`). Future receipt stores exact server-side `native_patient_id`, immutable `patient_creation DATETIME(6)` replacing the legacy alias slot, and separately saved `receipt_modified`. Confirmed authorized initial create may display exact native ID and returns existing sealed ref for route/list. Status returns only sealed ref after exact actor/session, native read and creation equality; on rename/name reuse/read loss, no raw ID/ref link and never redispatch. No ciphertext or SQL alias. Contract is selected; runtime implementation/proof remains open.
- [ ] **P8 — Oracle ruling G3 (duplicate acknowledgement; design gate).** Submit-only native Patient check: exact mobile OR email. For each canonical 9/10-digit mobile probe exactly four stored literals, preserving leading 2/3 + 3 + 4 grouping: digits, dashed groups, ASCII-space groups, `(leading) middle-last` with one space. `0812345678` → `0812345678`, `081-234-5678`, `081 234 5678`, `(081) 234-5678`; `+66` and unusual spellings unsupported. Email input is trimmed; blank skips its arm. Query native equality on existing `email` (`utf8mb4_unicode_ci`, case-insensitive behavior advisory pending verification); do not normalize stored column or promise arbitrary legacy coverage. DOB stays optional on registration, but is no longer a duplicate criterion; nickname is not identity. Match arms deduplicate by Patient ID; reason `mobile`, `email` or `both`; at most five masked results from authorized source fields, never raw email in responses/logs. Apply Clinic role/CSRF and ordinary Patient create/read checks, establish row-read permission before cap, preserve permission parity, Owner/Reception scope and paid/unpaid protections. Opaque HMAC acknowledgement binds site, actor, canonical payload and fresh authorized set. Revalidate; stale/changed/empty/unavailable/overflow/timeout never authorizes insert; generic unavailable on stale/overflow/timeout. **Latest read-only UAT G3:** the current synthetic REC has native doctype Patient Create true after the approved single Create-only `Custom DocPerm` for its existing mapped role, but its existing Patient-self User Permission blocks ordinary per-document Create before naming; preserve that restriction. Its fields are readable/unmasked, with no checked Patient permission hooks or Permission Query script. As that caller, native-default ordering plans use unrelated-key `index` scans for both mobile and email; explicitly ordering by the contact field selects `range` on `clinic_patient_mobile_idx` and `ref` on `clinic_patient_email_idx`. This is diagnostic EXPLAIN evidence only, no Patient rows fetched; only default ordering matches current source. Keep G3 open: the ordering correction is local/unwired, and actual caller behavior, permission-filtered list/document/cap/owner parity, cancellation, and collation/coverage remain unproven. No role widening, unreadable-row signals, broad scans or completeness guarantee.
- [ ] **P9 — Index state complete; caller-plan proof unchecked.** Separate full nonunique BTREE indexes `clinic_patient_mobile_idx` and `clinic_patient_email_idx` are installed on existing fields; simple literal plans are `range` and `ref`, respectively. No other schema/deployment change. Latest diagnostic UAT comparison with current synthetic REC: native-default order uses unrelated-key `index` scans for both arms; explicit contact-field ascending order selects the expected mobile `range` and email `ref` indexes. The latter is not current source/runtime proof: source-order correction remains local and unwired. Keep P9 unchecked pending parent verification of plans through the actual corrected caller query and G3 authorization/parity, list/document/cap/owner behavior, Owner/Reception and paid/unpaid protections. Installed indexes alone authorize no further DDL/schema, app deployment, grants or feature rollout.
- **Current UAT authorization constraint (applies to P8/P9 and U1):** The approved UAT-only change added exactly one level-0 native `Custom DocPerm` row for Patient and the existing mapped role `Healthcare Administrator`, with only `create=1` and every other flag zero; native doctype Create now evaluates true for the current synthetic REC. Its existing Patient-self User Permission remains and blocks ordinary per-document Create before naming, so this is not document-level create readiness. Preserve that User Permission; do not alter the current actor, add Patient User Permissions, unrestricted Read/Select, or out-of-scope shares. A separate temporary tester and additive UAT REC mapping were approved in concept, but neither provisioning nor mapping occurred: native `User.on_update` after-commit staff Contact creation/update and the normal User self-share require explicit approval first. Do not claim owner-only scope, receipt runtime proof, app wiring, or clinic readiness. No repo defaults/production changes, site provisioning, or feature rollout is authorized by this finding.

## Task 1: Unwired registration validator (strict new contract)

Parent ruling: this task adds a **new, unwired** function. The current `CREATE_KEYS` (`patient_write.py:40-43`), `validate_create` (`:210-243`) and the `create` endpoint (`patients_write.py:107`) stay **unchanged**. Switching the endpoint to the new function happens only during safe endpoint integration, after gates A2, A7–A10 and G1–G3 pass.

**Files:**
- Modify: `frappe-apps/clinic_ui/clinic_ui/core/patient_write.py` (add `REGISTRATION_CREATE_KEYS` and `validate_registration_create` below `validate_create`; no edit to existing names)
- Test: `frappe-apps/clinic_ui/tests/unit/test_patient_write.py` (class `CreateValidationTests`, line 36)

**Interfaces:**
- Produces: `validate_registration_create(body) -> {"kind": "create", "fields": {first_name, last_name, sex, dob, mobile, email, nickname}, ...}`. `mobile` is normalized to digits and must be 9–10 digits. `first_name`, `sex`, `mobile` are required. `last_name`, `dob`, `email`, `nickname` are optional.
- Requires valid `operation_key` as transport metadata (not a Patient field), using the existing `_operation_key` rules. Server HMAC digest covers canonical `(kind, operation_key, fields)`; the client keeps the key stable while mutable fields are unchanged. The opaque duplicate acknowledgement is excluded.
- Consumes: nothing new. Not called by any endpoint in this task.

- [ ] **Step 1: Write failing tests** (add to `CreateValidationTests`, calling `validate_registration_create`):
  - `test_mobile_accepts_formatted_thai_equivalents`: `"081-234-5678"`, `"081 234 5678"`, `"(081) 234-5678"`, `"0812345678"` each normalize to `"0812345678"`.
  - `test_mobile_refuses_unsupported_formats`: `"+66812345678"`, `"12345"`, `"08123456789012"` raise `WriteInputError`.
  - `test_email_and_nickname_are_optional`: `first_name`, `sex`, `mobile` and no email or nickname validates. `first_name`, `sex`, `email`, `nickname` with **no mobile** is refused, so email never replaces mobile.
  - `test_missing_mobile_is_refused`: `first_name`, `sex` without `mobile` raises `WriteInputError`.
  - `test_registration_requires_valid_operation_key`: absent, malformed, and reserved keys raise `WriteInputError`; a valid key is retained as request metadata but excluded from `fields`.
  - `test_current_validate_create_is_unchanged`: the existing `validate_create` still refuses `mobile` (pins that the endpoint path is untouched).
- [ ] **Step 2: Run, expect FAIL** (`validate_registration_create` not defined): `cd frappe-apps/clinic_ui && PYTHONDONTWRITEBYTECODE=1 python3 -m unittest tests.unit.test_patient_write.CreateValidationTests -q`
- [ ] **Step 3: Implement** `REGISTRATION_CREATE_KEYS` and `validate_registration_create` in `patient_write.py`. Reuse `_operation_key`, `_require_text`, `_optional_text`, `_date_of_birth`. Require a valid `operation_key` as request metadata; omit it from native Patient `fields`. Mobile is digits-after-strip, 9–10 digits. Do not modify `CREATE_KEYS`, `validate_create`, update validation, or any endpoint.
- [ ] **Step 4: Run, expect PASS:** same command, plus `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest tests.unit.test_patient_write -q`

## Task 2: Native Patient fields and scoped nickname Custom Field

**Files:**
- Modify: `frappe-apps/clinic_ui/clinic_ui/runtime/frappe_gateway.py:112-124` (`PATIENT_CREATE_TRIGGER_FIELDS`), `:4321` (`prepare_native_patient_create`), `:4354-4361` (`_require_clean_new_patient`), `:4363` (`insert_native_patient`)
- Create: `frappe-apps/clinic_ui/clinic_ui/patches/v0_0_1_patient_nickname_field.py` (idempotent, one field; fails closed on incompatible metadata, spec D29)
- Modify: `frappe-apps/clinic_ui/clinic_ui/patches.txt` (currently 0 bytes; add this patch and the ledger patch from P3)
- Test: `frappe-apps/clinic_ui/tests/unit/test_endpoints_patient_write.py` (class `CreateEndpointTests`, line 81); `frappe-apps/clinic_ui/tests/unit/test_gateway_adapter.py` (lines 1188, 1564–1572, 1579)

**Interfaces:**
- Consumes: `validate_registration_create` payload from Task 1 (`fields` contains `mobile` and optional `email`). Not wired to the current endpoint until integration gates pass.
- Produces: `prepare_native_patient_create(fields) -> doc` setting `first_name`, `last_name`, `sex`, `dob`, `mobile`, `email`, `custom_nickname`, and `invite_user=0`. Clinic sets no Contact, Customer, Address or User fields.
- Produces: `_require_clean_new_patient(doc, supplied)`: refuses any populated trigger **except** `mobile`/`email` whose values equal the user-supplied ones. Controller-injected defaults stay refused.

- [ ] **Step 1: Write failing tests.**
  - `test_native_doc_sets_mobile_email_dob_and_nickname` (`CreateEndpointTests`): the four fields are set; no Contact, Customer, User, Address or invite field is set by Clinic.
  - `test_supplied_mobile_and_email_pass_the_narrowed_guard` (`test_gateway_adapter.py`): supplied `mobile`/`email` pass; a controller default `email` (line 1579 case) is still refused.
  - `test_customer_address_user_invite_triggers_still_refused` (`test_gateway_adapter.py`): `customer`, `address_line1`, `user_id`, `invite_user` remain refused.
  - `test_target_update_guard_unchanged` (`test_gateway_adapter.py:1188`): existing update target with email/mobile is still unsafe. No change.
- [ ] **Step 2: Run, expect FAIL** (the four-field and narrowed-guard tests fail; the existing guard tests pass unchanged): `cd frappe-apps/clinic_ui && PYTHONDONTWRITEBYTECODE=1 python3 -m unittest tests.unit.test_endpoints_patient_write.CreateEndpointTests tests.unit.test_gateway_adapter -q`
- [ ] **Step 3: Implement.** Narrow `PATIENT_CREATE_TRIGGER_FIELDS` and `_require_clean_new_patient` to the D24 rule. Update the deliberate loop at `test_gateway_adapter.py:1564-1572` to expect refusal for every field **except** supplied `mobile`/`email`. Patch: idempotent; if `custom_nickname` exists and is incompatible (D29), it raises and does not alter the field.
- [ ] **Step 4: Run, expect PASS** (same command). Then the module lane: `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest tests.unit.test_endpoints_patient_write tests.unit.test_gateway_adapter -q`
- [ ] **Step 5: Local test-double proof (gate P4).** Assert Contact-only flow: one distinct Contact, one Patient Dynamic Link. Customer-present UAT model: one distinct Contact with exactly two Dynamic Links (Patient + Customer), not two Contacts; no other links/effects. Unit/test-double rollback covers Patient, Contact, Customer and receipt together.
- [ ] **Step 6: Static boundary scan (no `ignore_permissions` added by Clinic).** Add `test_clinic_adds_no_ignore_permissions_or_direct_contact_write` to `test_gateway_adapter.py`. It scans the Clinic changed modules (`patient_write.py`, `patients_write.py`, `frappe_gateway.py` diff hunks) and asserts no new `ignore_permissions`, no `Contact` insert/save, and no grant or role change. The delegated upstream `ignore_permissions=True` is not Clinic code and must not be claimed as checked.

Note: narrowing the trigger guard is safe before endpoint switching, because the current `validate_create` still refuses `mobile` and `email` (`patient_write.py:40-43`).

## Task 3: Server duplicate review at submit

**Files:**
- Modify: `frappe-apps/clinic_ui/clinic_ui/endpoints/patients_write.py` (`create`, line 107; add duplicate step before `prepare_native_patient_create`)
- Modify: `frappe-apps/clinic_ui/clinic_ui/api/patients.py` (`create`, line 73; forward the opaque acknowledgement)
- Test: `frappe-apps/clinic_ui/tests/unit/test_endpoints_patient_write.py` (class `CreateEndpointTests`)

**Gate:** P8 (Oracle G3), P7 (Oracle G2) and P9 must pass first. This task does not start on the current design alone.

**Interfaces:**
- Produces: bounded native Patient matches from canonical mobile plus exactly the four D10 stored literals OR trimmed nonblank email equality. Blank email skips its query. Merge/deduplicate by native Patient ID; match reason is `mobile`, `email` or `both`. DOB is not a duplicate predicate; nickname is not identity. At most five authorized masked candidates, carrying existing sealed `workspace_patient_id` for Open—not raw native ID.
- Response on candidate match: masked evidence only from authorized source fields plus opaque acknowledgement. Verify native row-read permission before bounds/cap; preserve Owner/Reception scope and paid/unpaid protections. Never return/log raw email. Revalidate acknowledgement against the fresh authorized set; stale, changed, empty, unavailable, overflowed or timed-out evidence cannot authorize insert; stale/overflow/timeout returns generic unavailable. No raw enumeration or unreadable-row signal.
- Mobile exact equality intentionally has limited coverage: only the four D10 literals. Unsupported `+66` or unusual spelling is a limitation, not corruption or a no-match guarantee. Email trim and `utf8mb4_unicode_ci` case-insensitive equality are advisory and must be verified; no stored-column normalization or arbitrary legacy-format promise. No private lookup table or Patient-row rewrite.

- [ ] **Step 1: Write failing tests:**
  - `test_duplicate_review_masks_and_deduplicates_mobile_email_matches`: mobile/email/both matches merge by Patient ID, return reason and masked authorized source evidence only; no raw email/mobile or nickname.
  - `test_blank_email_skips_email_query`: optional blank email performs no email predicate; missing mobile is still invalid at create validation.
  - `test_email_trim_and_native_collation_equality`: verify trimming and observed `utf8mb4_unicode_ci` case-insensitive behavior; do not infer broader legacy coverage.
  - `test_duplicate_ack_must_match_actor_payload_and_fresh_authorized_set`: changed candidate set returns generic unavailable or re-review; never inserts on stale evidence.
  - `test_duplicate_candidates_are_authorized_only`: records the actor cannot read are not returned.
  - `test_acknowledged_empty_unavailable_or_overflow_never_inserts`: no acknowledged insert for any such result.
- [ ] **Step 2: Run, expect FAIL:** `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest tests.unit.test_endpoints_patient_write.CreateEndpointTests -q`
- [ ] **Step 3: Implement** `duplicate_candidates` and `duplicate_challenge`. Use the module's existing keyed-digest pattern (`patient_write.operation_digest`, `patient_write.py:315`). Bounded query, not a full directory scan.
- [ ] **Step 4: Run, expect PASS** (same command). Then `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest tests.unit.test_endpoints_patient_write -q`
- [ ] **Step 5: UAT index and query-plan evidence (parent-owned).** Indexes are now installed: separate full nonunique BTREEs `clinic_patient_mobile_idx` and `clinic_patient_email_idx`; simple literal plans are `range` and `ref`, respectively. No other schema/deploy. G3 still needs actual authorized caller-query plans, row/field permission parity, Owner/Reception and paid/unpaid protections, and email collation/mobile literal verification.

## Task 4: Two-transaction dispatch, exact status, receipt-only recovery

**Gate:** P6 (G1), P7 (G2) design selected; runtime proof remains open. Do not integrate or dispatch until the specified proof passes.

**Files:**
- Modify: `frappe-apps/clinic_ui/clinic_ui/endpoints/patients_write.py` (`create`, 107–153; `_success`, 91–104)
- Modify: `frappe-apps/clinic_ui/clinic_ui/api/patients.py` (add `create_status`)
- Use existing ledger helpers (historical groundwork; runtime wiring must be proven): `frappe-apps/clinic_ui/clinic_ui/core/patient_write_ledger.py:168–201, 691–814`; no schema redesign is planned.
- Test: `frappe-apps/clinic_ui/tests/unit/test_endpoints_patient_write.py`, `frappe-apps/clinic_ui/tests/unit/test_patient_write_ledger.py`
- Replace only in the reviewed atomic change: `CreateEndpointTests.test_the_converted_lane_never_touches_the_operation_fence` (line 120), `test_a_legacy_operation_key_is_accepted_and_ignored` (line 200)

**Interfaces:**
- Produces: status plus existing sealed `workspace_patient_id` when it can be freshly derived; never raw native ID in status. Recheck exact actor/session, Clinic POST/CSRF, ordinary native Patient read permission and exact immutable `patient_creation`. If rename/name reuse/read loss prevents equality, return no ref/link and never redispatch. Receipt stores server-side `native_patient_id`, immutable `patient_creation DATETIME(6)` (legacy alias slot replacement), and separate `receipt_modified`; no ciphertext or SQL alias. Schema/creation implementation follows selected contract but remains unpublished.

- [ ] **Step 1: Write failing tests**
  - `test_tx_a_commits_only_the_pending_claim`: Tx A writes one `pending` row with the existing HMAC digest over canonical `(kind, operation_key, fields)`, then commits. No Patient, Contact or receipt is written.
  - `test_only_definite_first_winner_enters_tx_b`: a duplicate or ambiguous claim never reaches the Patient insert.
  - `test_tx_b_commits_patient_contact_and_receipt_together`: in ordinary create, forced failure leaves zero Patient, Contact and receipt rows; success has one Contact with one Patient link.
  - `test_customer_present_uat_shape_is_atomic`: authorized test-double scenario only; failure leaves zero Patient, Contact, Customer and receipt; success has one Customer and one distinct Contact with exactly Patient + Customer links.
  - `test_success_and_reconciliation_strip_native_message_channels`: linked-party identities and Customer-name alert never leak. Exact native Patient ID is shown only on authorized initial save; routes use sealed ref and status exposes sealed ref only.
  - `test_tx_b_rechecks_authority_settings_and_duplicates`: changed duplicate evidence or settings refuse before insert; shared UAT settings are never changed.
  - `test_ambiguous_commit_is_status_only`: a lost commit response triggers only `create_status`. No second claim, insert or new key.
  - `test_missing_or_unknown_status_never_retries`: `pending`, `not_found` and unknown never re-run the write.
  - `test_same_key_different_digest_is_conflict`: writes nothing.
  - `test_status_is_scoped_to_actor`: a different actor receives `not_found`.
  - `test_status_ref_requires_exact_creation_and_native_read`: rename/name reuse/read loss yields no workspace ref or identity link; status never exposes native ID or redispatches.
  - `test_tx_b_relocks_user_roles_and_proves_fresh_native_permissions`: prove after DB commit cache clear that fresh User/Has Role inputs are reflected in native permission checks; no `set_user`.
  - `test_before_insert_hooks_and_defaults_run_as_expected_in_tx_b`: prove behavior when `prepare_native_patient_create` and native insert each invoke `before_insert`.
- [ ] **Step 2: Run, expect FAIL:** `cd frappe-apps/clinic_ui && PYTHONDONTWRITEBYTECODE=1 python3 -m unittest tests.unit.test_endpoints_patient_write tests.unit.test_patient_write_ledger -q`
  - [ ] **Step 3: Implement** Tx A and Tx B in `create` using existing helpers. Gate the whole path on `verify_schema` (P3); on failure, return the existing fail-closed response. In Tx B, clear/re-read authorization inputs by locking User/Has Role and prove native permission evaluation reflects fresh inputs; DB `commit` clears value cache only, not actor/role/permission caches. Never call `set_user`. Prove expected hook/default behavior because both `prepare_native_patient_create` and native insert invoke `before_insert`. Add `create_status` with exact actor/session, native read and `patient_creation` equality checks. No site latch, no reclaim, no deletion. Runtime proof is required; these docs do not guarantee it.
- [ ] **Step 4: Run, expect PASS** (same command), then the full backend lane: `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest tests.unit.test_patient_write tests.unit.test_endpoints_patient_write tests.unit.test_patient_write_ledger -q`

## Task 5: Create page — stable operation key, live no-persistence, post-save state

**Files:**
- Modify: `app/src/features/patients/PatientCreatePage.tsx` (`LiveCreateForm` 102–120; `CreateForm.confirm` 307; `saveNativePatient` call 342–350)
- Create: `app/src/features/patients/post-save-state.ts` (in-memory store keyed by actor and session; cleared on logout)
- Test: `app/src/features/patients/patient-create-page.test.tsx`, new `app/src/features/patients/patient-post-save.test.tsx`

**Interfaces:**
- Produces: `setPostSaveState(actorId, workspacePatientId)`, `takePostSaveState(actorId) -> string | null` (read-once), `clearPostSaveState()`. Never written to URL or storage.
- Consumes: `saveNativePatient` (`app/src/transport/native/patient-write.ts`).

- [ ] **Step 1: Write failing tests:**
  - `test_operation_key_is_stable_for_unchanged_payload` (`patient-create-page.test.tsx`): repeated submit of the same payload sends one key; editing a field sends a new key.
  - `test_live_reception_never_persists_patient_data` (`patient-create-page.test.tsx`): with `session.mode === "live"`, `localStorage.setItem` and `sessionStorage.setItem` are never called with patient fields; the draft path (`patient-create.ts:229-255`) is not reached.
  - `test_post_save_state_is_memory_only` (`patient-post-save.test.tsx`): after set, no URL or storage contains the ID; `takePostSaveState` returns it once and then `null`.
- [ ] **Step 2: Run, expect FAIL:** `pnpm --dir app exec vitest run src/features/patients/patient-create-page.test.tsx src/features/patients/patient-post-save.test.tsx`
- [ ] **Step 3: Implement** the key cache (regenerated only when a field changes), live path bypassing draft storage, and memory store. On confirmed authorized create, show exact native Patient ID to that creator and hand off existing sealed workspace ref in memory; navigate to `ROUTES.patients`. Keep `ROUTES.patient(workspace_patient_id)` shape unchanged; never put raw native ID in a new URL.
- [ ] **Step 4: Run, expect PASS** (same command).

## Task 6: Patients list — Add button, highlight, authorized reveal

**Files:**
- Modify: `app/src/features/patients/PatientDirectoryPage.tsx` (`Register` button at 401–407; render in empty and populated live states behind reviewed create-only live gate; match/highlight by sealed workspace ref; notice)
- Test: `app/src/features/patients/directory.test.tsx`, `app/src/features/patients/live-directory.test.tsx`

**Interfaces:**
- Consumes: `takePostSaveState` (Task 5); existing authorized view read `clinic_ui.api.patients.view` (`api/patients.py:63`).

- [ ] **Step 1: Write failing tests:**
  - `test_add_patient_button_renders_in_empty_and_populated_live_states` (`directory.test.tsx`): button labelled `Add patient` (Thai: เพิ่มผู้ป่วย) is present in both states when the capability is enabled and absent when it is not.
  - `test_saved_row_is_highlighted_only_after_directory_readback` (`live-directory.test.tsx`): highlight appears only when the saved ID is in the loaded page.
  - `test_saved_row_outside_page_offers_explicit_reveal` (`live-directory.test.tsx`): when the ID is absent, the notice shows and the `Show saved patient` action calls `view`; no auto-open.
- [ ] **Step 2: Run, expect FAIL:** `pnpm --dir app exec vitest run src/features/patients/directory.test.tsx src/features/patients/live-directory.test.tsx`
- [ ] **Step 3: Implement** the button, highlight and reveal. The highlight and ID render after the directory query confirms the row.
- [ ] **Step 4: Run, expect PASS** (same command).

## Task 7: Reception — link to the canonical page

**Files:**
- Modify: `app/src/features/reception/ReceptionHomePage.tsx` (replace inline `<PatientRegistration key={authGeneration} />` at 130 and 225 with a link to `ROUTES.patientNew`)
- Test: `app/src/features/reception/PatientRegistration.test.tsx` (rewrite to assert the link and that no `/api/write/patient-create` call remains on the live path)

- [ ] **Step 1: Write failing test** `test_reception_add_patient_links_to_canonical_route`: the tile links to `/clinic/patients/new` and makes no write request.
- [ ] **Step 2: Run, expect FAIL:** `pnpm --dir app exec vitest run src/features/reception/PatientRegistration.test.tsx`
- [ ] **Step 3: Implement** the link. Keep `PatientRegistration.tsx` out of the live path; do not delete it in this change.
- [ ] **Step 4: Run, expect PASS** (same command).

## Task 8: Accessibility, copy, closing verification

**Files:** `app/src/features/patients/PatientCreatePage.tsx`, `app/src/features/patients/PatientDirectoryPage.tsx` (labels, focus, live region)

- [ ] **Step 1: Write failing tests:** first invalid field receives focus (`patient-create-page.test.tsx`); status announces through `role="status"`; Thai and English labels present for `Add patient`, `Patient added`, `Patient added — not in the current results`, `Show saved patient`.
- [ ] **Step 2: Run, expect FAIL** and **Step 3: implement**, **Step 4: run, expect PASS:** `pnpm --dir app exec vitest run src/features/patients src/features/reception`
- [ ] **Step 5: Diff hygiene and scope:** `git diff --check`; confirm the five invoice files are unchanged (`git diff --name-only`); report results. The full suite runs once after parent approval.

## UAT acceptance: one synthetic registration (U1; passed 2026-12-04)

The original synthetic REC's Patient-self User Permission remained unchanged. A distinct UAT-only REC tester with native Create and owner-only Read was separately approved and provisioned. Read-only preflight verified the actual tester's bounded mobile/email index plans, no authorized matches for the exact payload, and installed schema. Positive native owner-scoped list/document reads were required during Tx B and verified again after commit. This does not claim positive verification against every foreign-row or field-mask case on UAT.

On image `7a3cd26faa26`, the dedicated tester submitted `UAT Registration Dec04` once through Clinic. The first response returned HTTP 200, showed the exact authorized Patient ID on the Patients list, and kept it out of the URL. Key-only status returned only the matching sealed ref. A fresh transaction verified exactly one Patient, one Customer, one distinct Contact linked to both, the expected phone and email child rows, and no changes to existing or protected records in the verified cohorts. Site configuration was restored byte-for-byte, and the authenticated registration capability returned `read_only` after worker cache expiry. No second fixture, injected rollback, general rollout, or six-role sign-off.

Approval of the Contact design exception alone does not start this acceptance.

- Read-only preflight confirms exact candidate/build, required metadata/schema/indexes, Customer setting and Clinic Customer guard; no further migration, deployment, setting/permission change or write during preflight.
- After separate explicit approvals, exactly one synthetic Patient through the approved UI; native controller creates one Customer and one distinct Contact. Contact has exactly two Dynamic Links: one to Patient and one to Customer, no others. No standalone Contact/Customer, second fixture or retry after missing/unknown status.
- Authorized read-back only: exact native Patient display ID appears only on the successful authorized initial save; route, row matching and Open use the existing sealed workspace ref. Status returns sealed ref only after exact actor/session, native-read and immutable-creation checks; on rename/name reuse/read loss, no ref/link and never redispatch. Verify one Patient, one Customer, one distinct Contact, two expected Contact links, values, unchanged shared settings and no extra records.
- `_success` sanitation applies to initial save and status/reconciliation; strip native message channels and linked-party identities, including Customer-name alert. Never return Customer/Contact IDs or alert text.
- Local tests/test doubles prove rollback, duplicate/replay behavior, identity and no-extra-effects. A single UAT record proves only observed counts, links, values and unchanged settings; it does not prove injected rollback. Do not fault-inject in shared UAT by default. On mismatch, stop and report; do not repair or delete. No production exemption or rollout is implied.

## Stop conditions

- Any preflight P1–P5 or P9 fails: stop and keep creation off.
- `verify_schema` mismatch: stop, the write path stays fail closed.
- A change to standard Patient permissions or mandatory settings is needed: stop and ask.
- Local or UAT evidence shows any unexpected distinct Contact/Customer count, Dynamic Link, child value, Address, User, invite, message leakage, fee, invoice or financial movement → stop.
- A local test shows update behavior changing from the existing target guard (D28) → stop; that is not accepted.
- `custom_nickname` exists with incompatible metadata (D29) → no-go; no repair.
- P6, P7 or P8 not approved → Task 4, Task 3 or Tasks 3–5 do not start. P9 not ready → no Task 3 duplicate-query integration; installed indexes do not authorize further ALTER/DDL.
- Any Clinic code path that inserts or saves a Contact directly, or uses `ignore_permissions` to create one → stop.
- `validate_registration_create` wired into the endpoint before gates A2, A7–A10 and G1–G3 pass → stop (parent ruling).
- Any claim that the delegated upstream Contact write checks Contact permissions → stop; the pinned behaviour is `ignore_permissions=True`.
