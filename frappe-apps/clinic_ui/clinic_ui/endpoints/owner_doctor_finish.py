"""Bounded practitioner-first Finish; enabled source schedules are unsupported.

Finish requires a site-bound reviewed-hooks marker. The caller is the current
member of the strictly selected workspace; company and the one native DOC role
come from that verified context and each caller's own native authority.
"""

import hashlib
import hmac
import json
from decimal import Decimal

from clinic_ui.core import doctor_hours, owner_doctor_profile
from clinic_ui.core.owner_clinic_role_assignment import PROTECTED_ROLE_NAMES
from clinic_ui.endpoints import owner_doctor_access, owner_doctor_reuse
from clinic_ui.runtime import staff_access
from clinic_ui.runtime.staff_creation_freshness import doctor_finish_current, staff_creation_current


_PROTECTED_DOC_ROLES = frozenset(
    role.casefold() for role in PROTECTED_ROLE_NAMES |
    {"All", "Guest", "Desk User", "Workspace Manager", "Stock Manager"}
)

_PERMISSION_FIELDS = {
    "user": ("Link", "User"), "allow": ("Link", "DocType"), "for_value": ("Dynamic Link", "allow"),
    "is_default": ("Check", None), "applicable_for": ("Link", "DocType"),
    "apply_to_all_doctypes": ("Check", None), "hide_descendants": ("Check", None),
}


def _reuse_qualified(gateway):
    """Separate site attestation: installed practitioner and User Permission hooks
    do not commit early or write source schedules or reverse links."""
    prefix = "clinic_ui_owner_doctor_finish_reuse"
    return (gateway.setting(prefix + "_enabled") is True
            and gateway.setting(prefix + "_site") == gateway.site
            and gateway.setting(prefix + "_hooks_reviewed_site") == gateway.site)


def _gate(gateway, csrf=None, write=False, reuse=False, allow_unqualified=False):
    prefix = "clinic_ui_owner_doctor_finish"
    if gateway.setting(prefix + "_hooks_reviewed_site") != gateway.site:
        gateway.deny()
    if reuse and not allow_unqualified and not _reuse_qualified(gateway):
        gateway.deny()
    view, company = owner_doctor_access.practitioner_scope(gateway, csrf, write=write)
    role_map = gateway._staff_role_map()
    if not isinstance(role_map, dict):
        gateway.deny()
    doc_roles = role_map.get("DOC", ())
    if not isinstance(doc_roles, (tuple, list)) or len(doc_roles) != 1:
        gateway.deny()
    role = doc_roles[0]
    if not isinstance(role, str) or not role or role != role.strip() or len(role) > 140:
        gateway.deny()
    if (role not in role_map.get("DOC", ())
            or any(role in roles for code, roles in role_map.items() if code != "DOC")
            or role.casefold() in _PROTECTED_DOC_ROLES):
        gateway.deny()
    try:
        native_role = gateway.frappe.get_doc("Role", role)
        native_role.check_permission("read")
        if (not gateway._fields_readable(gateway.frappe.get_meta("Role"), ("disabled", "desk_access"))
                or native_role.disabled != 0 or native_role.desk_access != 1):
            gateway.deny()
        # Stock eligibility is role metadata: active domain, enabled and not
        # automatic. It narrows the configured role; it never authorizes a grant.
        if not staff_access.eligible_role(role):
            gateway.deny()
        for doctype in ("DocPerm", "Custom DocPerm"):
            for target in ("User", "Role", "Role Profile", "User Permission", "DocPerm",
                           "Custom DocPerm", "Server Script", "System Settings", "Customize Form",
                           "Property Setter", "Custom Field", "Client Script", "Web Form"):
                for permission in ("write", "create", "delete", "share", "submit", "cancel", "amend"):
                    if gateway.frappe.db.exists(doctype, {"role": role, "parent": target, permission: 1}):
                        gateway.deny()
        if (not gateway.owner_staff_create_authorized(view.user)
                or not gateway._staff_create_fields_authorized(staff_access.CREATE_FIELDS, user=view.user)
                or not staff_access._level_zero_write_potential(gateway.frappe, "Healthcare Practitioner", view.user)):
            gateway.deny()
        permissions = (("Healthcare Practitioner", "read"),
                        ("Practitioner Schedule", "read"))
        if not reuse:
            permissions += (("Practitioner Schedule", "create"),)
        permissions += (("Healthcare Service Unit", "read"), ("Practitioner Availability", "read"),
                        ("User Permission", "read"), ("User Permission", "create"))
        for doctype, access in permissions:
            if not gateway.frappe.has_permission(doctype, access, user=view.user):
                gateway.deny()
        if reuse:
            doctor_hours.check_field_authority(gateway.frappe, write=False)
            doctor_hours._check_fields(
                gateway.frappe, "Healthcare Practitioner",
                {"practitioner_schedules": doctor_hours._PRACTITIONER["practitioner_schedules"]}, "write",
            )
            doctor_hours._check_fields(
                gateway.frappe, "Practitioner Service Unit Schedule",
                doctor_hours._ATTACHMENT, "write", "Healthcare Practitioner",
            )
        else:
            doctor_hours.check_staging_field_authority(gateway.frappe)
        owner_doctor_profile.check_field_authority(gateway.frappe)
        doctor_hours._check_fields(gateway.frappe, "Healthcare Practitioner",
                                   {"status": doctor_hours._PRACTITIONER["status"],
                                    "user_id": doctor_hours._PRACTITIONER["user_id"]}, "write")
        doctor_hours._check_fields(
            gateway.frappe, "User Permission", _PERMISSION_FIELDS, "read", staging=True,
        )
        availability = gateway.frappe.get_meta("Practitioner Availability")
        if not availability.is_submittable:
            gateway.deny()
        doctor_hours._check_fields(
            gateway.frappe, "Practitioner Availability",
            {"scope_type": ("Link", "DocType"), "scope": ("Dynamic Link", "scope_type"),
             "status": ("Select", None)}, "read",
        )
    except Exception:
        gateway.deny()
    return company, role, view.user


def _permission_insert_proposal(frappe, email, practitioner, actor):
    # Match the stock User Permission constructed by the practitioner hook.
    doctor_hours._check_fields(frappe, "User Permission", _PERMISSION_FIELDS, "write", staging=True, insert=True)
    fields = {"user": email, "allow": "Healthcare Practitioner", "for_value": practitioner,
              "is_default": 0, "apply_to_all_doctypes": 1, "hide_descendants": 0}
    doc = frappe.get_doc({"doctype": "User Permission", **fields, "applicable_for": None,
                          "__islocal": True, "owner": actor})
    doc._set_defaults()
    doc.set_user_and_timestamp()
    doc.set_docstatus()
    if (doc.name or not doc.is_new() or doc.owner != actor or doc.applicable_for not in (None, "")
            or any(getattr(doc, key) != value for key, value in fields.items())):
        raise frappe.PermissionError
    return doc


def _check_permission_insert(frappe, email, practitioner, actor):
    doc = _permission_insert_proposal(frappe, email, practitioner, actor)
    doc.check_permission("create")


def _slots(schedule):
    result = []
    for row in schedule.time_slots:
        times = []
        for value in (row.from_time, row.to_time):
            seconds = doctor_hours._seconds(value)
            if seconds != seconds.to_integral_value() or seconds % 60 or not 0 <= seconds < 86400:
                raise ValueError("Unsupported time")
            minutes = int(seconds // 60)
            times.append("%02d:%02d" % divmod(minutes, 60))
        duration = float(row.duration)
        if Decimal(str(duration)) != Decimal(str(row.duration)):
            raise ValueError("Unsupported duration")
        result.append({"day": row.day, "from_time": times[0], "to_time": times[1],
                       "duration": duration, "maximum_appointments": row.maximum_appointments})
    doctor_hours.validate_slots(result)
    return result


def _slot_digest(schedule, unit, slots):
    canonical = json.dumps(
        {"schedule": schedule, "serviceUnit": unit, "slots": slots},
        sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False,
    ).encode("ascii")
    return hashlib.sha256(canonical).hexdigest()


def _draft(frappe, name, company, lock=False):
    practitioner = doctor_hours.exact_doc(frappe, "Healthcare Practitioner", name, lock=lock)
    practitioner.check_permission("read")
    practitioner.check_permission("write")
    owner_doctor_access.require_practitioner_department(frappe, practitioner, lock=lock)
    if (not owner_doctor_profile.eligible_practitioner(practitioner)
            or len(practitioner.practitioner_schedules) != 1
            or not practitioner.first_name or not practitioner.first_name.strip()
            or not isinstance(practitioner.last_name or "", str)):
        raise ValueError("Unsupported practitioner")
    # Snapshot check only: native lookup keys on scope, including future overrides.
    # Bypass list filtering so inaccessible overrides cannot be silently adopted.
    # Later authorized native availability changes remain independent booking rules.
    if frappe.db.exists("Practitioner Availability", {
        "scope": practitioner.name, "status": "Active", "docstatus": 1,
    }):
        raise ValueError("Practitioner availability override")
    row = practitioner.practitioner_schedules[0]
    unit = doctor_hours.exact_doc(frappe, "Healthcare Service Unit", row.service_unit, lock=lock)
    unit.check_permission("read")
    if not doctor_hours.eligible_unit(unit, company):
        raise ValueError("Unsupported unit")
    schedule = doctor_hours.exact_doc(frappe, "Practitioner Schedule", row.schedule, lock=lock)
    schedule.check_permission("read")
    if schedule.disabled != 1 or schedule.allow_video_conferencing != 0:
        raise ValueError("Unsupported schedule")
    return practitioner, schedule, unit, _slots(schedule)


def options(gateway, practitioner):
    company, _, _ = _gate(gateway)
    if not isinstance(practitioner, str) or not practitioner or len(practitioner) > 140:
        return gateway.respond_write(422, {"code": "VALIDATION"})
    try:
        doc, schedule, unit, slots = _draft(gateway.frappe, practitioner, company)
        return {"practitioner": doc.name, "practitionerVersion": str(doc.modified),
                "schedule": schedule.name, "scheduleVersion": str(schedule.modified),
                "serviceUnit": unit.name, "slots": slots,
                "firstName": doc.first_name, "lastName": doc.last_name or "",
                "slotDigest": _slot_digest(schedule.name, unit.name, slots)}
    except gateway.frappe.PermissionError:
        gateway.deny()
    except Exception:
        return gateway.respond_write(422, {"code": "VALIDATION"})


def _valid_reuse_key(value):
    return isinstance(value, str) and bool(value) and len(value) <= 140


def reuse_options(gateway, practitioner):
    company, _, _ = _gate(gateway, reuse=True, allow_unqualified=True)
    if not _valid_reuse_key(practitioner):
        return gateway.respond_write(422, {"code": "VALIDATION"})
    frappe = gateway.frappe
    try:
        doc = doctor_hours.exact_doc(frappe, "Healthcare Practitioner", practitioner)
        doc.check_permission("read")
        doc.check_permission("write")
        owner_doctor_access.require_practitioner_department(frappe, doc)
        result = {"practitioner": doc.name, "practitionerVersion": str(doc.modified),
                  "schedules": [], "serviceUnits": []}
        if (not _reuse_qualified(gateway)
                or not owner_doctor_profile.eligible_practitioner(doc) or doc.practitioner_schedules
                or not isinstance(doc.first_name, str) or not doc.first_name.strip()
                or not isinstance(doc.last_name or "", str)
                or frappe.db.exists("Practitioner Availability", {
                    "scope": doc.name, "status": "Active", "docstatus": 1,
                })):
            return result
        units = frappe.get_list("Healthcare Service Unit",
                                filters={"company": company, "is_group": 0, "allow_appointments": 1},
                                fields=["name"], limit_page_length=101, order_by="name asc")
        schedules = frappe.get_list("Practitioner Schedule",
                                    filters={"disabled": 0, "allow_video_conferencing": 0},
                                    fields=["name"], limit_page_length=101, order_by="name asc")
        if len(units) > 100 or len(schedules) > 100:
            return result
        for row in units:
            try:
                unit = doctor_hours.exact_doc(frappe, "Healthcare Service Unit", row.name)
                unit.check_permission("read")
            except frappe.PermissionError:
                gateway.strip_message_channels()
                continue
            if doctor_hours.eligible_unit(unit, company):
                result["serviceUnits"].append({"name": unit.name})
        for row in schedules:
            try:
                source = doctor_hours.exact_doc(frappe, "Practitioner Schedule", row.name)
                source.check_permission("read")
            except frappe.PermissionError:
                gateway.strip_message_channels()
                continue
            if source.disabled != 0 or source.allow_video_conferencing != 0:
                continue
            try:
                owner_doctor_reuse.normalized_slots(source)
            except (ValueError, TypeError, AttributeError, ArithmeticError):
                gateway.strip_message_channels()
                continue
            result["schedules"].append({"name": source.name})
        if not result["schedules"] or not result["serviceUnits"]:
            result["schedules"], result["serviceUnits"] = [], []
        return result
    except frappe.PermissionError:
        gateway.deny()
    except Exception:
        gateway.strip_message_channels()
        return gateway.respond_write(422, {"code": "VALIDATION"})


def reuse_review(gateway, practitioner, schedule, service_unit):
    company, _, _ = _gate(gateway, reuse=True)
    if not all(_valid_reuse_key(value) for value in (practitioner, schedule, service_unit)):
        return gateway.respond_write(422, {"code": "VALIDATION"})
    try:
        result = owner_doctor_reuse.prepare_review(gateway.frappe, practitioner, schedule, service_unit, company)
        doc = doctor_hours.exact_doc(gateway.frappe, "Healthcare Practitioner", practitioner)
        doc.check_permission("write")
        return result
    except gateway.frappe.PermissionError:
        gateway.deny()
    except Exception:
        return gateway.respond_write(422, {"code": "VALIDATION"})


def finish(gateway, body, csrf):
    reuse = isinstance(body, dict) and body.get("mode") == "reuse"
    if reuse:
        company, role, actor = _gate(gateway, csrf, write=True, reuse=True)
    else:
        company, role, actor = _gate(gateway, csrf, write=True)
    keys = {"practitioner", "practitionerVersion", "schedule", "scheduleVersion", "email", "slotDigest"}
    if reuse:
        keys |= {"mode", "serviceUnit"}
    if (not isinstance(body, dict) or set(body) != keys
            or any(not isinstance(body[k], str) or not body[k] or len(body[k]) > 140 for k in keys)
            or len(body["slotDigest"]) != 64
            or any(char not in "0123456789abcdef" for char in body["slotDigest"])):
        return gateway.respond_write(422, {"code": "VALIDATION"})
    email = body["email"].strip().lower()
    if len(email) > 140 or email.count("@") != 1 or "," in email or not gateway.owner_doctor_finish_email_valid(email):
        return gateway.respond_write(422, {"code": "VALIDATION"})
    frappe = gateway.frappe
    dispatched = False
    try:
        sid = frappe.session.sid
        connection = frappe.db._conn
        if frappe.session.user != actor or not isinstance(sid, str) or not sid:
            raise frappe.PermissionError
        if not gateway.owner_doctor_finish_native_user_supported():
            raise frappe.PermissionError
        try:
            if reuse:
                try:
                    review = owner_doctor_reuse.prepare_review(
                        frappe, body["practitioner"], body["schedule"], body["serviceUnit"], company, lock=True,
                        practitioner_version=body["practitionerVersion"], schedule_version=body["scheduleVersion"],
                        slot_digest=body["slotDigest"],
                    )
                except frappe.PermissionError:
                    raise
                except frappe.DoesNotExistError as exc:
                    raise ValueError("Stale review") from exc
                except (TypeError, AttributeError, ArithmeticError) as exc:
                    raise ValueError("Unsupported review") from exc
                doc = owner_doctor_reuse.review_doc(
                    frappe, "Healthcare Practitioner", body["practitioner"], lock=True,
                )
                doc.check_permission("read")
                doc.check_permission("write")
                if (doc.name != body["practitioner"] or str(doc.modified) != body["practitionerVersion"]
                        or not owner_doctor_profile.eligible_practitioner(doc)
                        or doc.practitioner_schedules):
                    raise ValueError("Stale practitioner")
                slots = review["slots"]
                unit_name = body["serviceUnit"]
            else:
                doc, source, unit, slots = _draft(frappe, body["practitioner"], company, lock=True)
                unit_name = unit.name
            department = doc.department
        except (ValueError, OverflowError):
            gateway.rollback()
            return gateway.respond_write(409, {"code": "STALE_VERSION"})
        if not reuse and (str(doc.modified) != body["practitionerVersion"] or source.name != body["schedule"]
                or str(source.modified) != body["scheduleVersion"]
                or not hmac.compare_digest(body["slotDigest"], _slot_digest(source.name, unit.name, slots))):
            gateway.rollback()
            return gateway.respond_write(409, {"code": "STALE_VERSION"})
        if frappe.db.exists("User", email):
            gateway.rollback()
            return gateway.respond_write(409, {"code": "EMAIL_IN_USE"})
        if (frappe.db.exists("Notification Settings", email)
                or frappe.db.sql("select 1 from `tabSessions` where user = %s limit 1", (email,))
                or frappe.db.sql("select 1 from `__Auth` where doctype = 'User' and name = %s limit 1", (email,))
                or frappe.db.exists("Contact", {"email_id": email})
                or frappe.db.exists("Contact", {"user": email})
                or frappe.db.exists("Contact Email", {"email_id": email})):
            gateway.rollback()
            return gateway.respond_write(422, {"code": "VALIDATION"})
        user = frappe.get_doc({"doctype": "User", "email": email, "first_name": doc.first_name.strip(),
                               "last_name": (doc.last_name or "").strip(), "enabled": 1,
                               "user_type": "System User", "send_welcome_email": 0,
                               "roles": [{"role": role}], "__islocal": True})
        if not staff_creation_current(gateway, connection, actor, (role,)):
            raise frappe.PermissionError
        if not doctor_finish_current(
            gateway, connection, actor, sid, practitioner=doc.name, department=department,
            service_unit=unit_name, schedule=body["schedule"], company=company,
        ):
            raise frappe.PermissionError
        current = _gate(gateway, csrf, write=True, reuse=reuse)
        if current != (company, role, actor):
            raise frappe.PermissionError
        doc.check_permission("read")
        doc.check_permission("write")
        exact_doc = owner_doctor_reuse.review_doc if reuse else doctor_hours.exact_doc
        exact_doc(frappe, "Healthcare Service Unit", unit_name, lock=True).check_permission("read")
        exact_doc(frappe, "Practitioner Schedule", body["schedule"], lock=True).check_permission("read")
        gateway.owner_doctor_finish_require_user_name(user, email)
        user.check_permission("create")
        _check_permission_insert(frappe, email, doc.name, actor)
        if reuse:
            published_name = body["schedule"]
        else:
            published = gateway.owner_doctor_finish_prepare_schedule(slots)
            published.check_permission("create")
            published_name = gateway.owner_doctor_finish_schedule_name(published)
        gateway.owner_doctor_finish_propose(doc, email, published_name, unit_name, reuse=reuse)
        if (owner_doctor_access.require_practitioner_department(frappe, doc, lock=True) != department
                or (frappe.session.user, frappe.session.sid) != (actor, sid)
                or frappe.db._conn is not connection):
            raise frappe.PermissionError
        dispatched = True
        try:
            gateway.owner_doctor_finish_insert_user(user)
        except frappe.DuplicateEntryError as exc:
            gateway.rollback()
            gateway.strip_message_channels()
            if exc.args[:2] == ("User", email):
                return gateway.respond_write(409, {"code": "EMAIL_IN_USE"})
            return gateway.respond_write(409, {"code": "WRITE_UNCERTAIN"})
        if user.name != email:
            raise ValueError("Native User name mismatch")
        if not reuse:
            gateway.owner_doctor_finish_publish(published, published_name)
        gateway.owner_doctor_finish_save_practitioner(doc)
        after = frappe.get_doc("Healthcare Practitioner", doc.name, for_update=True)
        after.check_permission("read")
        actual = doctor_hours.exact_doc(frappe, "Practitioner Schedule", published_name, lock=True)
        actual.check_permission("read")
        saved_user, roles = gateway.owner_role_readback(email)
        permissions = frappe.get_list("User Permission", filters={"user": email, "allow": "Healthcare Practitioner",
                                                                   "for_value": doc.name}, fields=["name"], page_length=2)
        if (saved_user.enabled != 1 or saved_user.user_type != "System User" or saved_user.email != email
                or len(roles) != 1 or roles[0] != role or after.user_id != email or after.status != "Active"
                or after.name != doc.name or after.department != department
                or after.show_in_portal or len(after.practitioner_schedules) != 1
                or after.practitioner_schedules[0].schedule != published_name
                or after.practitioner_schedules[0].service_unit != unit_name
                or actual.disabled != 0 or actual.allow_video_conferencing != 0
                or (reuse and (actual.name != published_name or str(actual.modified) != body["scheduleVersion"]
                               or owner_doctor_reuse.normalized_slots(actual) != slots))
                or (not reuse and (actual.schedule_name != published_name or _slots(actual) != slots))
                or len(permissions) != 1):
            raise ValueError("Native readback mismatch")
        permission = frappe.get_doc("User Permission", permissions[0].name)
        permission.check_permission("read")
        if (permission.user != email or permission.allow != "Healthcare Practitioner"
                or permission.for_value != doc.name or permission.apply_to_all_doctypes != 1
                or permission.is_default != 0 or permission.hide_descendants != 0
                or permission.applicable_for not in (None, "")):
            raise ValueError("Native User Permission mismatch")
        gateway.commit()
        gateway.strip_message_channels()
        return {"practitioner": doc.name, "userId": email, "schedule": published_name,
                "serviceUnit": unit_name, "slots": slots, "enabled": True}
    except owner_doctor_reuse.StaleReview:
        gateway.rollback()
        gateway.strip_message_channels()
        return gateway.respond_write(409, {"code": "WRITE_UNCERTAIN" if dispatched else "STALE_VERSION"})
    except frappe.PermissionError:
        gateway.rollback()
        if dispatched:
            gateway.strip_message_channels()
            return gateway.respond_write(409, {"code": "WRITE_UNCERTAIN"})
        gateway.deny()
    except Exception:
        gateway.rollback()
        gateway.strip_message_channels()
        return gateway.respond_write(409 if dispatched else 422,
                                     {"code": "WRITE_UNCERTAIN" if dispatched else "VALIDATION"})
