"""Native document lifecycle proof, NOT the Finish endpoint or HTTP authorization.

For isolated execution only, mount this integration directory read-only at
``apps/clinic_ui/clinic_ui/tests`` inside the disposable bench container, then
run via bench execute on that disposable site only:

    bench --site "$SITE" execute \
      clinic_ui.tests.test_owner_doctor_native_lifecycle.run

Before invocation, the bench owner must verify an internal-only network, fresh
volumes, blocked mail, no workers, and install this module as a read-only app
overlay. Set CLINIC_NATIVE_PROOF_SITE to the exact site name and
CLINIC_NATIVE_PROOF_ISOLATION to "disposable-internal-no-mail-no-workers".
Run this module's setup function first on that site. It creates only a synthetic
Owner, role and draft fixtures using native inserts. The tested writes themselves
run as the named Owner, never Administrator.

Missing or unsafe prerequisites return an explicit SKIP, not a passing test.
This checks real hooks and transactions; provisioning and full Finish gate,
published independent schedule, HTTP session/CSRF, and invitation are out of scope.
"""

import os

SITE = "clinic-onboarding-test-50900a5754.local"
OWNER = "synthetic-owner-50900a5754-r3@example.test"
EMAIL = "synthetic-doctor-50900a5754-r3@example.test"
ROLE = "Synthetic Doctor 50900a5754 r3"
FIRST_NAME = "SYNTH-Doctor-50900a5754-r3"
SCHEDULE = "SYNTH-Schedule-50900a5754-r3"


def _authorized_site(frappe):
    site = frappe.local.site
    return (site == SITE and site.startswith("clinic-onboarding-test-")
            and os.environ.get("CLINIC_NATIVE_PROOF_SITE") == site
            and os.environ.get("CLINIC_NATIVE_PROOF_ISOLATION")
            == "disposable-internal-no-mail-no-workers")


def setup():
    """Create fresh synthetic fixtures, exclusively on the specified bench."""
    import frappe

    if not _authorized_site(frappe):
        return _skip("exact disposable site identity and isolation attestation required")
    if frappe.in_test or frappe.flags.in_install:
        return _skip("native asynchronous hooks must not run in Frappe test/install mode")
    if (frappe.db.exists("User", OWNER) or frappe.db.exists("User", EMAIL)
            or frappe.db.exists("Role", ROLE)
            or frappe.db.exists("Practitioner Schedule", SCHEDULE)
            or frappe.db.exists("Healthcare Practitioner", {"first_name": FIRST_NAME})):
        return _skip("synthetic fixture names are not fresh")
    frappe.set_user("Administrator")
    mail_before = frappe.db.count("Email Queue")
    try:
        frappe.get_doc({"doctype": "Role", "role_name": ROLE, "desk_access": 1}).insert()
        frappe.get_doc({
            "doctype": "User", "email": OWNER, "first_name": "Synthetic",
            "last_name": "Owner", "enabled": 1, "user_type": "System User",
            "send_welcome_email": 0, "roles": [
                {"role": "System Manager"}, {"role": "Physician"},
                {"role": "Healthcare Administrator"},
            ],
        }).insert()
        frappe.get_doc({
            "doctype": "Practitioner Schedule", "schedule_name": SCHEDULE,
            "disabled": 1, "allow_video_conferencing": 0,
        }).insert()
        doctor = frappe.get_doc({
            "doctype": "Healthcare Practitioner", "first_name": FIRST_NAME,
            "status": "Disabled",
            "practitioner_schedules": [{"schedule": SCHEDULE}],
        }).insert()
        if doctor.first_name != FIRST_NAME:
            raise AssertionError("unexpected synthetic practitioner identity")
        if frappe.db.count("Email Queue") != mail_before:
            raise AssertionError("fixture setup unexpectedly queued mail")
        frappe.db.commit()
    except Exception:
        frappe.db.rollback()
        raise
    print("PASS synthetic native fixtures created; Owner contact job may be queued")
    return {"status": "PASS", "scope": "fixture setup only"}


def _contact_callbacks(manager, email):
    matches = []
    for callback in manager._functions:
        cells = callback.__closure__ or ()
        for cell in cells:
            value = cell.cell_contents
            if not isinstance(value, dict):
                continue
            user = value.get("kwargs", {}).get("user")
            if (value.get("method") == "frappe.core.doctype.user.user.create_contact"
                    and getattr(user, "name", None) == email):
                matches.append(callback)
    return matches


def _skip(reason):
    print("SKIP native lifecycle: " + reason)
    return {"status": "SKIP", "reason": reason}


def run():
    import frappe
    from frappe.utils.background_jobs import get_queue

    site = frappe.local.site
    if not _authorized_site(frappe):
        return _skip("exact disposable site identity and isolation attestation required")
    fixture = {
        "owner": OWNER, "doctor_role": ROLE, "email": EMAIL,
        "practitioner": frappe.db.get_value("Healthcare Practitioner", {"first_name": FIRST_NAME}, "name"),
        "schedule": SCHEDULE,
    }
    keys = {"owner", "doctor_role", "practitioner", "schedule", "email"}
    if (not isinstance(fixture, dict) or set(fixture) != keys
            or any(not isinstance(fixture[k], str) or not fixture[k] for k in keys)
            or not fixture["owner"].endswith("@example.test")
            or not fixture["email"].endswith("@example.test")
            or not fixture["schedule"].startswith("SYNTH-")
            or fixture["owner"] == fixture["email"]):
        return _skip("fresh synthetic owner, doctor, practitioner and schedule fixture required")
    if frappe.in_test or frappe.flags.in_install:
        return _skip("native asynchronous hooks must not run in Frappe test/install mode")

    owner, role = fixture["owner"], fixture["doctor_role"]
    email, practitioner_name = fixture["email"], fixture["practitioner"]
    if not frappe.db.exists("User", owner) or not frappe.db.exists("Role", role):
        return _skip("named Owner or doctor Role is not provisioned")
    if any(word in role.casefold() for word in ("admin", "manager", "system")):
        return _skip("doctor Role must not be an administrative role")
    if "System Manager" not in frappe.get_roles(owner):
        return _skip("named Owner lacks System Manager role")
    frappe.set_user(owner)
    if (not frappe.has_permission("User", "create", user=owner)
            or not frappe.has_permission("Healthcare Practitioner", "write", user=owner)
            or not frappe.has_permission("Healthcare Practitioner", "read", user=owner)
            or not frappe.has_permission("Practitioner Schedule", "read", user=owner)):
        return _skip("named Owner lacks native document permissions")
    if not frappe.db.exists("Healthcare Practitioner", practitioner_name):
        return _skip("synthetic practitioner fixture missing")
    practitioner = frappe.get_doc("Healthcare Practitioner", practitioner_name)
    practitioner.check_permission("read")
    practitioner.check_permission("write")
    if (practitioner.first_name != FIRST_NAME
            or frappe.db.count("Healthcare Practitioner", {"first_name": FIRST_NAME}) != 1
            or practitioner.user_id or len(practitioner.practitioner_schedules) != 1
            or practitioner.practitioner_schedules[0].schedule != fixture["schedule"]):
        return _skip("practitioner is not a fresh single-schedule draft")
    schedule = frappe.get_doc("Practitioner Schedule", fixture["schedule"])
    schedule.check_permission("read")
    if schedule.disabled != 1:
        return _skip("source schedule is not disabled")
    if (frappe.db.exists("User", email)
            or frappe.db.exists("User Permission", {"user": email})
            or frappe.db.exists("Contact", {"user": email})):
        return _skip("synthetic target identity is not fresh")
    if len(frappe.db.after_commit):
        return _skip("after_commit queue is not initially empty")

    queue = get_queue("default")
    email_queue_count = frappe.db.count("Email Queue")
    original_status = practitioner.status

    def contact_jobs():
        result = []
        for job in queue.get_jobs():
            args = job.kwargs
            user = args.get("kwargs", {}).get("user")
            if (args.get("site") == site
                    and args.get("method") == "frappe.core.doctype.user.user.create_contact"
                    and getattr(user, "name", None) == email):
                result.append(job)
        return result

    if contact_jobs():
        return _skip("target already has a queued Contact job")

    def write_documents():
        user = frappe.get_doc({
            "doctype": "User", "email": email, "first_name": "Synthetic",
            "last_name": "Doctor", "enabled": 1, "user_type": "System User",
            "send_welcome_email": 0, "roles": [{"role": role}],
        })
        user.insert()
        doctor = frappe.get_doc("Healthcare Practitioner", practitioner_name)
        doctor.user_id = email
        doctor.status = "Active"
        doctor.save()
        return doctor

    # A full rollback must discard writes AND the native deferred Contact job.
    try:
        write_documents()
        assert frappe.db.exists("User", email)
        assert frappe.db.exists("Has Role", {"parent": email, "role": role})
        assert frappe.db.exists("User Permission", {
            "user": email, "allow": "Healthcare Practitioner", "for_value": practitioner_name,
        })
        assert len(_contact_callbacks(frappe.db.after_commit, email)) == 1
    finally:
        frappe.db.rollback()
    assert not frappe.db.exists("User", email)
    assert not frappe.db.exists("Has Role", {"parent": email, "role": role})
    assert not frappe.db.exists("User Permission", {"user": email})
    restored = frappe.get_doc("Healthcare Practitioner", practitioner_name)
    assert not restored.user_id and restored.status == original_status
    assert restored.practitioner_schedules[0].schedule == fixture["schedule"]
    assert not _contact_callbacks(frappe.db.after_commit, email)
    assert not contact_jobs()
    assert frappe.db.count("Email Queue") == email_queue_count

    # Commit proves native effects and classifies the allowed Contact background
    # job. Workers must remain stopped; the job itself is deliberately not run.
    try:
        write_documents()
        assert len(_contact_callbacks(frappe.db.after_commit, email)) == 1
        frappe.db.commit()
    except Exception:
        frappe.db.rollback()
        raise
    assert frappe.db.exists("User", email)
    assert frappe.db.count("Has Role", {"parent": email, "role": role}) == 1
    assert frappe.db.count("User Permission", {
        "user": email, "allow": "Healthcare Practitioner", "for_value": practitioner_name,
    }) == 1
    saved = frappe.get_doc("Healthcare Practitioner", practitioner_name)
    assert saved.user_id == email and saved.status == "Active"
    assert len(saved.practitioner_schedules) == 1
    assert saved.practitioner_schedules[0].schedule == fixture["schedule"]
    assert frappe.get_doc("Practitioner Schedule", fixture["schedule"]).disabled == 1
    assert frappe.db.count("Email Queue") == email_queue_count
    assert len(contact_jobs()) == 1
    assert not frappe.db.exists("Contact", {"user": email})
    print("PASS native document lifecycle: rollback, scope, no mail, deferred Contact job")
    return {"status": "PASS", "scope": "native document lifecycle only"}


def run_fixture_contact():
    """Execute only this test's one queued native Contact job, without a worker."""
    import smtplib
    from unittest.mock import patch

    import frappe
    from frappe.utils.background_jobs import get_queue

    if not _authorized_site(frappe):
        return _skip("exact disposable site identity and isolation attestation required")
    if not frappe.db.exists("User", EMAIL):
        return _skip("committed synthetic doctor fixture is missing")
    existing = frappe.get_all("Contact", filters={"user": EMAIL}, pluck="name")
    queue = get_queue("default")
    jobs = []
    for job in queue.get_jobs():
        args = job.kwargs
        user = args.get("kwargs", {}).get("user")
        if (args.get("site") == SITE
                and args.get("method") == "frappe.core.doctype.user.user.create_contact"
                and getattr(user, "name", None) == EMAIL
                and args.get("user") == OWNER):
            jobs.append(job)

    def validate_contact(contacts):
        assert len(contacts) == 1
        contact = frappe.get_doc("Contact", contacts[0])
        assert not contact.google_contacts and not contact.google_contacts_id
        assert not contact.sync_with_google_contacts and not contact.pulled_from_google_contacts
        assert not contact.phone and not contact.mobile_no and not contact.phone_nos
        assert sum(1 for row in contact.email_ids if row.email_id == EMAIL) == 1

    if existing:
        # Never replay an already materialized Contact.
        validate_contact(existing)
        print("RECONCILED native Contact: one matching record; no job replay")
        return {"status": "RECONCILED", "queued_fixture_jobs": len(jobs),
                "historical_mail_attempts": "unknown"}
    if len(jobs) != 1:
        return _skip("exactly one fixture-owned queued Contact job required")

    mail_before = frappe.db.count("Email Queue")
    attempts = []

    def blocked(*args, **kwargs):
        attempts.append("blocked")
        raise RuntimeError("outbound mail disabled for isolated proof")

    job = jobs[0]
    # No unrestricted worker is started. Removing just this job before execution
    # makes a failed/ambiguous attempt non-replayable without reconciliation.
    if queue.remove(job) != 1:
        raise AssertionError("fixture Contact job was not uniquely removed from queue")
    with patch.object(frappe, "sendmail", blocked), \
            patch.object(smtplib, "SMTP", blocked), \
            patch.object(smtplib, "SMTP_SSL", blocked):
        job.perform()
    # Native execute_job destroys its Frappe context; reconnect for readback.
    frappe.init(site=SITE, force=True)
    frappe.connect()
    contacts = frappe.get_all("Contact", filters={"user": EMAIL}, pluck="name")
    validate_contact(contacts)
    assert frappe.db.count("Email Queue") == mail_before
    assert not attempts
    job.delete()
    print("PASS single native Contact job: one Contact, no Google/phone, no mail attempts")
    return {"status": "PASS", "scope": "one synthetic native Contact job only"}
