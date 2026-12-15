"""Internal preflight for linking an active practitioner to a proposed new User."""

from datetime import datetime

from clinic_ui.core import doctor_hours, owner_doctor_profile
from clinic_ui.core.text import is_valid_text
from clinic_ui.endpoints import owner_doctor_access, owner_doctor_finish
from clinic_ui.runtime import staff_creation_freshness


_PRACTITIONER = "Healthcare Practitioner"
_TABLE = "practitioner_schedules"
_CHILD = "Practitioner Service Unit Schedule"
_ATTACHMENT_KEYS = ("name", "parent", "parenttype", "parentfield", "schedule", "service_unit")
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


def _identifier(value):
    return is_valid_text(value) and value == value.strip()


def _attachments(frappe, doc):
    rows = getattr(doc, _TABLE, None)
    if not isinstance(rows, list):
        raise frappe.PermissionError
    tuples = {}
    for row in rows:
        _require_normal_doc(frappe, row, _CHILD)
        values = tuple(getattr(row, key, None) for key in _ATTACHMENT_KEYS)
        name, parent, parenttype, parentfield, schedule, unit = values
        parent_doc = getattr(row, "parent_doc", None)
        if (
            (parent, parenttype, parentfield) != (doc.name, _PRACTITIONER, _TABLE)
            or (parent_doc is not None and parent_doc is not doc)
            or not all(_identifier(value) for value in (name, schedule, unit))
            or name in tuples
        ):
            raise frappe.PermissionError
        tuples[name] = values
    return tuple(tuples.values())


def require_practitioner_link_current(gateway, doc, *, actor, sid, connection, company):
    """Veto linking unless the caller's exact preflight instance is in scope.

    Call on the same writer transaction, before any mutation. Caller supplies
    the verified single company and owns stock runtime and transaction continuity.
    """
    frappe = gateway.frappe
    _require_actor(frappe, actor, sid)
    if not _identifier(company) or not staff_creation_freshness.practitioner_link_writer_current(
        frappe, connection, actor, sid,
    ):
        raise frappe.PermissionError
    name = getattr(doc, "name", None)
    email = getattr(doc, "user_id", None)
    version = str(getattr(doc, "modified", None))
    if not _identifier(name) or not _identifier(email):
        raise frappe.PermissionError
    profile = _profile(frappe, doc, name, version)
    current = doctor_hours.exact_doc(frappe, _PRACTITIONER, name, lock=True)
    if current is doc or _profile(frappe, current, name, version) != profile or (
        getattr(current, "user_id", False) not in (None, "")
    ):
        raise frappe.PermissionError

    attachments = _attachments(frappe, doc)
    child_meta = frappe.get_meta(_CHILD)
    if child_meta.istable != 1 or child_meta.is_virtual != 0:
        raise frappe.PermissionError
    # Native hydration may normalize parent metadata or omit misfiled rows.
    # Compare to the bounded current raw range for this exact parent.
    try:
        raw = staff_creation_freshness.practitioner_link_attachment_rows(connection, name)
        persisted = [tuple(row[key] for key in _ATTACHMENT_KEYS) for row in raw]
        if sorted(attachments) != sorted(persisted):
            raise frappe.PermissionError
    except (AssertionError, frappe.PermissionError):
        raise
    except Exception as exc:
        raise frappe.PermissionError from exc

    department = profile[-1]
    if not _identifier(department):
        raise frappe.PermissionError
    targets = dict.fromkeys((
        (_PRACTITIONER, name), ("Medical Department", department), ("Company", company),
        *((doctype, target) for _, _, _, _, schedule, unit in attachments
          for doctype, target in (("Practitioner Schedule", schedule), ("Healthcare Service Unit", unit))),
    ))
    # Take the current exact row before the topology share lock; no lock upgrade.
    company_doc = doctor_hours.exact_doc(frappe, "Company", company, lock=True)
    if not staff_creation_freshness.practitioner_link_current(
        gateway, connection, actor, sid, targets=targets, company=company, attached=bool(attachments),
    ):
        raise frappe.PermissionError

    _require_actor(frappe, actor, sid)
    _require_native(frappe, _PRACTITIONER, current, "read", "write")
    _require_native(frappe, _PRACTITIONER, doc, "read", "write")
    doctor_hours._check_fields(frappe, _PRACTITIONER, _READ_FIELDS, "read", staging=True)
    doctor_hours._check_fields(frappe, _PRACTITIONER, _LINK, "write", staging=True)
    doctor_hours._check_fields(
        frappe, _PRACTITIONER, {_TABLE: doctor_hours._PRACTITIONER[_TABLE]}, "read", staging=True,
    )
    if owner_doctor_access.require_practitioner_department(frappe, doc, lock=True) != department:
        raise frappe.PermissionError
    if attachments:
        doctor_hours._check_fields(
            frappe, _CHILD, doctor_hours._ATTACHMENT, "read", _PRACTITIONER, staging=True,
        )
        doctor_hours._check_fields(
            frappe, "Healthcare Service Unit", {"company": doctor_hours._UNIT["company"]},
            "read", staging=True,
        )
        for row in doc.practitioner_schedules:
            _require_native(frappe, _CHILD, row, "read")
    doctor_hours._check_fields(frappe, "Company", {"is_group": ("Check", None)}, "read", staging=True)
    _require_native(frappe, "Company", company_doc, "read")
    if getattr(company_doc, "is_group", None) != 0:
        raise frappe.PermissionError
    for doctype, target in targets:
        if doctype in (_PRACTITIONER, "Medical Department", "Company"):
            continue
        linked = doctor_hours.exact_doc(frappe, doctype, target, lock=True)
        _require_native(frappe, doctype, linked, "read")
        if doctype == "Healthcare Service Unit" and getattr(linked, "company", None) != company:
            raise frappe.PermissionError
    grant = owner_doctor_finish._permission_insert_proposal(frappe, email, name, actor)
    _require_native(frappe, "User Permission", grant, "create")
    _require_actor(frappe, actor, sid)
    if (
        _profile(frappe, doc, name, version) != profile or doc.user_id != email
        or _attachments(frappe, doc) != attachments
        or not staff_creation_freshness.practitioner_link_writer_current(frappe, connection, actor, sid)
    ):
        raise frappe.PermissionError
