# Six-role rollout native UAT matrix — 2026-11-25

## Purpose and evidence rules

This is an execution checklist for the **six-role rollout** (REC, DOC, PHA, CAS, MGR, ADM), not a change to the historical seven-role P0 baseline in [Clinic Functional Requirements v3](../../OpenDesign%20Requirements%20v3/Clinic_Functional_Requirements_v3.md). NUR is not part of this rollout: do not provision, test, or assign it rollout duties. No vitals or aftercare workflow is in scope. For baseline requirements made inapplicable by this rollout, explicitly record N/A below rather than a failed test or a silent omission. Treatment preparation and laboratory work remain within the existing Doctor/Reception design; this matrix does not invent additional duties or grants. This document does not remove or change any code or the global V3 specification.

Read alongside the primary-checkout anchor `docs/assessments/2026-11-25-full-react-uat-18089.md`; its gate evidence belongs to its stated image/candidate. That anchor is untracked in the primary checkout and is therefore not copied into this linked worktree. Re-check source and the installed build before each run.

**Current confirmed state (2026-11-26) — keep these scopes separate and do not merge them:**

**Deployed candidate: `d4507f7` on synthetic `18089`.** The earlier `e4165ea` observations and capture sets below are prior-image evidence, even where their original wording says “current.” The app-only rollout replaced the frontend and backend; served bundle and backend source hashes matched the build. Non-app containers were unchanged. Rollback was validated but not exercised.

- **`[O]` Guarded Playwright MCP, `d4507f7`:** Anonymous redirected to sign-in. REC workspace opened with an empty queue; one patient search was denied without retry. DOC workspace opened with three assigned rows; recurring hours were unavailable. CAS workspace opened; invoice and payment lists were empty. No blocked requests were reported by the guard and no screenshots were captured. These are UI observations, not authorization or business workflow acceptance.
- **`[B]` Not run:** Doctor linked visit or discount preview, clinical writes, posted Cashier invoice review or settlement, and Pharmacy/Owner/Administrator sign-off. The Photos app is not installed, no genuine check-in witness was available, no temporary Doctor permissions were applied, and no distinct qualified Pharmacy/Owner/Administrator actors were verified. The THB company and service catalog are fixture setup only.
- **Independent reconciliation:** The 12 protected-table fingerprints were byte-identical before and after browser UAT, including appointments, patients, encounters, financial records, stock, and email. No business writes, collection, preview, submission, or direct permission probe occurred. Raw evidence remains private.

| Scope | Confirmed | Not established |
|---|---|---|
| Current read-only UAT deployment on loopback `18089`, image `sha256:8fd3347606e636a549f84ff548d3d71b42f395b0c9235ad3619439247c8ae39e`, app revision `e4165ea` | App-only backend/frontend deployment; native-served JavaScript byte-identical to the built asset; non-app target containers unchanged. Parent verified the rollback model, but did **not** exercise live rollback. Read-only browser checks described below; independent read-only full-row fingerprints are byte-equivalent before/after for all five Scheduled Appointments (60 columns each) and five Patients (51 columns each), including after the approved synthetic CAS account setup and browser run. One setup exception: a synthetic CAS System User was created using the sole existing Accounts User mapping, assigned only the direct CAS role; no Role Profile, email queue, or existing account changes. No business writes or other permission/grant changes. No production or other site changed. Parent verified 24 private mode-0600 PNGs in three Playwright MCP role/set subdirectories (`screenshots-e4165ea` basename only), eight captures per set: EN/TH × 1920/1440/834/390 ×1080. Dimensions, PNG headers and hashes were checked. Per explicit user waiver for synthetic-only `18089` evidence, captures are unmasked. | No business workflow write, Doctor draft/handoff, separate API/foreign-record denial, visual quality audit, search screenshots, or sign-off for PHA, MGR/Owner, and ADM. CAS has read-only qualification only and no capture. The 24 browser captures cover only the anonymous sign-in redirect (blank inputs), REC empty queue, and DOC assigned-list/hours states. Browser language assertions passed; no blocked requests were observed in the successful guarded calls. |
| Earlier `18089` candidate `ed68e4d71c5affd98181f4b729e64f61c73ec90c` (image `sha256:158911de86777b4e9bd2a82cb15d64d8ebfd28dd33c41ac0f12553dbe365224d`) | Historical: empty Reception queue (200/no-store, zero rows for clinic date 2026-11-25); five appointments still Scheduled on Nov 30; scoped Reception→Cashier UI denial | Superseded candidate; do not attribute these checks to the current image or infer any positive write workflow |
| Disposable REC check-in proof, candidate `sha256:aaf85f8fddb58f58336b67df16352d0d1db66656c84593a985c9754cdafa7dce` | One approved synthetic check-in with independent readback (see REC section) | Current `18089` acceptance, Doctor handoff, witness/photo evidence, or any other role or count |

A disposable proof establishes the specific tested behavior only; it is not installed-site rollout acceptance and it supports **no** claim about any other record count, role, or workflow.

Use these status labels per individual checklist item:

- `[ ] Not run` — no valid evidence yet.
- `[~] Code/test only` — source or automated test evidence, not installed-site acceptance.
- `[✓] Site verified` — repeatable installed native Frappe/Marley workflow, with authorized synthetic data and the evidence below.
- `[P] Prior image only` — prior-candidate evidence; retest on the candidate under acceptance.
- `[D] Disposable proof only` — one approved synthetic run on a disposable candidate; proves the specific behavior, but is not installed-site rollout acceptance and implies no other counts, roles or workflows.
- `[O] Read-only UI observation` — limited browser/read-only behavior observed on the stated candidate; not workflow sign-off, direct API/foreign-record denial, persistence, or write acceptance.
- `[C] Private capture verified` — a retained capture set was independently checked for the stated file properties. It supports only the captured UI state; it does not imply masking, visual-quality review, API authorization, persistence, or role sign-off.
- `[B] Blocked` — unmet prerequisite; not a product defect or pass.
- `[!] Upstream issue` — observed/reportable issue; retain evidence and stop the affected workflow.

Do not convert missing UAT or missing installed dependencies into claims of missing implementation. Keep fixture/demo evidence, source/tests, prior-image screenshots and installed-site evidence separate. Native Frappe/Marley is the only acceptance target. Do not add guards or widen permissions beyond the implemented native rules to force a pass.

## Run record (complete before testing)

| Field | Record |
|---|---|
| Candidate commit, build/image digest, installed app versions | |
| Site, date/time, tester, reviewer | |
| Synthetic dataset IDs and independent readback method | |
| Approved scope / change approval reference | |
| Effective role(s), user identity, workspace | |
| Browser/version, viewport, locale | |
| Capture set reference (private basename, count, masking/waiver status) | |
| Disposable REC check-in evidence (private; candidate, JSON pair, PNG count) | |
| Status and blocker/issue references | |

### Safety and evidence protocol

1. Obtain explicit site-owner approval for each write scenario, exact actor/role, records and rollback/cleanup. Use fictional patients and synthetic clinical content only. Never use real PHI or fabricate a witness, consent, result, appointment or stock balance. Keep the five existing `18089` appointments unchanged.
2. Confirm installed native app/doctype, existing ordinary actor authorization and eligible scenario before opening write UI. The active REC check-in is a native Marley write using existing authorization; **no photo witness, Event or fee collector is a REC check-in prerequisite**. If a prerequisite for the specific workflow under test is absent, mark that workflow `[B]`; do not enable flags, change roles, create data or retry implicitly.
3. For each positive UI workflow, use Playwright MCP with isolated role browser contexts. Capture numbered screenshots at important states and store evidence privately, not in the repository. Mask identifiers and patient/clinical data by default. The current synthetic-only `18089` capture set below is explicitly unmasked under the user's waiver; do not extend that exception to any other data or run. Captures substantiate UI only, not persistence or authorization.
4. Independently read back native Frappe documents/ledger after each approved write. Compare exact record, status, site, actor, links, amounts/quantities and counts to the UI. Record the readback query/document identifiers in the private evidence log, not sensitive values here.
5. For denials, capture the visible denial and separately test the native endpoint/permission boundary with approved read-only methods. A UI denial or absent network request alone is not an endpoint-denial test.
6. On timeout, stale identity, uncertain response or mismatch: stop; independently read back first. Never blindly retry a non-idempotent action. A missing genuine witness blocks the separate Doctor React draft/clinical handoff and photo workflow, not the native REC check-in. Record whether recovery was safe and whether any duplicate was created.
7. Check locale and responsive layout at 1440, 834 and 390 CSS px; wait for layout to settle. Test both TH and EN. Do not infer a role's entitlement from another role's screen.

## Shared P0 acceptance (every role)

- [ ] **Identity/access:** sign in as an ordinary mapped user for each role; confirm effective role(s), assigned workspace, permitted route and data scope. Test direct route and native endpoint denials for unauthorized actions without role switching as a substitute. Verify no cross-role data leakage, stale-session leakage or lingering prior-user data.
- [ ] **Role isolation:** account/workspace switching affects access immediately; forbidden route/data is not queried or displayed. Re-auth/session expiry during an edit returns only to recoverable work, never another user's data. Distinguish Owner (MGR) from Administrator (ADM)—neither is a proxy for the other.
- [ ] **TH/EN:** switch language on the role homepage and during an in-progress form. Labels, controls, statuses, errors, charts, notifications and navigation are translated; selection, entered data, active tab, IDs and annotation/upload state remain unchanged. Check per-user language persistence on subsequent login/device without overwriting guest selector unexpectedly. Verify Thai text rendering, dates, currency and print policy; clinical content stays in its original language.
- [ ] **Responsive/accessibility:** complete role's primary task at 1440/834/390; no required action/content clipped or hidden; controls usable by keyboard/touch and readable at supported zoom. Photo editor and clinical notes are touch-friendly.
- [ ] **Privacy/integrity:** role sees only authorized patient data, photos, reports, financial details and actions. Verify private file access, consent linkage, audit actor/time and immutable history as supported. No PHI in screenshots, logs or translation QA.
- [ ] **Recovery:** test validation failure, connection loss and timeout-after-success only with a specifically approved synthetic scenario. Draft is recoverable; appointment/procedure/invoice/stock/payment is not duplicated; feedback states the actual backend result. Finalized notes cannot be silently overwritten; permitted amendment is auditable.

## Role checklist

### REC — Reception

**Scope:** appointment and patient administration, front-desk check-in, consent/intake and supported photo capture. Limited read projections do not grant write authority.

- [ ] **REC-01 / PAT-01, PAT-02 — Find/register/edit patient:** search exact and partial Thai/English names; inspect possible duplicate warning; register one approved fictional patient; edit permitted demographics and read back exactly one record. Test required/invalid fields and unauthorized edit denial.
  - **Current `18089` observation `[O]`:** ordinary qualified REC submitted one patient-search read POST; HTTP 403 and the UI showed denial. The installed REC role lacks native Patient read permission, which would cause the endpoint to reject before querying. The exact internal 403 branch is untraced. This is not a separate direct API or foreign-record denial test. No registration/edit/write was attempted; do not infer that all patient search behavior or implementation is absent.
- [ ] **REC-02 — Appointment list / front desk:** same-day list, filters, KPIs and row actions reconcile to native records; empty state is truthful. `18089` empty queue observed only for clinic date 2026-11-25 on the prior image; current image observation below is limited to the empty queue. No populated queue pass. Confirm eligible actions only; private clinical note fields are absent.
- [ ] **REC-03, REC-04 / F02 — Book, reschedule, cancel:** select permitted provider/service/date/time; server-confirmed slot; test invalid/conflicting slot, reschedule and authorized cancellation. Verify one appointment, correct patient/provider/site/status/times and no duplicate. Respect real Marley appointment states; do not invent queue-token statuses.
- [ ] **F04 / V3-AT-02 — Check-in:** active path is the native Marley appointment write under existing ordinary Reception authorization; no Photos witness, Event or fee-collector prerequisite. Use an explicitly approved eligible synthetic same-day appointment. Check in once; separately qualify double-click/slow response/stale appointment behavior before claiming those cases. Independently read back exact appointment/actor/status. Keep the five existing `18089` appointments unchanged.
  - **Disposable proof `[D]` (2026-11-26):** candidate `sha256:aaf85f8fddb58f58336b67df16352d0d1db66656c84593a985c9754cdafa7dce`. Eligibility evaluated true; **exactly one POST**; native appointment status `Checked In`; `modified_by` is the Reception actor; the original patient and appointment records were not altered. **Zero** witness, invoice, mail or Fee Validity records created; no delta claim is made for any other count.
  - Evidence in private temp directory `reception-candidate.<id>` (not in the repository): `uat-timestamp-confirm-evidence.json`, `reconciliation.json`, and 11 masked PNGs — anonymous sign-in redirect (**not** an API-denial test), ready states in EN and TH at 1920/1440/834/390 (1080 height), plus confirmation and result. The captures are static-label evidence, **not full-layout or pixel-level proof**.
  - The unpatched original candidate failed on a timestamp separator; the patch retest independently proved the same behavior. Treat as candidate/patch-specific evidence, not a product-wide or site-wide pass.
  - **Still not established:** no check-in on `18089`; Doctor handoff unproved; zero genuine photo witness, so the separate Doctor React draft/clinical-handoff and photo workflow remains `[B]`. This does not block or qualify the native REC write.
- [ ] **PAT-04 / AT-04 — Intake, consent and before photos:** capture before check-in when requirements specify; verify consent and private original linked to patient/visit without reupload. Only test if installed private photo workflow and approved synthetic witness exist.
- [ ] **REC-05 — Checkout handoff:** verify only authorized invoice/checkout handoff, correct patient/visit association and no access to cashier-only payment operation unless explicitly assigned. Confirm direct-route denial otherwise.
- [ ] **V3-AT-01, V3-AT-10, V3-AT-11, V3-AT-13:** truthful home KPIs/action eligibility; working-hours break/leave/conflicting-booking slot block; locale switch mid-queue preserves state; responsive front desk at all three widths.
- **Current `18089` read-only evidence `[O]`; capture set `[C]`:** ordinary qualified REC sees the same-day queue empty. Patient search is denied as described under REC-01; that search has no screenshot. The private `screenshots-e4165ea` capture set contains the anonymous sign-in redirect and REC empty-queue state, EN/TH at 1920/1440/834/390 ×1080. The browser language assertions passed and no blocked requests were observed. These captures are unmasked under the explicit synthetic-only waiver; their file properties were checked, but this is not a visual quality audit. No separate direct API/foreign-record denial test, populated queue, or business write was performed.
- **Historical evidence:** the prior image's empty-state TH/EN and 1440/834/390 checks, and dual-role Reception→Cashier workspace-isolation UI observation, remain prior-image evidence only; the latter was not direct API denial. The disposable REC check-in remains `[D]` only (one POST, `Checked In`, REC `modified_by`, zero witness/invoice/mail/Fee Validity); it confirms that the tested native check-in behavior does not require a witness. No `18089` check-in and no Doctor handoff. Earlier ordinary Reception read of five limited records is prior-image evidence only.

### DOC — Doctor

**Scope:** assigned clinical work, one canonical clinical note, physical exam, photos/annotation, medication/procedure, treatment preparation and laboratory work as provided by the current Doctor/Reception design. No vitals or aftercare workflow. Do not create duplicate history/exam entry points or infer new grants.

- [ ] **DOC-01 / My Day — Assigned patients:** list is scoped to assigned doctor/site/date; “next visit” opens the matching existing/current appointment/encounter. Deny unrelated patient/doctor access and verify native endpoint scope.
  - **Current `18089` observation `[O]`:** ordinary qualified DOC sees three assigned rows. This read-only UI observation does not independently verify foreign-record denial or endpoint authorization.
- [ ] **DOC-02 / F05 — Clinical visit and one guided note:** review prior history read-only; enter history/exam once, valid clinical fields only (not layout/display fields), save draft, reopen, and verify same encounter/patient/appointment/doctor with content intact. Test validation, draft recovery and stale-session recovery.
- [ ] **AT-25 — Finalize/amend:** finalize only with approved synthetic visit; verify lifecycle and audit. Attempt silent overwrite; it must be prevented. Verify amendment only by permitted role with prior content/history preserved.
- [ ] **DOC-02 / F06 — Medication orders:** enter authorized medicine/dose/route/frequency/quantity, validate, save and read back against visit; no duplicate order on uncertain response. Verify pharmacy handoff only when supported.
- [ ] **DOC-03 / F07 — Procedure and consumables:** select approved procedure and actual stock/warehouse/batch; verify availability and exactly one procedure completion and one stock transaction. No client-side balance treated as source of truth.
- [ ] **F08 / AT-09 / V3-AT-05 — Laboratory:** exercise the existing Doctor/Reception laboratory workflow as implemented; confirm correct request/result linkage, private file handling, reviewer/status/audit where applicable, original retained, and safe errors. Do not invent extra Reception or Doctor permissions or transfer the workflow to another role.
- [ ] **PAT-03/04/05 / AT-05, AT-08 / V3-AT-04 — Patient history and photos:** correct visit/body area/date; before/after comparison, non-destructive annotation (shape/text/freehand as supported), undo/redo, version save and original unchanged. Deny unauthorized photo/report retrieval. Vitals portion of historical V3-AT-04 is N/A for this rollout.
- [ ] **V3-AT-03, V3-AT-11:** Next Patient opens one matching existing/current encounter with prior data intact; locale switch during lab upload keeps fields/file and IDs unchanged.
- **Current `18089` read-only evidence `[O]`; capture set `[C]`:** ordinary qualified DOC sees three assigned rows. Doctor search for one exact synthetic term resulted in one read request and UI success; the term is intentionally not recorded, and no blocked requests were observed in the successful guarded call. Doctor's recurring-hours view showed unavailable because the self-read flag was off/site binding did not match; Practitioner Schedule remained unreadable despite schedules being present. This is an observed access/configuration boundary, not proof that schedules are absent and not a separate direct API denial test. The private `screenshots-e4165ea` set captures the assigned-list and unavailable-hours states in EN/TH at 1920/1440/834/390 ×1080; browser language assertions passed. Captures are unmasked under the explicit synthetic-only waiver, with file properties checked, but no visual quality audit was done. No search screenshots or direct API/foreign-record denial tests.
- **Historical evidence:** previous image had single Doctor and Doctor+Reception access checks, scoped Doctor TH/EN and responsive checks. These are `[P]` until rerun on acceptance image. No positive draft evidence; the disposable Reception check-in created zero witness, so Doctor handoff and draft linkage remain unproved.

### PHA — Pharmacy / Inventory

**Scope:** inventory, batches/expiry, procurement, receiving/transfers and authorized dispense/consumables. No clinical note access beyond necessary authorized prescription context.

- [ ] **PHA-01/02 / F09 — Item/stock list:** search item; inspect warehouse and actual batch balances. Create/edit only approved master/item fields if permitted; read back. Verify zero/negative/on-hand behavior is sourced from native ledger.
- [ ] **PHA-03 / F09 / V3-AT-06 — Batch/expiry:** filter 7/30/90 days and warehouse; only positive on-hand batches at that location appear; days-to-expiry and totals correct, no double count. Verify expired/near-expiry status against source dates.
- [ ] **PHA-04 — Low stock/reorder / V3-AT-07:** low-stock threshold matches configured source. Reorder opens draft PO with valid item/quantity/supplier prefilled; never auto-submits. Confirm stock unchanged until authorized receipt.
- [ ] **PHA-05 / F10 — Receive stock / V3-AT-08:** approved PO partial receipt with batch/expiry; submit once; native Purchase Receipt quantity and outstanding PO balance reconcile; ledger updates exactly once. Test timeout with independent readback before any retry.
- [ ] **PHA-06 / F11 — Transfer/issue/reconcile:** approved source→destination warehouse transfer; item/batch quantities reconcile at both locations and in ledger; no double posting. Consumable issue linked to valid procedure where required.
- [ ] **PHA-07 / F12 — PO/supplier:** create/save draft, submit only when explicitly approved, verify supplier, items, quantities, prices and status; no fabricated supplier or implicit submission.
- [ ] **DOC-03 / F07 — Procedure stock handoff:** validate current balance server-side and one consumption transaction; verify no edit to ledger outside authorized operation.
- **Current evidence:** no production PHA mapping or ordinary test handle; stock/procurement permissions and writes unverified. All are `[B]`; no UI or code absence inferred.

### CAS — Cashier

**Scope:** invoices, authorized payment modes, allocations, receipts and separately authorized refunds. Never collect PAN/CVV.

- [ ] **CAS-01 — Billing worklist:** pending balance/invoice rows are native and scoped; no sample/demo values represented as real. Verify Patient/Encounter association and role denial for unrelated clinical data.
- [ ] **CAS-02 / F13 — Invoice/pricing:** approved services, price, tax/discount and customer association; draft→submitted lifecycle as supported; independently reconcile invoice source documents and totals. No double invoice on uncertain response.
- [ ] **CAS-03 / F14 / AT-13/14 — Payment/receipt:** cash and credit-card as payment mode; posted amount, account, allocation and receipt correct. No card number/security code captured or logged. Payment write only with explicit approval; double-submit and timeout readback prove one posting.
- [ ] **Refund/return:** separate authorized operation, correct source payment and audit; never treat cancellation as refund.
- [ ] **REC-05 handoff:** cashier receives only eligible checkout; verifies correct patient and invoice before payment. No access to clinical note/photo unless separately authorized.
- **Current `18089` read-only evidence `[O]`:** standalone synthetic CAS System User qualified and logged in once; Cashier shell became ready. Invoices returned HTTP 200 and showed an empty native table; Payments returned HTTP 200 and showed an empty native table. No blocked requests. No screenshot was captured for CAS. No invoice, Payment Entry, ledger, receipt or other billing write was attempted; the separate disposable Cashier write request is not yet approved. This qualifies only the observed read-only shell/list behavior, not billing write workflows or full CAS sign-off.
- **Account setup scope:** one synthetic CAS System User was explicitly approved and created through the sole existing Accounts User mapping, with only the direct CAS role; no Role Profile, email queue, or existing account was changed. This is the sole setup exception to the no-permission-change UAT run; it does not authorize broader role or account changes.
- **Historical evidence:** on a prior image, a dual-role actor was denied the appointment route in Cashier workspace as expected but saw sample pending balances/invoices; payment/receipt persistence was not tested. Keep that as a prior-image issue observation only; it does not replace or extend the standalone CAS read-only check.

### MGR — Clinic Owner / Manager

**Scope:** business oversight and drilldown reporting. Owner is not Administrator; no implied setup, user/role or clinical write rights.

- [ ] **MGR-01 / AT-15 / V3-AT-09 — Dashboard and drilldown:** appointments/visits definitions explicit; invoiced revenue distinct from collected cash; outstanding balances and inventory KPIs reconcile to independently read native source documents for same scope/time filters. Charts/drilldowns match raw records and honor permissions.
- [ ] **MGR-02 — Reports/operations:** verify only configured truthful reports, filters and export/print behavior; empty data shown accurately. Do not present unsupported/optional analytics as P0 or invent KPI definitions.
- [ ] **Privacy/access:** manager can drill down only to data authorized for manager; photos/clinical notes and payment detail remain restricted unless explicitly authorized. Direct-route/endpoint denials checked independently.
- [ ] **Localization/responsive/recovery:** TH/EN, numbers/dates/currency, print policy, 1440/834/390 and stale session handling.
- **Current evidence:** no production MGR/Owner mapping or ordinary test handle; reconciled reporting unverified. `[B]`.

### ADM — Administrator

**Scope:** technical/master-data and access setup as explicitly assigned; not owner business reporting by default and not clinical actor.

- [ ] **ADM-01 — Admin home/access:** ordinary Administrator sign-in, admin-only navigation and scoped setup access. Verify no implicit MGR privileges, no clinical treatment access and no cross-site exposure.
- [ ] **ADM-02–04 / F15 — Master forms:** approved setup records (service/pricing/provider/supplier/warehouse or other V3-defined master data) validate required fields, save once, and read back with correct status/audit. Use disposable synthetic setup only with approval.
- [ ] **ADM-05 — User/role/workspace setup:** only authorized assignment changes; verify effective permission after controlled change and restore approved baseline. Do not elevate test accounts or broaden roles to expose controls.
- [ ] **Privacy/security:** unauthorized route and native endpoint denied; secrets and personal data absent from screenshots/logs. Verify session expiry and audit of configuration changes.
- [ ] **Localization/responsive:** TH/EN controls/errors and 1440/834/390 admin forms.
- **Current evidence:** no production ADM mapping or ordinary test handle; access and setup unverified. `[B]`.

## End-to-end V3 workflow closure ledger

Mark only with evidence references in the run record. Reuse role checks above; these rows prevent a role-by-role pass from missing cross-role handoffs.

| V3 case | Required end-to-end proof | Status |
|---|---|---|
| V3-AT-01 | REC home KPIs/row actions source-reconciled; no private note leakage | `[ ]` |
| V3-AT-02 | Approved REC check-in once, double-click/slow/stale cases; independent readback | `[D]` single approved POST + readback on disposable candidate; `18089` not passed; no duplicate test and no Doctor handoff |
| V3-AT-03 | DOC Next Visit opens one matching encounter with prior data | `[ ]` |
| V3-AT-04 | Returning patient photos correctly dated, located and permission-checked; vitals clause is N/A in six-role rollout | `[ ]` photos; vitals N/A |
| V3-AT-05 | Manual external lab upload/review private, linked, audited; original retained | `[B]` if installed workflow absent |
| V3-AT-06 | PHA 7/30/90 expiry + warehouse exact positive balances | `[B]` no mapped actor |
| V3-AT-07 | Low-stock reorder generates draft PO only; stock unchanged | `[B]` no mapped actor |
| V3-AT-08 | Partial receipt progress from actual submitted Purchase Receipts | `[B]` no mapped actor |
| V3-AT-09 | MGR KPIs/drilldown reconciled to raw documents | `[B]` no Owner mapping |
| V3-AT-10 | ADM/MGR working hours break/leave conflict blocked server-side | `[ ]` |
| V3-AT-11 | TH/EN mid-queue and lab upload preserves state and IDs | `[ ]` |
| V3-AT-12 | Notification only to eligible role; action follows authorized record; expiry safe | `[ ]` |
| V3-AT-13 | REC/PHA primary actions fully accessible at 390/834/1440 | `[ ]` |

The V3 document remains the historical seven-role baseline; this six-role rollout does not amend it. Apply AT-01–AT-25 to the six in-scope roles except the explicitly inapplicable vitals/aftercare clauses below. AT-06 physical-exam validation remains applicable to DOC; its vitals clause is N/A. AT-16 role-permission checks cover the six rollout roles, not NUR. AT-26 and V3-AT-14–16 are P1, not P0 release blockers unless separately approved. AT-23 (97 legacy entries) remains a baseline traceability requirement; this matrix does not assert that check is complete.

### Historical V3 requirements explicitly N/A for this rollout

These are applicability dispositions, not failed tests, implementation defects, or changes to the global V3 requirements.

| Historical V3 requirement | Six-role rollout disposition |
|---|---|
| NUR role/home/tasks and all NUR-specific scenarios | **N/A — role excluded from rollout.** Do not provision, grant, or test Nursing. |
| Vitals capture, entry, review, or persistence (including vitals clauses in AT-06 and V3-AT-04) | **N/A — no vitals workflow in this aesthetic-clinic rollout.** Physical exam portion of AT-06 remains in scope. |
| Aftercare task/workflow | **N/A — no aftercare workflow in this rollout.** |
| Treatment preparation and lab | **In scope under the existing Doctor/Reception design.** Verify only current designed/implemented workflows and existing grants; do not add duties or permissions. |

## Blockers and issue handling

| Finding | Classification / action |
|---|---|
| No eligible same-day synthetic appointment on `18089` | `[B]` for a future `18089` REC check-in test; the disposable `[D]` proof does not substitute for it |
| Genuine photo witness / installed photo workflow absent | `[B]` for photo workflows and Doctor React draft/clinical handoff only; not a prerequisite for active native REC check-in |
| No PHA, MGR/Owner or ADM production mapping/ordinary handle | `[B]`; schedule authorized ordinary-role UAT; do not infer implementation gaps |
| CAS business-write scenario | `[B]` pending explicit approval of the separate disposable Cashier write request; no invoice, Payment Entry, ledger or receipt write/readback evidence exists |
| Native queue reaches legacy proxy hook on prior candidate | `[!]` upstream potential issue; reproduce on pinned candidate and log privately with trace; do not add guards or claim fixed without evidence |
| Prior-image Nursing sample data | Historical observation only; NUR is out of this rollout. Do not provision/test Nursing for this matrix or treat this as a rollout blocker. Preserve as historical evidence, not a current implementation claim. |
| Cashier sample billing, native login demo/evaluation branding | `[!]` upstream potential issue from prior image; independently reproduce and report; not a pass/fail for untested functions |
| UI denial without direct native endpoint test | Evidence gap, not authorization proof |
| Disposable private rollback proof | Record as operational recovery evidence only; not a business workflow/positive UI check-in pass |
| Disposable REC check-in proof (candidate `sha256:aaf85f8f…`) | `[D]` only: one approved synthetic POST with independent readback. Establishes that single behavior; no `18089` pass, no other role, no other count. |
| Original unpatched check-in candidate failed on timestamp separator | `[!]` candidate/patch-specific defect observed before retest; the patched retest passed the tested behavior. Do not generalize to a site or product-wide defect, and do not retro-label the failing run as a pass. |
| Zero photo witness, no invoice/mail/Fee Validity created | Expected boundary of the disposable run, not a product gap and not a REC blocker; Doctor handoff and photo-linked clinical path remain unproved and blocked. |

## Sign-off

- [ ] All P0 rows have site-verified evidence on the pinned candidate or explicitly approved signed scope disposition. Disposable `[D]` proofs do not satisfy this gate on their own.
- [ ] `18089` and every role/workflow without validated installed-site evidence remain recorded as not passed; only the specific disposable REC check-in behavior is proven.
- [ ] All six ordinary rollout roles tested (REC, DOC, PHA, CAS, MGR, ADM); Owner and Administrator independently tested and not conflated. NUR is explicitly N/A, not a failed or omitted rollout test.
- [ ] Historical V3 applicability dispositions are recorded: NUR, vitals and aftercare N/A; treatment preparation and lab remain within the existing Doctor/Reception design.
- [ ] Every approved write has independent readback; zero unexplained duplicates/mismatches.
- [ ] All blockers/upstream issues have owners and dispositions; no missing UAT represented as missing implementation.
- [ ] Evidence is numbered, private and reproducible; masked by default except for the explicitly waived synthetic-only `18089` capture set; no live patient data or secrets in repository.
- [ ] Product/site owner, clinical safety reviewer and UAT lead sign/date:

| Reviewer | Name / role | Decision | Date / evidence reference |
|---|---|---|---|
| Site owner | | | |
| Clinical safety | | | |
| UAT lead | | | |
