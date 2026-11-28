# Six-role rollout native UAT matrix — 2026-11-25

## Purpose and evidence rules

This is an execution checklist for the **six-role rollout** (REC, DOC, PHA, CAS, MGR, ADM), not a change to the historical seven-role P0 baseline in [Clinic Functional Requirements v3](../../OpenDesign%20Requirements%20v3/Clinic_Functional_Requirements_v3.md). NUR is not part of this rollout: do not provision, test, or assign it rollout duties. No vitals or aftercare workflow is in scope. For baseline requirements made inapplicable by this rollout, explicitly record N/A below rather than a failed test or a silent omission. Treatment preparation and laboratory work remain within the existing Doctor/Reception design; this matrix does not invent additional duties or grants. This document does not remove or change any code or the global V3 specification.

Read alongside the primary-checkout anchor `docs/assessments/2026-11-25-full-react-uat-18089.md`; its gate evidence belongs to its stated image/candidate. That anchor is untracked in the primary checkout and is therefore not copied into this linked worktree. Re-check source and the installed build before each run.

**Current confirmed state (2026-11-28) — keep these scopes separate and do not merge them:**

**Latest installed candidate: `1485fc3` on synthetic `18089`.** This read-only MCP run supersedes the previous `d4507f7` / `e4165ea` UI observations for current role-state reporting below. The app-only frontend/backend image and served assets were matched to the candidate; non-app containers were unchanged. The run was not full role UAT and is not sign-off.

- **`[O]` Guarded Playwright MCP, `1485fc3`:** an earlier REC run authenticated and matched the expected route, but workspace/queue observation was unavailable; the cause remains unresolved, and search was not attempted. A subsequent REC run on the same candidate successfully observed the workspace and an empty queue after one native queue GET returned HTTP 200. The zero site-day count supports that empty observation but is not a permission projection. No positive queue, search, or new check-in was tested in that run. DOC workspace showed three assigned rows; hours were unavailable. CAS workspace was ready with empty invoice and payment pages. No blocked requests or screenshots were reported. These bounded observations are not authorization or workflow acceptance.
- **Local code/test evidence only, commit `737af5e`:** Reception visit-attachment lookup was scoped to the queue. No UX, consent, native permission, or appointment-status behavior was changed. Clinic UI 2,587 and Photos 2,278 unit tests passed (14 skipped); no installed deployment or live write was performed. This does not establish installed attachment behavior or bypass native authorization.
- **`[D]` Disposable native REC check-in, revision `1485fc3`:** one approved synthetic appointment was checked in through the authenticated native appointment endpoint, with independent readback of `Open` → `Checked In` and REC actor attribution. This was one-shot HTTP, not Playwright/MCP, and not Clinic REC check-in. It proves only that tested behavior, not installed-site rollout acceptance or other role/workflow behavior.
- **`[D]` Isolated synthetic photo/queue scenario, build `737af5e` on `18093`:** guarded REC MCP observed HTTP 200 and the DOM showed the in-scope synthetic queue row while the excluded row was absent; both test records were natively allowlisted. Browser-backed RPC (not a UI-click workflow) granted synthetic consent and initiated one Before capture per record. For the in-scope record, HTTP 200/Pending was followed by independent read-only `PUBLISHED` reconciliation matching request key, REC scope, slot, Photo, private File and asset SHA. For the excluded record, despite active consent and native `can_capture_before=true`, capture returned HTTP 403 `PermissionError`; readback found zero operation, slot, Photo or File for it. The original 13 default/long queue IDs were preserved. Evidence covers only the short-only worker; no legacy path or annotation was tested. A separate normal native Lab upload RPC for the synthetic REC visit returned HTTP 200 with a safe envelope; independent readback found one private attached File with matching PDF SHA. An identical native upload outside the queue returned HTTP 403; no outside File was created. The full readback preserved the original 13 queue jobs and showed no invoice/payment/GL/PLE/stock/email changes. The guarded browser run was not clean: an extra unapproved request was stopped by the browser guard (no extra upload). Native Lab detail GET returned HTTP 200 with identity verified and a limited REC DTO; Lab input was absent. The pinned `LiveAppointmentPage.tsx` early LimitedAppointmentDetail return also omits Lab and Before controls, so full Reception UI attachment acceptance remains open. The initial Lab UI harness assumed a full detail DTO; the actual HTTP 200 response was a limited REC DTO with Lab input absent. The pinned limited-detail branch omits Lab and Before controls, so UI support and acceptance remain open; this is not an unresolved cause. No real patient or clinical sign-off; no change or acceptance on `18089`/`18092`.
- **`[O]` Doctor preview / scoped account permission, same candidate:** a guarded, unsaved preparation/review pass yielded THB 100 subtotal, 10 discount, 0 tax, and 90 grand/rounded total; the document remained draft (`docstatus 0`) and no draft was persisted, submitted, or paid. A separate scoped permission verification found Account `Select` only for one synthetic Doctor actor, with other checked rights denied and unrelated permissions unchanged. This is a scoped test result, not default rollout permission or sign-off.
- **`[D]` Separate disposable THB-only scenario, candidate `1485fc3` on loopback `18092`:** this is not `18089` sign-off, not full six-role acceptance, and does not supersede the historical `18089` preview. Guarded MCP REC check-in was one successful POST with independent exact readback. Doctor then completed one unsaved preparation/review and one real Sales Invoice insert plus submit: THB 100 subtotal, 10 discount, 0 tax, THB 90 grand/rounded total, submitted with THB 90 outstanding. The invoice links to the exact synthetic appointment and has one matching service line with no stock update. Ledger readback: two balanced THB 90 GL lines, one active THB 90 receivable Payment Ledger Entry (invoice accrual, not a payment), and zero Payment Entry, Stock Ledger Entry, Email Queue, Journal Entry or Fee Validity records. Temporary scoped Sales Invoice grants were removed, the metadata cache was cleared, a fresh native Doctor Write/Submit check was denied, and REC/DOC sessions read back as zero. At the time of this original posting, Cashier settlement, refunds, stock/procedure consumption, reporting, administration and clinical handoff remained open; the later `18092` Cashier `[D]` below covers only one Cash settlement.
- **`[D]` Cashier settlement on disposable `18092` only, candidate `3191e35` frontend overlay over the pinned `1485fc3` backend:** separate from the historical `1485fc3` Doctor posting above and from `18089`; not `18089` current-candidate sign-off and not six-role acceptance. The original legacy Cashier lookup returned 403; the native-row-details overlay was verified with 2161 app tests, typecheck and native build, and it does not require invoice submit. Guarded MCP Cashier review then produced exactly one Cash THB 90 payment POST (HTTP 200). The submitted Payment Entry matched the verified receipt UI/link; no printed page or download was captured. Native readback: new cash debit and receivable credit both THB 90, net Payment Ledger Entry zero, Sales Invoice outstanding zero, discount/totals/appointment linkage unchanged, GL total 4, PLE total 2, no stock or email, and zero test sessions. The local pending-payment guard was cleared. Separately, a persistent scoped Doctor Billing grant was re-verified on `18092` only for one synthetic Doctor with the same exact receivable Select and no Payment Entry rights; the temporary posting-test cleanup had occurred before the grant was restored. Evidence is private and sanitized.
- **`[B]` Remaining:** PHA, distinct MGR/Owner and ADM actors/mappings unavailable; real-patient/clinical photo and handoff sign-off absent (the isolated synthetic `18093` capture is only `[D]`); positive finance, stock, reporting and setup scenarios remain open. The latest role-readonly snapshot showed only expected audit-count changes during login/session cleanup; financial, stock, email and patient/appointment counts were unchanged. Raw evidence remains private.

| Scope | Confirmed | Not established |
|---|---|---|
| Earlier read-only UAT candidate on loopback `18089`, image `sha256:8fd3347606e636a549f84ff548d3d71b42f395b0c9235ad3619439247c8ae39e`, app revision `e4165ea` | Historical candidate evidence only. App-only deployment and served asset checks were recorded; limited browser observations and captures are described in the preserved role sections below. | Superseded by later candidate observations. Do not present these captures or observations as current `1485fc3` evidence. No sign-off. |
| Disposable `18092` Cashier settlement proof, candidate `3191e35` overlay over pinned `1485fc3` backend | One Cash THB 90 payment POST (HTTP 200), reviewed UI and receipt link matched, native readback reconciles to zero outstanding and no stock/email; scoped Doctor Billing re-verified and temporary grants cleaned. | Disposable proof only; not `18089` installed-site acceptance, not CAS sign-off, not other payment modes/refunds, not receipt print/download, not PHA/MGR/ADM, not clinical handoff. |
| Latest installed candidate `1485fc3` on synthetic `18089` | A subsequent guarded REC run matched the workspace; native queue GET returned HTTP 200 and the DOM showed an empty queue. Zero site-day count supports the observation but is not a permission projection. DOC assigned list showed three rows and hours unavailable; CAS shell ready with empty invoice/payment views. No screenshots, positive queue/search/check-in, direct permission probes, or blocked requests. Distinct REC/DOC/CAS system users were mapped; PHA/MGR/ADM actors were not qualified. Protected business categories were unchanged in the earlier role-readonly snapshot except expected Activity Log count growth during login/session cleanup. | Not full six-role UAT. Positive REC queue/search/check-in, positive CAS posting/receipt on `18089`, PHA workflows, Owner reporting, Administrator setup, clinical photo/handoff, and role sign-offs remain open or blocked. Empty Payment page does not prove direct Payment Entry access. |
| Isolated synthetic queue/photo/Lab scenario, build `737af5e` on `18093` | Guarded REC queue, one published Before asset for the allowlisted synthetic record, denied capture with no related records for the excluded synthetic record; one native Lab upload RPC/readback for the in-scope synthetic visit and an outside-scope denial. | `[D]` isolated proof only; guarded browser run had an unexpected extra request blocked (request identity was not captured), so it is not a clean browser-run pass. Not full UI-click coverage, real-patient/clinical sign-off, or `18089`/`18092` acceptance. Short-only worker; no legacy/annotation; Lab UI support and acceptance remain open. |
| Additional approved candidate-scoped proofs on `1485fc3` | One native REC check-in POST/readback; Doctor unsaved preview totals; scoped Doctor Account Select-only verification for one synthetic actor. | Disposable/specific-scope evidence only; not six-role installed UAT sign-off, not a persisted clinical draft, and not default Doctor billing permission. The separate `18092` THB-only Doctor insert/submit is recorded in the `[D]` scenario above; no Payment Entry, stock, email, or receipt write, and no Cashier settlement. |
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
- [ ] **REC-02 — Appointment list / front desk:** same-day list, filters, KPIs and row actions reconcile to native records; empty state is truthful. The prior `1485fc3` run's workspace-unavailable outcome remains historical, with cause unresolved. The subsequent `1485fc3` run observed an empty queue with native GET 200; zero site-day count is supporting evidence only, not a permission projection. No positive queue or search was tested. Confirm eligible actions only; private clinical note fields are absent.
- [ ] **REC-03, REC-04 / F02 — Book, reschedule, cancel:** select permitted provider/service/date/time; server-confirmed slot; test invalid/conflicting slot, reschedule and authorized cancellation. Verify one appointment, correct patient/provider/site/status/times and no duplicate. Respect real Marley appointment states; do not invent queue-token statuses.
- [ ] **F04 / V3-AT-02 — Check-in:** active path is the native Marley appointment write under existing ordinary Reception authorization; no Photos witness, Event or fee-collector prerequisite. Use an explicitly approved eligible synthetic same-day appointment. Check in once; separately qualify double-click/slow response/stale appointment behavior before claiming those cases. Independently read back exact appointment/actor/status. Keep the five existing `18089` appointments unchanged.
  - **Disposable proof `[D]` (2026-11-26):** candidate `sha256:aaf85f8fddb58f58336b67df16352d0d1db66656c84593a985c9754cdafa7dce`. Eligibility evaluated true; **exactly one POST**; native appointment status `Checked In`; `modified_by` is the Reception actor; the original patient and appointment records were not altered. **Zero** witness, invoice, mail or Fee Validity records created; no delta claim is made for any other count.
  - Evidence in private temp directory `reception-candidate.<id>` (not in the repository): `uat-timestamp-confirm-evidence.json`, `reconciliation.json`, and 11 masked PNGs — anonymous sign-in redirect (**not** an API-denial test), ready states in EN and TH at 1920/1440/834/390 (1080 height), plus confirmation and result. The captures are static-label evidence, **not full-layout or pixel-level proof**.
  - The unpatched original candidate failed on a timestamp separator; the patch retest independently proved the same behavior. Treat as candidate/patch-specific evidence, not a product-wide or site-wide pass.
  - **Separate latest-candidate proof `[D]` (2026-11-26, revision `1485fc3`):** one authenticated native appointment `check_in_appointment` POST and independent readback confirmed `Open` → `Checked In` and Reception actor attribution. This was a one-shot native HTTP request, not Playwright/MCP or the Clinic REC check-in flow. No invoice, Payment Entry, ledger, stock, email or witness record was created. It is not installed-site rollout sign-off; no duplicate/slow-response/stale-appointment case was tested.
  - **Still not established:** Doctor handoff unproved; zero genuine photo witness, so the separate Doctor React draft/clinical-handoff and photo workflow remains `[B]`. This does not block or qualify the native REC write.
- [ ] **PAT-04 / AT-04 — Intake, consent and before photos:** capture before check-in when requirements specify; verify consent and private original linked to patient/visit without reupload. Only test if installed private photo workflow and approved synthetic witness exist.
  - **Disposable synthetic proof `[D]` (build `737af5e`, `18093` only):** one allowlisted synthetic visit had consent granted and Before capture published; independent read-only reconciliation matched the request, REC scope, slot, Photo, private File and asset SHA. An excluded synthetic visit was denied with HTTP 403 despite consent and native capture eligibility; no operation/slot/Photo/File was created for it. This was browser-backed RPC, not UI-click coverage; no real patient, legacy worker, annotation or clinical sign-off. Do not generalize to `18089` or `18092`.
- [ ] **REC-05 — Checkout handoff:** verify only authorized invoice/checkout handoff, correct patient/visit association and no access to cashier-only payment operation unless explicitly assigned. Confirm direct-route denial otherwise.
- [ ] **V3-AT-01, V3-AT-10, V3-AT-11, V3-AT-13:** truthful home KPIs/action eligibility; working-hours break/leave/conflicting-booking slot block; locale switch mid-queue preserves state; responsive front desk at all three widths.
- **Earlier `1485fc3` observation `[O]` (historical unresolved outcome):** guarded MCP authentication and expected REC route succeeded, but workspace/queue observation was unavailable. Cause remains unresolved; patient search was not attempted.
- **Subsequent `1485fc3` REC observation `[O]`:** guarded MCP authentication, route and workspace succeeded; native queue GET returned HTTP 200 and the DOM showed an empty queue. Reconciliation found zero records for the site-day, supporting the empty-state observation but not serving as a permission projection. Positive queue contents, patient search and a new check-in were not tested. No screenshots were captured; cleanup succeeded and preserved prior sessions. This is not a workflow pass or authorization test.
- **Local attachment-scope change (commit `737af5e`) `[~]`:** limits Reception visit-attachment lookup to queue records; no UX, consent, native permission or appointment-status changes. Clinic UI 2,587 and Photos 2,278 unit tests passed, with 14 skipped. No deployment or live writes. On `18089`, the ordinary REC actor lacks native Patient Read, so patient search was not invoked; attachment behavior remains unverified on the installed site. This code change does not enable access when native permissions deny it. The Photos app is not installed, and installed attachment, positive queue, patient search and clinical sign-off remain open. The later isolated `18093` scenario is a separate installed synthetic test of queue, Before capture and Lab upload/readback; the local unit results did not deploy it. It neither overrides native denial nor establishes `18089` access.
- **Historical evidence:** the `screenshots-e4165ea` capture set and its states belong to the earlier candidate, not `1485fc3`; preserve the original historical description above without treating it as current. The disposable REC check-in evidence remains `[D]` only.
- **Historical evidence:** the prior image's empty-state TH/EN and 1440/834/390 checks, and dual-role Reception→Cashier workspace-isolation UI observation, remain prior-image evidence only; the latter was not direct API denial. The earlier disposable REC check-in remains `[D]` only (one POST, `Checked In`, REC `modified_by`, zero witness/invoice/mail/Fee Validity); it confirms that tested native check-in behavior does not require a witness. No Doctor handoff. Earlier ordinary Reception read of five limited records is prior-image evidence only. A separate `1485fc3` native HTTP check-in is recorded above and is not MCP/browser UAT.

### DOC — Doctor

**Scope:** assigned clinical work, one canonical clinical note, physical exam, photos/annotation, medication/procedure, treatment preparation and laboratory work as provided by the current Doctor/Reception design. No vitals or aftercare workflow. Do not create duplicate history/exam entry points or infer new grants.

- [ ] **DOC-01 / My Day — Assigned patients:** list is scoped to assigned doctor/site/date; “next visit” opens the matching existing/current appointment/encounter. Deny unrelated patient/doctor access and verify native endpoint scope.
  - **Current `18089` observation `[O]`:** ordinary qualified DOC sees three assigned rows. This read-only UI observation does not independently verify foreign-record denial or endpoint authorization.
- [ ] **DOC-02 / F05 — Clinical visit and one guided note:** review prior history read-only; enter history/exam once, valid clinical fields only (not layout/display fields), save draft, reopen, and verify same encounter/patient/appointment/doctor with content intact. Test validation, draft recovery and stale-session recovery.
- [ ] **AT-25 — Finalize/amend:** finalize only with approved synthetic visit; verify lifecycle and audit. Attempt silent overwrite; it must be prevented. Verify amendment only by permitted role with prior content/history preserved.
- [ ] **DOC-02 / F06 — Medication orders:** enter authorized medicine/dose/route/frequency/quantity, validate, save and read back against visit; no duplicate order on uncertain response. Verify pharmacy handoff only when supported.
- [ ] **DOC-03 / F07 — Procedure and consumables:** select approved procedure and actual stock/warehouse/batch; verify availability and exactly one procedure completion and one stock transaction. No client-side balance treated as source of truth.
- [ ] **F08 / AT-09 / V3-AT-05 — Laboratory:** exercise the existing Doctor/Reception laboratory workflow as implemented; confirm correct request/result linkage, private file handling, reviewer/status/audit where applicable, original retained, and safe errors. Do not invent extra Reception or Doctor permissions or transfer the workflow to another role.
  - **Disposable synthetic REC evidence `[D]` (build `737af5e`, `18093` only):** one normal native Lab upload RPC for the selected in-scope synthetic visit returned HTTP 200 with a valid safe envelope; independent readback confirmed one private attached File and matching PDF SHA. An identical upload outside the queue was denied HTTP 403, with no outside File. Native Lab detail GET returned HTTP 200 with identity verified and a limited REC DTO; Lab input was absent. This is RPC/readback evidence, not a complete browser UI workflow: an unexpected extra browser request was blocked (request identity was not captured), and the Lab detail UI attempt stopped before upload. The initial harness assumed a full detail DTO; actual HTTP 200 returned a limited REC DTO with Lab input absent, and the pinned limited-detail branch omits Lab/Before controls. UI support and acceptance remain open; no root-cause uncertainty is asserted. No deployed change to `18089`/`18092`, no real patient or clinical acceptance.
- [ ] **PAT-03/04/05 / AT-05, AT-08 / V3-AT-04 — Patient history and photos:** correct visit/body area/date; before/after comparison, non-destructive annotation (shape/text/freehand as supported), undo/redo, version save and original unchanged. Deny unauthorized photo/report retrieval. Vitals portion of historical V3-AT-04 is N/A for this rollout.
- [ ] **V3-AT-03, V3-AT-11:** Next Patient opens one matching existing/current encounter with prior data intact; locale switch during lab upload keeps fields/file and IDs unchanged.
- **Current `18089` read-only evidence `[O]`; capture set `[C]`:** ordinary qualified DOC sees three assigned rows. Doctor search for one exact synthetic term resulted in one read request and UI success; the term is intentionally not recorded, and no blocked requests were observed in the successful guarded call. Doctor's recurring-hours view showed unavailable because the self-read flag was off/site binding did not match; Practitioner Schedule remained unreadable despite schedules being present. This is an observed access/configuration boundary, not proof that schedules are absent and not a separate direct API denial test. The private `screenshots-e4165ea` set captures the assigned-list and unavailable-hours states in EN/TH at 1920/1440/834/390 ×1080; browser language assertions passed. Captures are unmasked under the explicit synthetic-only waiver, with file properties checked, but no visual quality audit was done. No search screenshots or direct API/foreign-record denial tests.
- **Latest candidate `1485fc3` evidence `[O]` / scoped `[D]`:** guarded MCP showed three assigned Doctor rows; hours remained unavailable. Separately, the approved preparation/review preview was unsaved and remained `docstatus 0`: THB 100 subtotal, 10 discount, 0 tax, THB 90 grand/rounded total. No clinical draft persisted, submission, payment or invoice write occurred. Account access verification for one synthetic Doctor actor was `Select` only (no create/read/write/submit/delete); unrelated checked permissions and other role assignments were unchanged. This narrow verification does not qualify as a default Doctor permission or clinical workflow sign-off.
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
- **Latest candidate `1485fc3` read-only evidence `[O]`:** standalone qualified synthetic CAS actor opened the Cashier workspace; invoice and payment pages were observed empty. No blocked requests or screenshots. This does not prove direct Payment Entry access or billing correctness. The later `[D]` THB scenario created a Doctor-submitted invoice on loopback `18092`. A separate `18092` Cashier `[D]` then recorded one Cash THB 90 payment through the reviewed UI (see top summary); this is disposable-candidate evidence only, not `18089` or CAS sign-off.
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
| V3-AT-02 | Approved REC check-in once, double-click/slow/stale cases; independent readback | `[D]` one authenticated native POST + readback on `1485fc3`; not complete UAT/sign-off; no duplicate test and no Doctor handoff |
| V3-AT-03 | DOC Next Visit opens one matching encounter with prior data | `[ ]` |
| V3-AT-04 | Returning patient photos correctly dated, located and permission-checked; vitals clause is N/A in six-role rollout | `[ ]` photos; vitals N/A |
| V3-AT-05 | Manual external lab upload/review private, linked, audited; original retained | `[D]` one synthetic native REC upload/readback plus outside-scope denial on `18093`; full UI flow/review and installed `18089` acceptance remain unverified. Browser run had an unrelated guarded request blocked; do not call it a clean pass. |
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
| REC check-in edge cases and Doctor handoff not exercised | `[B]` after one candidate-scoped native HTTP check-in; independently qualify duplicate/slow/stale cases and handoff before claiming end-to-end acceptance |
| Genuine photo witness / installed photo workflow absent | `[B]` for photo workflows and Doctor React draft/clinical handoff only; not a prerequisite for active native REC check-in |
| No PHA, MGR/Owner or ADM production mapping/ordinary handle | `[B]`; schedule authorized ordinary-role UAT; do not infer implementation gaps |
| CAS positive business-write scenario | `[D]` for one Cash THB 90 settlement on disposable `18092` (candidate `3191e35` overlay, pinned `1485fc3` backend). Not `18089` current-candidate sign-off, no other payment mode/refund/receipt-print acceptance, and no wider CAS sign-off; `18089` Cashier remains `[B]`. |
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
- [ ] `18089` and every role/workflow without validated installed-site evidence remain recorded as not passed; the disposable proofs (REC check-in, THB Doctor posting, THB Cashier settlement on `18092`) are specific and do not replace installed-site acceptance.
- [ ] Latest `1485fc3` evidence remains scoped: REC one-shot native HTTP check-in, Doctor unsaved preview and one-actor Select-only Account permission verification, plus limited REC/DOC/CAS MCP observations. None substitutes for full workflow acceptance or six-role sign-off.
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
