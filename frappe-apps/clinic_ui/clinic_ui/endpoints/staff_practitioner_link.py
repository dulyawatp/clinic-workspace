"""Internal preflight for linking an active practitioner to a proposed new User."""

from datetime import datetime

from clinic_ui.core import doctor_hours, owner_doctor_profile
from clinic_ui.core.text import is_valid_text
from clinic_ui.endpoints import owner_doctor_access, owner_doctor_finish


_PRACTITIONER = "Healthcare Practitioner"
_LINK = {"user_id": doctor_hours._PRACTITIONER["user_id"]}
_READ_FIELDS = {
    key: owner_doctor_profile._PRACTITIONER[key]
    for key in ("first_name", "last_name", "practitioner_name", "status", "user_id")
}
_BYPASS_FLAGS = (
    "ignore_permissions", "ignore_validate", "ignore_links", "ignore_mandatory",
    "ignore_validate_update_after_submit",
)


def _require_actor(frappe, actor, sid):
    if (
        not is_valid_text(actor) or actor in ("Administrator", "Guest")
        or not is_valid_text(sid)
        or (frappe.session.user, frappe.session.sid) != (actor, sid)
        or any(frappe.flags.get(flag) for flag in ("in_install", "in_patch", "in_migrate", "in_import"))
    ):
        raise frappe.PermissionError


def _require_normal_doc(frappe, doc, doctype):
    flags = getattr(doc, "flags", None)
    if (getattr(doc, "doctype", None) != doctype or not isinstance(flags, dict)
            or any(flags.get(flag) for flag in _BYPASS_FLAGS)):
        raise frappe.PermissionError


def _require_native(frappe, doctype, doc, *rights):
    _require_normal_doc(frappe, doc, doctype)
    if any(not doctor_hours._native_allowed(frappe, doctype, right, doc) for right in rights):
        raise frappe.PermissionError


def _profile(frappe, doc, name, version):
    _require_normal_doc(frappe, doc, _PRACTITIONER)
    modified = getattr(doc, "modified", None)
    first = getattr(doc, "first_name", None)
    last = getattr(doc, "last_name", None)
    full_name = getattr(doc, "practitioner_name", None)
    department = getattr(doc, "department", None)
    if (
        doc.name != name or doc.is_new() or getattr(doc, "docstatus", None) != 0
        or getattr(doc, "status", None) != "Active"
        or not isinstance(modified, (datetime, str)) or str(modified) != version
        or not is_valid_text(first, 140)
        or (last not in (None, "") and not is_valid_text(last, 140))
        or full_name != (f"{first} {last}" if last else first)
    ):
        raise frappe.PermissionError
    return first, last, full_name, department


def preflight_practitioner_link(frappe, practitioner_name, expected_modified, email, *, actor, sid):
    """Return the locked native instance with only its User link proposed.

    Caller supplies a verified session and canonical new-User email. Caller
    owns current role/User/Company and child-scope proofs, all transaction
    fences and any write/effect verification. This does not query User rows.
    """
    _require_actor(frappe, actor, sid)
    if (
        any(not is_valid_text(value, 140) or value != value.strip()
            for value in (practitioner_name, expected_modified, email))
        or email != email.lower() or email.count("@") != 1 or "," in email
        or frappe.utils.validate_email_address(email) != email
    ):
        raise frappe.PermissionError

    doc = doctor_hours.exact_doc(frappe, _PRACTITIONER, practitioner_name, lock=True)
    _require_actor(frappe, actor, sid)
    _require_native(frappe, _PRACTITIONER, doc, "read", "write")
    doctor_hours._check_fields(frappe, _PRACTITIONER, _READ_FIELDS, "read", staging=True)
    doctor_hours._check_fields(frappe, _PRACTITIONER, _LINK, "write", staging=True)
    department = owner_doctor_access.require_practitioner_department(frappe, doc, lock=True)
    profile = _profile(frappe, doc, practitioner_name, expected_modified)
    original_user = getattr(doc, "user_id", False)
    if original_user not in (None, "") or profile[-1] != department:
        raise frappe.PermissionError

    _require_actor(frappe, actor, sid)
    doc.user_id = email
    try:
        _require_native(frappe, _PRACTITIONER, doc, "read", "write")
        _require_actor(frappe, actor, sid)
        grant = owner_doctor_finish._permission_insert_proposal(frappe, email, practitioner_name, actor)
        _require_actor(frappe, actor, sid)
        _require_native(frappe, "User Permission", grant, "create")
        _require_actor(frappe, actor, sid)
        if _profile(frappe, doc, practitioner_name, expected_modified) != profile or doc.user_id != email:
            raise frappe.PermissionError
    except Exception:
        doc.user_id = original_user
        raise
    return doc
