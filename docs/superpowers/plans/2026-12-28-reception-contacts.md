# Reception contacts implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Complete mobile, telephone and email handling for enrolled Reception.

**Architecture:** Native Patient is authoritative. Preserve Marley hooks and native permissions, generation-bound references and Clinic UI transaction handling.

**Tech Stack:** Frappe 16.54.0, ERPNext 16.52.1, Marley 16.6.1, React, pytest, Vitest.

**Spec:** docs/superpowers/specs/2026-12-28-reception-contacts-design.md

## Global Constraints

Explicit enrolled REC only. No broadened roles, bypasses, new locks, SQL, duplicate policies, direct Contact mutation, automatic retry or sensitive logging. No new limits. No legacy dev/U1 authority expansion. Preserve original four-field edit payload and existing version/identity checks. Additional flat keys `mobile`, `phone`, `email`: profile fields optional string or null, absent means inaccessible; optional `editable_contact_fields` array of writable keys in explicitly selected REC detail. Edit submits only changed contact strings; omitted unchanged; empty string clears Patient if permitted. Registration mobile required, phone and email optional; omit empty phone. Duplicate review remains mobile/email only. Search result shape unchanged. Each lane uses focused RED/GREEN and reports commands, status, logs, gaps. No live access, Git staging/commit, subagents or broad suites by implementers.

## Review Focus

Masked fields must not be searchable. Non-REC and implicit reads must not reveal contact values. Older operations without phone retain digest identity. Omitted inputs must not clear stored values. Shared or historical Contact values may persist after edits.

### Task 1: Registration

- [ ] Own `core/patient_write.py` (registration only), `endpoints/patient_registration*.py`, `runtime/patient_registration*.py`, `runtime/frappe_gateway.py` (registration only), related registration and patient_write Python tests. Test optional absent/blank/supplied/identical phone, altered phone after acknowledgement, legacy refusal and native readback. Prove RED.
- [ ] Add optional ordinary phone consistently across validation, claim, authorization, duplicate acknowledgement, Tx B, native preparation and exact effects verification. Preserve U1 witness. Do not apply mobile rules to telephone. Existing native fields are Data options Phone/Email, permlevel 0. Marley calls Contact.add_phone mobile first then phone; Frappe checks persisted children before appending, both added before save. Verify primary flags/values for distinct and same numbers; no loose acceptance. No new locks or core changes.
- [ ] Run GREEN focused tests. No modifications to search/edit code. Report exact paths and evidence.

### Task 2: Profile and edit

- [ ] Own `runtime/production_patient_edit.py`, `endpoints/patients.py`, `endpoints/patients_write.py`, optional new contact module, related `test_production_patient_edit.py` and new tests only. Test field authority, stale role, non-REC and absent vs empty contacts. Prove RED.
- [ ] Implement optional profile fields and `editable_contact_fields` contract after explicit REC selection with current role parity, doc permission and native per-field access/masks. Protect generation/revision consistency across contact projection. Do not change shared detail DTO/dev paths. Split optional changed contact strings from the normal four-field payload before existing enrolled validation; use native validation and metadata, no mobile-specific restriction on telephone. Authorize each change separately, use existing gateway save and authorized persisted readback, sanitize native channels. Keep all other edits usable when contacts unavailable. No edits to `core/patient_write.py` or `frappe_gateway.py`.
- [ ] Run focused GREEN checks and report.

### Task 3: Search

- [ ] Own `endpoints/directory.py`, new runtime patient search module if needed and new search tests only. Do not edit `frappe_gateway.py`. Test exact selected REC, masked fields excluded before filtering, non-REC legacy search, literal metacharacters, e-mail, formatted numbers, pagination and response privacy. Prove RED.
- [ ] Use `frappe.get_list` with native permission-filtered literal OR name plus readable unmasked mobile, phone, email only for explicit enrolled REC and fresh role parity. Keep previous name-only path otherwise. Preserve query/page contract and verified results, allow native email length 140 in REC search without changing other roles. No contact projection, no new locks. Avoid duplicating adapter logic: if needed send controller a narrow optional keyword-interface request for `Gateway.search_readable_patients` before implementation.
- [ ] Run focused GREEN checks and report.

### Task 4: Clinic UI

- [ ] Own app/src only; use Impeccable TH/EN. Test registration, native transports, directory, profile and edit forms including hidden/empty, stale, deliberate clearing and cross-workspace privacy. Prove RED.
- [ ] Add distinct labels, telephone input and submission on ordinary registration (omit blank phone), preserve duplicate review. Implement optional fields per global contract, edit only `editable_contact_fields` keys returned and present, never send unchanged contacts. Display Patient values only to enrolled REC. Prevent cache reuse across workspaces. Explain on clearing that linked Contact may retain values. Adjust REC search hints/limit to 140 and keep contact queries out of URLs and storage; no contact values in list rows. Preserve dev paths, session guard and fresh-review flows. Check TH/EN mobile and desktop.
- [ ] Run focused GREEN checks, typecheck, compare scoped lint, report visual artifacts.

### Task 5: Acceptance

- [ ] Review integrated diff and run broad Clinic, Photos, app tests, typecheck, native build. Commit and push only reviewed paths.
- [ ] Combine A1+A2 with reviewed header correction on deployed D3 tree. Back up before authorized UAT changes. Verify role/catalog and explicit staff assignment through Clinic UI, then synthetic registration/search/detail/edit and native readbacks including Contact links, duplicate evidence, ledger, audit and identity. Record unverified cases. No Production.
