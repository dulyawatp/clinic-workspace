# Cashier Customer Read Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Provision all base Cashiers with native Customer Read.

**Architecture:** Use the existing role reconciler and Owner qualification check. Accept the old definition during rollout, but do not certify it as fully provisioned.

**Tech Stack:** Python, Frappe, pytest.

**Spec:** docs/superpowers/specs/2026-12-24-cashier-customer-read-design.md

## Global Constraints

No changes to memberships, selector, catalog, transaction logic, native Core or patient access.

## Review Focus

Old sites, clean installations, duplicate rights, hidden overlays and extra privileges.

### Task 1: Provision base permissions

- [ ] In `deploy/clinic-site-template/test_provision_clinic_roles.py`, test new sites, the exact two-read upgrade, no-op second run and conflicting rows. Verify RED with `python3 -m pytest -q deploy/clinic-site-template/test_provision_clinic_roles.py`.
- [ ] Update `provision_clinic_roles.py` and its README; apply only the missing Customer Read on a verified upgrade. Repeat tests for GREEN.

### Task 2: Keep staff provisioning available

- [ ] In `frappe-apps/clinic_ui/tests/unit/test_owner_cashier_role_gate.py`, verify old and new exact roles and reject extra rights. Verify RED with `python3 -m pytest -q frappe-apps/clinic_ui/tests/unit/test_owner_cashier_role_gate.py`.
- [ ] Update `frappe-apps/clinic_ui/clinic_ui/runtime/frappe_gateway.py` qualification. Repeat tests for GREEN.
- [ ] Review the complete change, run backend and site-template suites with `PYTHONPATH=frappe-apps/clinic_ui:deploy/clinic-site-template`, and verify a read-only site plan before deployment.
