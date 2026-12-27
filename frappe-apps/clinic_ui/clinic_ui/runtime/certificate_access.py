"""Native read-only shares and exact, create-only cashier roster."""

from clinic_ui.core import config, policy
from clinic_ui.core.owner_clinic_role_assignment import DOCTOR_PRODUCTION_ROLE
from clinic_ui.core.text import is_wire_safe_text
from clinic_ui.runtime import certificate_formats as formats, staff_access
from clinic_ui.runtime.certificate_publication import PUBLICATION_FIELDS, check_name, publication_item
from clinic_ui.runtime.doctor_billing_handoff_source import _recipient_evidence

_NOTE_TYPE = "Clinical Note Type"
_CERTIFICATE = "Medical Certificate"
_GROUP_TYPE = "User Group"
_GROUP = "Clinic Cashier"
_MEMBERS = "user_group_members"
_MEMBER_TYPE = "User Group Member"
_FOLLOW = "follow_shared_documents"
_READ_ONLY = {"read": 1, "write": 0, "submit": 0, "share": 0, "everyone": 0}


class OperationConflict(Exception):
    pass


class UnverifiedAccess(Exception):
    pass


def _company(gateway):
    company = staff_access.single_company(gateway)
    if not is_wire_safe_text(company):
        raise UnverifiedAccess
    return company


def _direct_roles(gateway, code):
    mapping = config._role_map(gateway.setting("clinic_ui_production_role_map"))
    roles = dict(mapping or ()).get(code, ())
    if code == "DOC":
        roles = (DOCTOR_PRODUCTION_ROLE,) if DOCTOR_PRODUCTION_ROLE in roles else ()
    if not roles:
        raise UnverifiedAccess
    return roles


def _read(gateway, doctype, name):
    try:
        doc = gateway.frappe.get_doc(doctype, name)
    except gateway.frappe.DoesNotExistError:
        return None
    gateway._clinical_master_permission(doctype, "read", doc)
    if doc.get("doctype") != doctype or doc.get("name") != name:
        raise UnverifiedAccess
    return doc


def _field_authority(gateway, doctype, field, permission, fieldtype, options, *, parenttype=None):
    """Check table and child fields outside the scalar field projection."""
    f = gateway.frappe
    meta = f.get_meta(doctype)
    definition = meta.get_field(field)
    user = f.session.user
    if (
        definition is None or definition.fieldtype != fieldtype or definition.options != options
        or type(definition.permlevel) is not int or definition.permlevel < 0
        or (parenttype is not None and meta.istable != 1)
        or not gateway._staff_fields_authorized(
            doctype, permission, (field,), user=user, parenttype=parenttype,
        )
    ):
        raise f.PermissionError
    # Native insert strips higher-level values if their write level is missing.
    if permission == "create" and definition.permlevel > 0 and (
        definition.permlevel not in meta.get_permlevel_access("write", user=user, parenttype=parenttype)
    ):
        raise f.PermissionError


def _child_value(row, doctype, parenttype, parent, parentfield, field):
    if (
        row.get("doctype") != doctype or row.get("parenttype") != parenttype
        or row.get("parent") != parent or row.get("parentfield") != parentfield
        or not is_wire_safe_text(row.get(field))
    ):
        raise UnverifiedAccess
    return row.get(field)


def _eligible_user(gateway, name, roles, *, doctor=False):
    f = gateway.frappe
    if name == "Administrator" or policy._is_denied_identity(name):
        raise f.ValidationError
    fields = ("enabled", "user_type", _FOLLOW) if doctor else ("enabled", "user_type")
    formats._require(gateway, "User", "read", fields)
    _field_authority(gateway, "User", "roles", "read", "Table", "Has Role")
    _field_authority(gateway, "Has Role", "role", "read", "Link", "Role", parenttype="User")
    user = _read(gateway, "User", name)
    if user is None or user.get("enabled") != 1 or user.get("user_type") != "System User":
        raise f.ValidationError
    rows = user.get("roles")
    if not isinstance(rows, list):
        raise UnverifiedAccess
    if not set(roles).intersection(
        _child_value(row, "Has Role", "User", name, "roles", "role") for row in rows
    ):
        raise f.ValidationError
    return user


def _exact_share(row, doctype, name, doctor, additional_checks):
    return (
        is_wire_safe_text(row.get("name")) and row.get("share_doctype") == doctype
        and row.get("share_name") == name and row.get("user") == doctor
        and all(row.get(field) == value for field, value in _READ_ONLY.items())
        and all(row.get(field) in (None, 0) for field in additional_checks)
    )


def _share_name(native_share, doctype, name, doctor, additional_checks):
    rows = native_share.get_users(doctype, name)
    if not isinstance(rows, list):
        raise UnverifiedAccess
    everyone = native_share.get_share_name(doctype, name, doctor, 1)
    named = native_share.get_share_name(doctype, name, doctor, 0)
    if everyone or any(row.get("everyone") == 1 for row in rows):
        raise OperationConflict
    users = set()
    target = None
    for row in rows:
        user = row.get("user")
        if (
            not is_wire_safe_text(user) or not is_wire_safe_text(row.get("name"))
            or row.get("share_doctype") != doctype or row.get("share_name") != name
            or row.get("everyone") != 0
        ):
            raise UnverifiedAccess
        if user in users:
            raise OperationConflict
        users.add(user)
        if user == doctor:
            if not _exact_share(row, doctype, name, doctor, additional_checks):
                raise OperationConflict
            target = row.get("name")
    if target != named:
        raise UnverifiedAccess
    return target


def _targets(gateway, name, print_format):
    f = gateway.frappe
    formats._require(gateway, _NOTE_TYPE, "read", ("clinical_note_type",))
    note_type = _read(gateway, _NOTE_TYPE, _CERTIFICATE)
    if note_type is None or note_type.get("clinical_note_type") != _CERTIFICATE:
        raise f.ValidationError
    targets = ((formats._DOCTYPE, name, print_format), (_NOTE_TYPE, _CERTIFICATE, note_type))
    for doctype, _, doc in targets:
        gateway._clinical_master_permission(doctype, "share", doc)
    return targets


def _share_targets(gateway, doctor, user, name, targets):
    # Frappe also stores custom permission types as DocShare checkboxes.
    additional_checks = {
        field.fieldname for field in gateway.frappe.get_meta("DocShare").fields if field.fieldtype == "Check"
    }.difference(_READ_ONLY, {"notify_by_email"})
    from frappe import share as native_share

    expected = {
        (doctype, docname): _share_name(native_share, doctype, docname, doctor, additional_checks)
        for doctype, docname, _ in targets
    }
    for (doctype, docname), existing in expected.items():
        if existing is not None:
            continue
        # add_docshare can follow the document even with notification disabled.
        if user.get(_FOLLOW) != 0 or gateway.frappe.get_cached_value("User", doctor, _FOLLOW) != 0:
            raise gateway.frappe.ValidationError
        receipt = native_share.add_docshare(
            doctype, docname, user=doctor, read=1, write=0, submit=0, share=0, everyone=0, notify=0,
        )
        if receipt.get("doctype") != "DocShare" or not _exact_share(
            receipt, doctype, docname, doctor, additional_checks,
        ):
            raise UnverifiedAccess
        expected[doctype, docname] = receipt.get("name")
    try:
        actual = {key: _share_name(native_share, *key, doctor, additional_checks) for key in expected}
    except gateway.frappe.PermissionError:
        raise
    except Exception as exc:
        raise UnverifiedAccess from exc
    if actual != expected:
        raise UnverifiedAccess
    return {"doctor": doctor, "format": name, "shared": True}


def share_format(gateway, doctor, name, requested_config):
    _company(gateway)
    user = _eligible_user(gateway, doctor, _direct_roles(gateway, "DOC"), doctor=True)
    formats._require(gateway, formats._DOCTYPE, "read", formats._FIELDS)
    print_format = _read(gateway, formats._DOCTYPE, name)
    if print_format is None or formats._item(print_format.as_dict()) != {
        "name": name, "config": requested_config,
    }:
        raise OperationConflict
    targets = _targets(gateway, name, print_format)
    return _share_targets(gateway, doctor, user, name, targets)


def share_layout(gateway, doctor, name, modified):
    f = gateway.frappe
    try:
        check_name(name)
    except ValueError:
        raise f.ValidationError from None
    if not is_wire_safe_text(modified, 80):
        raise f.ValidationError
    _company(gateway)
    user = _eligible_user(gateway, doctor, _direct_roles(gateway, "DOC"), doctor=True)
    formats._refresh_permissions(gateway, formats._DOCTYPE, _NOTE_TYPE)
    formats._require(gateway, formats._DOCTYPE, "read", PUBLICATION_FIELDS)
    print_format = _read(gateway, formats._DOCTYPE, name)
    item = publication_item(print_format) if print_format is not None else None
    if item is None or item["name"] != name or item["modified"] != modified:
        raise OperationConflict
    targets = _targets(gateway, name, print_format)
    return _share_targets(gateway, doctor, user, name, targets)


def _roster(doc):
    rows = doc.get(_MEMBERS)
    if not isinstance(rows, list):
        raise UnverifiedAccess
    return sorted(
        _child_value(row, _MEMBER_TYPE, _GROUP_TYPE, _GROUP, _MEMBERS, "user") for row in rows
    )


def create_cashier_group(gateway, members):
    f = gateway.frappe
    company = _company(gateway)
    roles = _direct_roles(gateway, "CAS")
    for member in members:
        _eligible_user(gateway, member, roles)
        if _recipient_evidence(gateway, member, company) != {
            "authorized": True, "user": member, "role_code": "CAS",
            "company": company, "site": gateway.site,
        }:
            raise f.ValidationError
    _field_authority(gateway, _GROUP_TYPE, _MEMBERS, "read", "Table MultiSelect", _MEMBER_TYPE)
    _field_authority(gateway, _MEMBER_TYPE, "user", "read", "Link", "User", parenttype=_GROUP_TYPE)
    existing = _read(gateway, _GROUP_TYPE, _GROUP)
    if existing is not None:
        if _roster(existing) != members:
            raise OperationConflict
        return {"group": _GROUP, "members": members}
    if f.get_meta(_GROUP_TYPE).autoname != "Prompt":
        raise UnverifiedAccess
    _field_authority(gateway, _GROUP_TYPE, _MEMBERS, "create", "Table MultiSelect", _MEMBER_TYPE)
    _field_authority(gateway, _MEMBER_TYPE, "user", "create", "Link", "User", parenttype=_GROUP_TYPE)
    doc = f.get_doc({
        "doctype": _GROUP_TYPE, "name": _GROUP, _MEMBERS: [{"user": member} for member in members],
    })
    doc.check_permission("create")
    try:
        doc.insert()
    except f.DuplicateEntryError as exc:
        raise OperationConflict from exc
    try:
        saved = _read(gateway, _GROUP_TYPE, _GROUP)
        if (
            doc.get("doctype") != _GROUP_TYPE or doc.get("name") != _GROUP
            or _roster(doc) != members or saved is None or _roster(saved) != members
        ):
            raise UnverifiedAccess
    except (f.PermissionError, UnverifiedAccess):
        raise
    except Exception as exc:
        raise UnverifiedAccess from exc
    return {"group": _GROUP, "members": members}
