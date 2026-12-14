# Clinic Admin Clinical Masters Implementation Plan

> **For agentic workers:** Use subagent-driven-development or executing-plans task by task. Do not stage or commit.

**Goal:** Maintain a practitioner's consultation item/rate and billable external Lab templates from native Clinic Admin (`ADM-03`).

**Architecture:** Clinic supplies two narrowly scoped forms. Frappe checks ordinary native document and field permissions and manages master lifecycles; no Desk fallback, new grant, or privileged service account.

**Tech stack:** Clinic React/TypeScript, Frappe/ERPNext/Marley.

**Spec:** Approved two-form scope; [approved UAT prices](2026-12-06-clinic-18093-one-session-uat.md#approved-doctorcashier-uat-prices--18093-only).

## Global constraints

- Existing roles only; do not change Owner role management. Clinic-only business writes. No deployment, patient order, internal Lab Test, billing, or outbound dispatch during setup.

## Review focus

Denied document access; field-level denial; accidental replacement of a practitioner's other fields; duplicate template/price after a lost response; a misleading success without native readback.

## Execution gate: blocked on `18093`

- [x] Read the effective native permissions of the actual ordinary Clinic Admin in a read-only transaction on the pinned site. For the assigned UAT practitioner: document Read and Write both false; the two consultation fields are outside writable levels. At DocType level: Lab Test Template Create false, Item Create true, Item Price Create false. No mutation attempted.
- [ ] Identify an already-authorized ordinary account eligible for the Clinic Admin workspace, or defer real setup. An authority change would be a separate role-management decision, not part of either form. Item Create alone does not authorize the other operations.
- [ ] Before designing a write transport, verify the entire native template/Item/Item Price lifecycle and field permissions as that actor. Record what gets created or updated and how an uncertain response can be reconciled. Stop if required native access or unintended-side-effect controls cannot be established.
- [ ] If gate clears, add failing focused tests around `app/src/features/admin/AdminClinicalPage.tsx`, `app/src/features/admin/admin-write.test.tsx` and `frappe-apps/clinic_ui/tests/unit/test_endpoints_admin_write.py` for both forms: exact permitted fields, stale target, duplicate/lost response, denied permissions, and no clinical or financial documents. Implement against those tests without expanding the existing generic master API into an arbitrary editor.
- [ ] Use the ordinary account through Clinic UI on the approved release; verify exact master changes, then hand off to Doctor in the same UAT session. A denied operation is not a passing setup test.

### Implementation and verification evidence (not a deployment)

- Both forms are implemented on live-mode `ADM-03` in the worktree. Admin UI tests: 49 passed, including 10 clinical-master form cases; TypeScript passed.
- Dedicated backend tests: `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=frappe-apps/clinic_ui python3 -m pytest -q frappe-apps/clinic_ui/tests/unit/test_clinical_master_forms.py` — 19 passed after adding practitioner-hook guards. Read-only checks on the exact UAT practitioner found one matching native User Permission and an already normalized practitioner name. These prerequisites do not confer write authority on the acting Admin or establish a successful native write.
- On the pinned `18093` backend, a read-only transaction constructed **unsaved** `Item`, `Item Price` and `Lab Test Template` probes. The native mandatory-field check returned no missing fields in all three. No link resolution, insert, controller hook, permission grant or price persistence was proved by this probe.
- Initial targeted reconciliation: 27 passed, 5 failed. The two linked-Encounter mock expectations were corrected to match the exercised contract, the exact whitelisted methods reconciled, and PO native save/submit confined to the runtime adapter without a new static exception. Focused suites: 43 Encounter and 37 PO/whitelist cases passed.
- Settled worktree: `uv run --locked pytest -q tests/unit` passed (3,586 tests), `pnpm run typecheck` and private production build passed; Vite reported a chunk-size warning. Logs in private `validation-20261208-71667`. A first build wrote ignored local `app/dist`; it has no tracked files, is not mounted by the UAT frontend, and must not be used for cutover. The served `18093` asset was still `index-snUjmQOI.js` (HTTP 200). A worktree build is not a verified two-form release candidate.
- **R2 deployed to `18093`; permission-denial UAT passed.** Backend `37dd14b2…`, frontend `19739fe6…`; served `index-BeWjutPG.js` and CSS matched the pinned hashes. Recreating the frontend changes its container ID: the existing loopback relay targets that exact ID. The first attempt restored the baseline; after rebinding the relay, a fresh baseline `/clinic` read returned 200. The second cutover bound the same relay implementation/address to the new frontend and verified the R2 assets and unchanged peer containers. Any future rollback must restore the two previous images **and rebind the relay to the recreated frontend**.
- The ordinary Admin signed in through Clinic UI, opened `/clinic/admin/clinical`, and saw both forms. One exact practitioner lookup and one synthetic Lab creation attempt each returned `403` and displayed a permission denial. Read-only native comparison verified unchanged practitioner version and master/permission/clinical/finance counts, with no denial-test template or Item. Anonymous bootstrap returned `401`. Private evidence: `clinical-18093-live.3b06e2rb/{verified,admin-smoke}.json`. **Positive save/readback not run**; no roles changed.
- Read-only account inventory on `18093`: one enabled non-Administrator system user matches the current `ADM` mapping; none of the matching users has even the basic practitioner update or template + Item + Item Price creation permissions. Owner does not match `ADM`. Positive UAT is blocked separately from offline build preparation. Do not assign a new role without explicit approval; permission-denial UAT is not a substitute for the positive case.

### Tester entry point after verified cutover (not active-release evidence)

**Role definition installed, assignment separate:** on `18093`, a fresh
read-only check confirmed exactly five level-0 rules for the permanent
`Clinic Clinical Master Maintainer` role, matching the site-template
matrix. No user was assigned the role at that check. Workspace mapping
and production were not changed. The ordinary Admin's previous `403`
is therefore still expected until a designated account receives the role.

1. Sign in at `http://127.0.0.1:18093/clinic` with the designated synthetic account. Select Clinic Admin, then **ตั้งค่าระบบ → ข้อมูลหลักทางคลินิก** (`/clinic/admin/clinical`). Confirm the two new cards are present. The presence of a form is not proof of write permission.
2. With the unchanged ordinary Admin, load the designated synthetic practitioner. Expect a permission refusal, no consultation details disclosed, no save request, and no version change. A lab-create denial is a separate case: use only a designated new synthetic name; verify that no template, Item or price was created. Never use an existing clinical record as a negative control.
3. Only with a separately confirmed authorized ordinary ADM actor: change the designated practitioner's outpatient item/rate to the approved THB 500, reopen and compare both fields; create one approved external Lab template at a time, choosing an actual permitted Medical Department and Item Group. Verify exact non-stock Item and selling price and no `Lab Test`, order, invoice, outbound or permission change. If the outcome is uncertain, do not resubmit; use readback to reconcile it. Stop before Doctor issuance until these master checks pass.
