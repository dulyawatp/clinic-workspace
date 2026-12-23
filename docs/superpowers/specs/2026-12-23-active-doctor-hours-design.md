# Active doctor hours

Clinic Admin and an authorized Owner use the existing staff workspace to find an active practitioner by name, choose a service unit and attached schedule, review weekly hours, and confirm a new recurring interval. The first change adds Wednesday without replacing Friday 17:00–18:00. This is a weekly schedule, not a one-day exception.

## Approaches

Extend an enabled, unshared native Practitioner Schedule in place. Changing the disabled-practitioner onboarding flow would risk modifying account setup. Replacing schedules or moving booked appointments is outside this pass. Existing rows, links and appointments must remain intact. Changes that shorten or delete existing hours need separate appointment-impact handling.

## Authority and correctness

Reception on this site uses Marley's `get_availability_data` and native Patient Appointment creation. The existing Friday window has duration 30 minutes and maximum 2. Preserve that model; the separate restricted-practitioner path requires zero maximum and is not this site's booking flow.

The approved UAT target is the existing synthetic Clinic Admin only. Preserve System Manager and Item Manager; add Healthcare Administrator and Clinic Clinical Master Maintainer through the existing staff role editor. No new role, site-wide mapping, or automatic grant to all admins.

Native access extends beyond Clinic UI. Healthcare Administrator maps to Reception and includes schedule, service unit, appointment and Medication Request management including deletion. The maintainer role includes practitioner read/write (including contact and fee details), lab template and price creation. Do not add Patient Reader, Patient Creator, Physician, Pharmacy, Cashier or Manager. Verify effective rights rather than equating a role name with access to patient records.

Use native permissions, validation, timestamp checking, save and audit. Check for shared schedules, stale selection, invalid capacity and overlapping slots across the practitioner's schedules. Never auto-select an ambiguous doctor or automatically resend an uncertain save. Preserve the original onboarding path. No Core changes, SQL, custom locks or permission bypass.

An existing Clinic Admin who holds the maintainer role must be able to relinquish it after System Manager is removed. When removing Item Manager, explicitly remove the maintainer first or in the same save. Never silently remove it or leave an administrator's grant stranded outside the editor. This transition does not change the rights of existing non-ADM holders.

## UAT proof

Preserve existing slot identities, order and scheduling values. A native save can refresh child `modified` and `modified_by`; retain these audit updates. Appointment revisions, by contrast, must not change.

Only the existing site at 127.0.0.1:18093. Back up and verify checksums before changes. Compare existing schedule rows, links and appointments before and after the single confirmed addition. Verify the new slot in Reception and the doctor's view. Use a separate synthetic visit for certificate testing, never the December 25 race fixtures.
