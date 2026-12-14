# Clinic UI: what can still block an authorized user?

Source checkpoint `a0dfc95`, not a live-site certification. Paths below are
relative to `frappe-apps/clinic_ui/clinic_ui/` unless noted. No change to
permissions or deployment is implied by this inventory.

## Findings

| Workflow | What the code checks beyond a role | Evidence |
| --- | --- | --- |
| Staff session | The selected production path checks a separate enrollment file, site, role mapping and secrets. Missing proof can deny access before a workspace is selected. | `endpoints/session.py:459-463`, `endpoints/production_read.py:54-80` |
| Reception booking | Advertising booking requires an explicit enable setting, safe appointment behavior and native create/read authority. | `endpoints/session.py:120-133` |
| Patient registration | A hardcoded sandbox site selects a separate path. Other sites take the ordinary branch; the literal is **not** a requirement that every clinic use that hostname. | `endpoints/session.py:491-519`, `endpoints/patient_registration_gate.py:27-31,213-225` |
| Owner | The staff surface checks the Manager workspace, fresh System Manager role and User read. Assignment also checks the configured owner account, site, setting, native access and separate marker. A Manager alone is not an Owner. | `endpoints/session.py:136-157`, `runtime/frappe_gateway.py:716-745`, `runtime/owner_assignment_site_policy.py:86-112` |
| Doctor onboarding | Finish checks that hooks have been reviewed for the same site. This is a deployment prerequisite, not a doctor permission. | `endpoints/owner_doctor_finish.py:1-40` |
| Doctor visit | The production linked draft request is denied unless its own switch is true. | `endpoints/linked_encounter.py:292-296` |
| Manager appointments | Exactly one company scope must match a separate configured company. Preserve company isolation even if the redundant input is removed. | `endpoints/manager_appointments.py:49-67` |
| Clinic Admin | Clinical master writes check an enable switch and matching site, plus fresh roles and CSRF. | `endpoints/clinical_master_forms.py:17-38` |
| Pharmacy | Purchase order draft capability requires an explicit switch and installation checks in addition to native create. | `endpoints/session.py:160-173` |
| Cashier | Appointment billing `review()` returns unavailable even after source checks. More grants cannot make this implementation issue an invoice. This finding is not about reading existing invoices. | `endpoints/cashier_appointment_billing.py:102-119` |

The repository's `deploy/clinic-site-template/manifest.json:27-37` labels
**all six** role mappings as UAT assumptions. Do not provision them as a
production permission set. In particular, an example Accounts User mapping
is not evidence that a cashier needs all accounting permissions.

Marker removal also affects photo workflow selection. Check the separate
`frappe-apps/clinic_photos/clinic_photos/visit/capture.py:29-30` and
`frappe-apps/clinic_photos/clinic_photos/api/photo_save.py:133-134` before
changing either the environment variable or production read setting.

## Do not confuse the two UI paths

- `app/src/transport/native/flag.ts:14-16` selects the native transport
  at build time. Check the deployed bundle before diagnosing missing actions.
- `proxy/src/capabilities.ts:186-203` starts read-only and can enable only
  photo upload, patient creation and encounter draft in this function.
  The `_active` argument is unused. This is **not** the capability source
  for native Frappe sessions. Owner staff management explicitly requires
  native mode (`app/src/features/owner-staff/access.ts:10-21`).
- One **active** role does not mean a user can hold only one Frappe role.
  `endpoints/production_read.py:107-133` derives eligible workspaces and
  validates the selection. Before selection, a multi-workspace user gets
  no active role or capabilities (`endpoints/session.py:469-477`).
  `app/src/transport/native/session.ts:189-198,233-249` validates these
  states. Test selection, switching and revocation; do not union all grants
  or remove workspace checks based on a UI role-count search.

## Payment and stock: trace the entry point first

- `endpoints/finance_write.py:1024-1026` dispatches to `_receive_native_payment`
  (`:901-925`), which uses `_write_authority` (`:219-240`), not the old
  shared SIT payment slot. Production selection still checks enrollment.
  Do not infer a one-payment quota from a legacy budget constant. The
  current path checks Payment Entry create/submit, the invoice and ledger
  reads. An advertised button is not proof that posting will succeed.
- `runtime/frappe_gateway.py:10507-10513` maps exact mode names Cash to
  Cash and Credit Card to Bank. `endpoints/payment_receipt.py:51` also
  checks these names. A differently named mode cannot be assumed usable
  just because it exists in the site. Qualify approved modes and accounts
  together, including receipt printing, before supporting other names.
- `endpoints/cashier_billing_handoff.py:157-165` reports a queue limit of
  50. This is a display boundary, not an invoice or payment quota.
- `endpoints/stock_write.py:164-195,358,418,498` keeps a separate guarded
  receive path. The enrolled transfer checks its own switch (`:525,558`).
  Do not infer the behavior of purchase-order receipts from stock transfer.
  `core/config.py:145-152,392-407` contains literal site restrictions for
  legacy writes; these are not global constraints on all native workflows.

## Reproduce the inventory count

From the repository root, count distinct quoted setting names, not uses:

```python
from pathlib import Path
import re

root = Path("frappe-apps/clinic_ui/clinic_ui")
text = "\n".join(p.read_text() for p in root.rglob("*.py"))
for suffix in ("enabled", "site"):
    names = set(re.findall(r"""["'](clinic_ui_\w+_""" + suffix + r""")["']""", text))
    print(suffix, len(names))
```

At this checkpoint: 26 `enabled`, 15 `site`. These include legacy code,
exclude dynamically assembled names and do not count active blockers.

## Acceptance criteria before deployment

- [ ] Document one supported installation profile. Derive the workspace from
  current Frappe roles; keep Owner distinct from Manager. Test revocation and
  direct endpoint denial as well as menu visibility.
- [ ] Separate sandbox paths from everyday workflows. Validate environment
  identity, hooks and configuration during installation and restart; prove
  a copied site cannot perform unintended actions before retiring any marker.
- [ ] Keep native document permissions, company scope, clinical privacy,
  financial reconciliation and duplicate prevention. Never resolve a missing
  feature by granting a broad role.
- [ ] Verify restart without temporary files and exercise all six roles on
  the authorized existing UAT site. Require a real linked synthetic invoice,
  separately confirmed receipt and ledger readback. Unit tests are not UAT.
