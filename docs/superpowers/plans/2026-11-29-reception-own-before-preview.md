# Reception Own Before Preview Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let the original enrolled Reception uploader preview their existing Before photo without broadening access.

**Architecture:** Reuse the verified workspace result from the existing photo request gate. The internal reception reader uses it only in place of the legacy literal role check, and still proves identity, visit scope, ownership and integrity twice.

**Tech Stack:** Python, Frappe, pytest.

**Spec:** `docs/superpowers/specs/2026-11-29-reception-own-before-preview-design.md`

## Global Constraints

Do not add a role, route, grant or feature flag. No request-supplied value may choose the mode. Preserve all existing proofs, denials, response headers, and legacy behavior. Use only synthetic `18093` for installed acceptance and deploy only committed, verified changes.

## Review Focus

Test another uploader, an unreadable visit, a privileged actor, unchanged legacy behavior, a payload trying to select the trusted mode, and consent or role changes between initial authorization and byte delivery.

### Task 1: Preserve and reuse enrolled REC authorization

**Files:** `frappe-apps/clinic_photos/clinic_photos/api/{photo_save,visit_photos}.py`, `frappe-apps/clinic_photos/clinic_photos/visit/reception_read.py`, its adjacent API/unit tests, and `frappe-apps/clinic_ui/clinic_ui/endpoints/production_read.py` and its current-actor unit test.

- [ ] Add regression cases for the above review focus and a successful enrolled REC uploader with `Healthcare Administrator` only.
- [ ] From `frappe-apps/clinic_photos`, run `PYTHONPATH=tests/unit:../clinic_ui PYTHONDONTWRITEBYTECODE=1 python3 -B -m pytest -q tests/unit/test_visit_reception_read.py tests/unit/test_visit_photos_api.py`; verify the new enrolled regressions fail before the code change.
- [ ] Use the existing server-only workspace result for enrolled preview. Add the original active attested grant to the enrolled reader proof. Before returning verified bytes, rerun production selection using current locked User/Has Role facts and compare native role sets. Then verify the current exact consent State with a `NOWAIT` locking read against the original grant. Preserve native document proof, deny enrolled failures without legacy fallback, and leave the legacy reader unchanged.
- [ ] Rerun both focused suites and the scoped diff check. Parent runs both Python app unit suites and reviews the permission-sensitive delta before committing.
- [ ] In a disposable repeatable-read database, pause the real read after its initial proof. Commit a consent revocation or replacement, a mapped role removal, or removal of a native read role on a second connection; then resume. Require denial without image bytes. Also prove unchanged success and current-state lock contention denial.
- [ ] Package only the verified photo fix for `18093`. With the ordinary Reception browser, confirm own uploaded photo renders without a new grant and unrelated actor or visit remains denied. Preserve data, sessions, and queued jobs. Record native and browser evidence separately.
