# Visit payment failure logging Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Distinguish uncertain visit payment failures without sensitive logs.

**Architecture:** Use the existing native logger pattern from `runtime/owner_assignment_gateway.py`. Preserve the failure stage before the gateway translates native exceptions.

**Tech Stack:** Python, Frappe, pytest.

**Spec:** docs/superpowers/specs/2026-12-24-payment-failure-logging-design.md

## Global Constraints

Permanent backend code only. No request enrichment, sensitive data, dynamic class names, tracebacks, additional writes, retries, permission or client contract changes. No live operations.

## Review Focus

Insert vs submit; readback vs commit; exceptions after commit; hostile exception text and type names; logger failure including rollback failure.

### Task 1: Safe visit payment failure stages

**Files:** Under `frappe-apps/clinic_ui/`, modify `clinic_ui/endpoints/finance_write.py`, `clinic_ui/runtime/frappe_gateway.py`, `tests/unit/test_visit_settlement.py` and as needed `tests/unit/test_visit_payment_bank_link.py`. A small shared helper under `clinic_ui/runtime/` is allowed.

**Interfaces:** Keep `receive_payment` and `create_native_payment_entry` signatures. Emit one best-effort error per uncertain failure, fixed module `clinic_ui_payment`, `with_more_info=False, allow_site=False`, fixed stage and allowlisted category, unknown fallback. Retain `WriteUncertain` semantics. Do not log successes or ordinary refusals.

- [ ] Add tests with actual visit flow and native gateway doubles. Assert exact logger calls, no raw values, unchanged HTTP 409 `WRITE_UNCERTAIN`, rollback semantics and no repeat on logger failure. Distinguish review, destination, insert, submit, verification, commit, post-commit response and escaping rollback failures.
- [ ] Run `cd frappe-apps/clinic_ui && python3 -m pytest -q tests/unit/test_visit_settlement.py tests/unit/test_visit_payment_bank_link.py`; verify missing logs fail.
- [ ] Implement fixed stages and safe classification without formatting exception or request data. Keep logging failure isolated.
- [ ] Repeat focused tests, require green. Parent verifies backend suite and independent review before push.
- [ ] Commit only scoped files with `git commit -m "feat(cashier): log safe visit payment failure stages"`.
