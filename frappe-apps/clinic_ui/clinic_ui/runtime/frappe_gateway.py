"""The single Frappe seam for the read-only clinic endpoints.

Everything here is resolved from the current request and the current site; no
value is accepted from the client. Verified against the Frappe ``version-16``
source (not against an installed lab build; see the README blockers):

- ``frappe.sessions.get_csrf_token()`` lazily generates the per-session token
  stored in ``frappe.local.session.data.csrf_token``.
- ``frappe.session.sid`` / ``frappe.session.user`` are the request session.
- ``frappe.has_permission(doctype, ptype, doc, user)`` accepts a document name
  and loads it lazily for the permission check.
- ``frappe.local.response_headers`` is merged into the HTTP response, so
  ``Cache-Control: no-store`` can be set for both the success and the denial
  path.

The site configuration is read from that site's own ``site_config.json`` so a
``common_site_config`` value can never enable the feature implicitly.
"""

import hmac
import json
import os
import re
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date as _date, datetime as _datetime
from decimal import Decimal, InvalidOperation
from clinic_ui.endpoints.linked_encounter import LinkedEncounterError
from clinic_ui.runtime.payment_failure import NativePaymentUncertain
from clinic_ui.runtime.production_read_gateway import (
    MEDICAL_CERTIFICATE_NOTE_TYPE,
    _projected_fields_readable,
    is_ordinary_note_type,
)
from clinic_ui.runtime.staff_creation_freshness import STAFF_ADMIN_PARENTS, STAFF_ADMIN_RIGHTS

from clinic_ui.core import (
    admin_contract,
    appointment_contract,
    appointment_write,
    config,
    deployment_marker,
    encounter_contract,
    encounter_write,
    fence_store,
    finance_contract,
    patient_write,
    policy,
    procedure_contract,
    procedure_write,
    purchase_contract,
    stock_contract,
    write_fence,
)
from clinic_ui.core.text import (
    is_procedure_template_name,
    is_valid_identifier,
    is_valid_text,
    is_wire_safe_text,
    normalize_identifier,
)
from clinic_ui.runtime.owner_assignment_gateway import OwnerAssignmentGatewayMixin
from clinic_ui.runtime.staff_access import CREATE_FIELDS as _STAFF_CREATE_FIELDS, staff_allowed
from clinic_ui.runtime.traceback import UNSAFE_V1_KEYS, WRITE_ERROR_CODES


PATIENT_DOCTYPE = "Patient"
APPOINTMENT_DOCTYPE = "Patient Appointment"
_ENCOUNTER_CHILD_FIELDS = (
    "symptoms", "diagnosis", "codification_table", "drug_prescription",
    "lab_test_prescription", "procedure_prescription", "therapies",
)
DISPLAY_NAME_FIELD = "patient_name"
# The only Patient Appointment DocFields a synthetic appointment row may read.
# Each carries a permlevel and can be masked; nothing is fetched before both
# checks pass for every field.
APPOINTMENT_DOCFIELD_FIELDS = (
    "patient",
    "appointment_date",
    "appointment_time",
    "status",
)
# Cancel/no-show decision fields. They are reviewed contract fields at
# permlevel 0 and are read only after the same document and field-level checks
# as the list rows, so the pre-fence decision never depends on configuration.
APPOINTMENT_ACTION_TEXT_FIELDS = (
    "notes",
    "practitioner",
    "event",
    "ref_sales_invoice",
    "insurance_coverage",
    "service_request",
    "mode_of_payment",
)
APPOINTMENT_ACTION_RAW_FIELDS = ("invoiced", "paid_amount")
APPOINTMENT_ACTION_FIELDS = (
    APPOINTMENT_ACTION_TEXT_FIELDS + APPOINTMENT_ACTION_RAW_FIELDS
)
# The linked booking values the encounter path revalidates on the locked row:
# ``Patient Encounter.appointment_type`` is installed required and derived, and
# the patient/status pair is the completion cascade source.
APPOINTMENT_ENCOUNTER_FIELDS = ("patient", "status", "appointment_type")
# DocFields that carry a permlevel and can be masked. Verified against Frappe
# v16: ``Meta._fields`` is ``{field.fieldname: field for field in self.fields}``
# (``frappe/model/meta.py:514-515``), so it contains DocFields only.
PATIENT_DOCFIELD_FIELDS = (
    "patient_name",
    "first_name",
    "last_name",
    "sex",
    "dob",
    "status",
)
# ``modified`` is a standard ``default_fields`` column, not a DocField
# (``frappe/model/__init__.py:84-93``). It has no permlevel/mask entry, so it is
# read only after the document read permission succeeds, not through
# ``Meta.get_field``.
PATIENT_STANDARD_FIELDS = ("modified",)
# Fields that, when populated on a constructed Patient, make the native
# controller create or update a Customer, Contact, Address or Website User.
# Verified against Frappe healthcare v16 Patient: ``customer``/customer fields
# drive ``create_customer``/``update_linked_customer``; email/mobile/phone drive
# ``set_contact``/``create_website_user``; any ``address_line1`` triggers
# ``make_address``; ``user_id`` + email + invite_user drives website-user
# creation. ``invite_user`` itself must stay exactly 0.
PATIENT_CREATE_TRIGGER_FIELDS = (
    "customer",
    "customer_name",
    "email",
    "mobile",
    "phone",
    "user_id",
    "address_line1",
    "address_line2",
    "city",
    "state",
    "pincode",
    "country",
)
# Exactly the fields a detail read may load. Every other Patient column stays
# unread, so no identifier, contact value or clinical field can reach the DTO.
PATIENT_VIEW_FIELDS = PATIENT_DOCFIELD_FIELDS + PATIENT_STANDARD_FIELDS
# The only Clinical Procedure values a read surface may return. ``status`` is a
# DocField with a permlevel and can be masked; ``name`` and ``docstatus`` are
# standard columns without a permlevel or mask entry, read only after the
# document and field-level checks. A linked identifier is never fetched here.
PROCEDURE_STATUS_FIELD = "status"
PROCEDURE_STANDARD_NAME_FIELD = "name"
PROCEDURE_DOCSTATUS_VALUES = (0, 1, 2)
# The only Purchase Order values a converted draft result or read surface may
# return. ``status`` and ``supplier`` are DocFields with a permlevel and can be
# masked; ``name`` and ``docstatus`` are standard columns without a permlevel or
# mask entry, read only after the document and field-level checks. No item,
# quantity or amount is fetched here.
PURCHASE_ORDER_STATUS_FIELD = "status"
PURCHASE_ORDER_SUPPLIER_FIELD = "supplier"
PURCHASE_STANDARD_NAME_FIELD = "name"
PURCHASE_DOCSTATUS_VALUES = (0, 1, 2)
APPOINTMENT_TIME_PATTERN = re.compile(r"^([01]\d|2[0-3]):[0-5]\d(?::[0-5]\d)?$")
# The site timestamp recorded verbatim in an appended cancel/no-show note,
# exactly as ``frappe.utils.now()`` returns it: whole seconds, or the seconds
# plus six fractional digits Frappe 16 renders (``%Y-%m-%d %H:%M:%S.%f``).
NOTE_TIMESTAMP = re.compile(
    r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(?:\.\d{6})?$"
)
NOTE_TIMESTAMP_FORMATS = ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S")
NOTE_EVENT_DOCTYPE = "Event"

# Pinned native contract (installed healthcare v16.6.1,
# `healthcare/healthcare/doctype/patient_appointment/patient_appointment.py`):
#
# * ``check_in_appointment(appointment_id, practitioner=None, service_unit=None)``
#   is a module-level whitelisted function that saves the document and refuses
#   only ``Cancelled``, ``Closed`` and ``Checked Out``. The adapter narrows that
#   to Open/Confirmed on the site's own current date and calls the real symbol.
# * ``PatientAppointment.validate`` derives status by date:
#   future -> ``Scheduled`` (or an explicit ``Confirmed``), today -> ``Open``
#   (or ``Confirmed``), past -> ``No Show``; terminal statuses are preserved.
# * ``after_insert``/``on_update`` side effects are gated by Healthcare Settings
#   and by target fields. Every switch and every trigger field below must be
#   clear before a booking is prepared, and the target is rechecked under the
#   row lock before any save.
APPOINTMENT_CHECKIN_STATUSES = appointment_contract.CHECKIN_STATUSES
APPOINTMENT_RESCHEDULE_STATUSES = appointment_contract.RESCHEDULE_STATUSES
APPOINTMENT_CHECKED_IN_STATUS = "Checked In"
# Healthcare Settings switches that make the controller message patients,
# invoice, or manage free follow-up validity. ``default_google_calendar`` is a
# link default that would create calendar events for any practitioner booking.
APPOINTMENT_UNSAFE_SETTINGS = (
    "show_payment_popup",
    "send_appointment_confirmation",
    "send_appointment_reminder",
    "enable_free_follow_ups",
    "apply_free_follow_ups_on_encounters",
)
APPOINTMENT_UNSAFE_SETTING_LINKS = ("default_google_calendar",)
# The controller's own same-day check-in entry point (pinned module path).
NATIVE_CHECKIN_MODULE = appointment_contract.CHECKIN_MODULE
NATIVE_CHECKIN_NAME = appointment_contract.CHECKIN_NAME
APPOINTMENT_CONTRACT_FIELDS = tuple(appointment_contract.APPOINTMENT_FIELD_CLASSES)
APPOINTMENT_EXPECTED_KEYS = (
    "patient",
    "company",
    "appointment_type",
    "department",
    "appointment_for",
    "duration",
    "appointment_date",
    "appointment_time",
)


@dataclass(frozen=True)
class AppointmentLockedState:
    """Freshly locked and verified target values passed back to the endpoint."""

    doc: object
    patient: str | None
    company: str | None
    department: str | None
    appointment_type: str | None
    appointment_for: str | None
    duration: object
    status: str | None
    appointment_date: str | None
    appointment_time: str | None
    modified: str | None
    patient_name: str | None = None
    patient_sex: str | None = None
    notes: str | None = None
    practitioner: str | None = None
    event: str | None = None
    invoiced: object = None
    ref_sales_invoice: str | None = None
    paid_amount: object = None
    insurance_coverage: str | None = None
    service_request: str | None = None
    mode_of_payment: str | None = None
NO_STORE_HEADER = "Cache-Control"
NO_STORE_VALUE = "no-store"
DENIAL_MESSAGE = "Not permitted"
ANONYMOUS_STATUS = 401

ENCOUNTER_DOCTYPE = encounter_contract.ENCOUNTER_DOCTYPE
CLINICAL_NOTE_DOCTYPE = encounter_contract.CLINICAL_NOTE_DOCTYPE
VITAL_SIGNS_DOCTYPE = encounter_contract.VITAL_SIGNS_DOCTYPE
SERVICE_REQUEST_DOCTYPE = encounter_contract.SERVICE_REQUEST_DOCTYPE
ENCOUNTER_READ_FIELDS = ("patient", "docstatus", "status", "appointment")
ENCOUNTER_CHILD_TABLES = {
    "complaint": "Patient Encounter Symptom",
    "diagnosis": "Patient Encounter Diagnosis",
    "drug_prescription": "Drug Prescription",
    "lab_test_prescription": "Lab Prescription",
    "procedure_prescription": "Procedure Prescription",
}


@dataclass(frozen=True)
class EncounterLockedState:
    """Freshly locked and verified encounter values passed to the endpoint."""

    doc: object
    patient: str | None
    docstatus: object
    status: str | None
    appointment: str | None
    appointment_status: str | None
    modified: str | None
    complaint: bool
    diagnosis_count: int
    medication_codes: tuple
    medication_count: int
    lab_count: int
    procedure_count: int
    clinical_note: str | None
    clinical_note_modified: str | None
    assessment: str | None = None
    plan: str | None = None
    followup: str | None = None

    def as_dict(self):
        return {
            "patient": self.patient,
            "docstatus": self.docstatus,
            "status": self.status,
            "appointment": self.appointment,
            "appointment_status": self.appointment_status,
            "modified": self.modified,
            "complaint": self.complaint,
            "diagnosis_count": self.diagnosis_count,
            "medication_codes": self.medication_codes,
            "medication_count": self.medication_count,
            "lab_count": self.lab_count,
            "procedure_count": self.procedure_count,
            "clinical_note": self.clinical_note,
            "clinical_note_modified": self.clinical_note_modified,
            "assessment": self.assessment,
            "plan": self.plan,
            "followup": self.followup,
            "allergy_reviewed": False,
        }


@dataclass(frozen=True)
class ProcedureLockedState:
    """Freshly locked and verified procedure values passed to the endpoint."""

    doc: object
    patient: str | None
    docstatus: object
    status: str | None
    consume_stock: bool
    warehouse: str | None
    company: str | None
    price_list: str | None
    customer: str | None
    procedure_template: str | None
    post_op_checklist: str | None
    service_request: str | None
    appointment: str | None
    modified: str | None
    items: tuple
    allow_negative_stock: bool
    today: str | None

    def as_dict(self):
        return {
            "patient": self.patient,
            "docstatus": self.docstatus,
            "status": self.status,
            "consume_stock": self.consume_stock,
            "warehouse": self.warehouse,
            "company": self.company,
            "price_list": self.price_list,
            "customer": self.customer,
            "procedure_template": self.procedure_template,
            "post_op_checklist": self.post_op_checklist,
            "service_request": self.service_request,
            "appointment": self.appointment,
            "modified": self.modified,
            "items": self.items,
            "allow_negative_stock": self.allow_negative_stock,
            "today": self.today,
        }


@dataclass(frozen=True)
class ServiceRequestLockedState:
    """Freshly locked Service Request values passed to the creation endpoint."""

    doc: object
    exists: bool
    docstatus: object
    template_dt: str | None
    template_dn: str | None
    patient: str | None
    procedure_template: str | None
    procedure_exists: bool
    consume_stock: bool

    def as_dict(self):
        return {
            "exists": self.exists,
            "docstatus": self.docstatus,
            "template_dt": self.template_dt,
            "template_dn": self.template_dn,
            "patient": self.patient,
            "procedure_template": self.procedure_template,
            "procedure_exists": self.procedure_exists,
            "consume_stock": self.consume_stock,
        }


class EncounterWriteLease:
    """A held encounter fence lease that claims only when dispatched.

    ``Lease.dispatch`` is the one call that appends ``DISPATCHED``, so every
    authorization, configuration and target decision taken between the lease and
    the dispatch writes nothing when it refuses.
    """

    __slots__ = ("_lease",)

    def __init__(self, lease):
        self._lease = lease

    def dispatch(self):
        """Claim the operation key under the held lock, or map the refusal."""

        try:
            return self._lease.dispatch()
        except write_fence.OperationLocked as exc:
            raise patient_write.WriteLocked() from exc
        except write_fence.SiteLocked as exc:
            raise patient_write.WriteLocked() from exc
        except write_fence.OperationConflict as exc:
            raise patient_write.WriteConflict() from exc
        except write_fence.StoreUnavailable as exc:
            raise patient_write.StoreUnavailable() from exc
        except write_fence.FenceError as exc:
            raise patient_write.WriteUncertain() from exc


class LinkedFieldAccessError(LinkedEncounterError):
    """A requested linked-workflow field is not readable or writable."""


class LinkedNoteMismatch(LinkedEncounterError):
    """A note no longer matches the encounter context."""


class ItemCodeConflict(Exception):
    http_status_code = 409


# Item.after_insert uses these rates/stock flags, and Item.on_update can
# update variants. Keep purchase setup on the narrow, non-variant path.
_SETUP_ITEM_FIXED = {
    "is_stock_item": 1, "is_purchase_item": 1, "is_sales_item": 0, "disabled": 0,
    "opening_stock": 0, "standard_rate": 0, "valuation_rate": 0, "has_serial_no": 0,
    "create_new_batch": 0, "has_variants": 0, "is_fixed_asset": 0, "is_customer_provided_item": 0,
}
_SETUP_ITEM_INPUTS = ("item_code", "item_name", "item_group", "stock_uom", "has_batch_no", "has_expiry_date")
_SETUP_ITEM_EMPTY = ("variant_of", "serial_no_series", "batch_number_series")
_SETUP_NATIVE_CHECKS = ("is_stock_item", "is_purchase_item", "is_sales_item", "has_batch_no", "has_expiry_date")
_SETUP_NATIVE_FIELDS = (*_SETUP_NATIVE_CHECKS, "shelf_life_in_days")
_SETUP_ITEM_FIELDS = {*_SETUP_ITEM_INPUTS, *_SETUP_ITEM_FIXED, *_SETUP_ITEM_EMPTY, *_SETUP_NATIVE_FIELDS}
_SETUP_ITEM_LINKS = {"item_group": "Item Group", "stock_uom": "UOM", "variant_of": "Item"}
_SETUP_ITEM_TABLES = {"uoms": "UOM Conversion Detail", "item_defaults": "Item Default", "taxes": "Item Tax"}
_SETUP_ITEM_TARGETS = {**_SETUP_ITEM_LINKS, **_SETUP_ITEM_TABLES}
_SETUP_ITEM_TYPES = {
    **dict.fromkeys(_SETUP_ITEM_FIXED, "Check"),
    **dict.fromkeys(("item_code", "item_name", "serial_no_series", "batch_number_series"), "Data"),
    **dict.fromkeys(("has_batch_no", "has_expiry_date"), "Check"),
    **dict.fromkeys(("standard_rate", "valuation_rate"), "Currency"),
    **dict.fromkeys(_SETUP_ITEM_LINKS, "Link"),
    **dict.fromkeys(_SETUP_ITEM_TABLES, "Table"),
    "opening_stock": "Float",
    "shelf_life_in_days": "Int",
}
_SETUP_TABLE_TYPES = ("Table", "Table MultiSelect")
_SETUP_ITEM_EMPTY_TYPES = (*_SETUP_TABLE_TYPES, "Attach", "Attach Image", "Text Editor")
_SETUP_ITEM_CHILD_FETCHES = {
    "Item Default": {("inventory_account_currency", "Link", "Currency", "default_inventory_account.account_currency")},
    "Item Variant Attribute": {("disabled", "Check", None, "attribute.disabled")},
}
_SETUP_ITEM_EVENTS = (*procedure_contract.REVIEWED_WILDCARD_EVENTS, "before_naming", "autoname")
_SETUP_ITEM_REINDEX = ("erpnext.stock.doctype.item.item_search.reindex_item",)
_SETUP_PRICE_FIELDS = ("item_code", "uom", "price_list", "currency", "price_list_rate",
                       "selling", "customer", "supplier", "batch_no", "packing_unit", "valid_from", "valid_upto")
_SETUP_PRICE_GENERIC_EMPTY = ("customer", "supplier", "batch_no", "packing_unit", "valid_upto")


def _install_patient_nickname_field():
    import frappe

    filters = {"dt": "Patient", "fieldname": "custom_nickname"}
    custom_field_name = frappe.db.exists("Custom Field", filters)
    native_field_name = frappe.db.exists(
        "DocField", {"parent": "Patient", "fieldname": "custom_nickname"}
    )
    effective_field = frappe.get_meta("Patient", cached=False).get_field("custom_nickname")

    if custom_field_name:
        custom_field = frappe.get_doc("Custom Field", custom_field_name)
        expected = {
            "dt": "Patient",
            "fieldname": "custom_nickname",
            "fieldtype": "Data",
            "reqd": 0,
            "permlevel": 0,
        }
        if (
            native_field_name
            or effective_field is None
            or any(getattr(custom_field, key, None) != value for key, value in expected.items())
            or getattr(custom_field, "options", None) not in (None, "")
            or any(
                getattr(effective_field, key, None) != value
                for key, value in expected.items()
                if key not in ("dt",)
            )
            or getattr(effective_field, "options", None) not in (None, "")
        ):
            raise RuntimeError("Patient.custom_nickname exists with incompatible metadata")
        return

    if effective_field is not None or native_field_name:
        raise RuntimeError("Patient.custom_nickname collides with existing field metadata")

    frappe.get_doc({
        "doctype": "Custom Field",
        "dt": "Patient",
        "fieldname": "custom_nickname",
        "label": "Nickname",
        "fieldtype": "Data",
        "options": "",
        "reqd": 0,
        "permlevel": 0,
    }).insert()


class Gateway(OwnerAssignmentGatewayMixin):
    """Adapter used by the whitelisted entry points."""

    def owner_assignment_receipt_actor_current(self, connection, actor, company):
        from clinic_ui.runtime.staff_creation_freshness import staff_reviewed_receipt_actor_current

        return staff_reviewed_receipt_actor_current(self, connection, actor, company)

    def owner_assignment_receipt_roles_current(self, connection, actor, roles):
        from clinic_ui.runtime.staff_creation_freshness import staff_reviewed_receipt_roles_current

        return staff_reviewed_receipt_roles_current(self.frappe, connection, actor, roles)

    def owner_assignment_lock_database_facts(
        self, *, actor, target, target_version, site_catalog, company,
    ):
        """Lock fresh DB facts on the request-owned confirmation connection.

        This write-only seam is deliberately not used by the target-independent
        directory capability. The helper does not replace native ACL checks.
        """
        from clinic_ui.core import owner_clinic_role_assignment as assignment
        from clinic_ui.runtime import owner_assignment_freshness
        from clinic_ui.runtime.staff_access import REC_HEALTHCARE_ADMINISTRATOR
        from clinic_ui.runtime.staff_creation_freshness import (
            staff_reviewed_assignment_access_current, staff_reviewed_target_locked_effects_safe,
        )

        connection = getattr(self.frappe.db, "_conn", None)
        if connection is None:
            return None
        facts = owner_assignment_freshness.lock_assignment_database_facts(
            connection,
            actor=actor,
            target=target,
            target_version=target_version,
            site_catalog=site_catalog,
        )
        if facts["database_facts_match"]:
            cursor = connection.cursor()
            try:
                facts["database_facts_match"] = (
                    (REC_HEALTHCARE_ADMINISTRATOR not in facts["target_roles"]
                      or self._owner_assignment_reception_target_mapped())
                    and self._owner_assignment_target_mapped(
                        assignment.assignment_allowed_keys(facts["target_roles"], site_catalog)
                    )
                    and staff_reviewed_target_locked_effects_safe(
                        self.frappe, cursor, facts["target_roles"], facts["permission_rows"],
                    )
                    and staff_reviewed_assignment_access_current(
                        self.frappe, cursor, actor, company, facts,
                    )
                )
            finally:
                cursor.close()
        return facts

    def owner_assignment_native_policy_attested(self, database_facts, *, actor, target):
        """Check the narrow native User ACL and linked-target eligibility.

        Pinned offline source image
        ``clinic-local/clinical-masters-18093-offline-backend:r2-20261208``;
        source hashes and paths:
        ``frappe/permissions.py`` (role-permission request-local cache and
        ``get_doctype_ptype_map`` site cache),
        ``frappe/core/doctype/user_permission/user_permission.py``
        (``get_user_permissions`` Redis hash and post-commit invalidation),
        and ``frappe/core/doctype/user/user.py`` (normal User validation and
        callbacks). Offline source-bundle SHA-256:
        ``permissions.py`` =
        ``403a611e0c4d65b0a91eefe633b8700e8550e5ac6cd20ce2c53df6c15d9167cb``;
        ``user.py`` =
        ``9b8cef481ac0508fcc14fc57fd7d30b2ebc717e2ad631ed6da668ba07b02dd9b``;
        ``user_permission.py`` =
        ``79331ad9c35f82701975111eaad8dd572a31d6039876509f6b200b0c0cdf610d``.
        Locked grants are corroboration, never an alternate ACL. This check
        does not attest general hook, trigger, or callback safety.
        """
        from clinic_ui.runtime.owner_assignment_freshness import (
            lock_assignment_native_policy_facts,
        )
        from clinic_ui.runtime.staff_creation_freshness import (
            staff_reviewed_assignment_user_permissions_current,
        )
        from clinic_ui.runtime.staff_access import (
            reviewed_user_permission_cache_unrestricted, reviewed_user_rules_unrestricted,
        )

        try:
            if (
                self.frappe.session.user != actor or not actor or actor == target
                or actor in ("Administrator", "Guest")
                or database_facts.get("database_facts_match") is not True
                or database_facts["actor"] != actor or database_facts["target"] != target
                or {"Employee", "Employee Self Service"}.intersection(database_facts["target_roles"])
            ):
                return False

            connection = self.frappe.db._conn
            policy = lock_assignment_native_policy_facts(connection, actor=actor, target=target)
            if (
                policy["employee_linked"] or policy["portal_linked"]
                or policy["role_fields_match"] is not True
                or not reviewed_user_rules_unrestricted(policy["user_permission_rules"])
                or not self._owner_assignment_native_link_snapshot_safe(target)
            ):
                return False

            cursor = connection.cursor()
            try:
                if not staff_reviewed_assignment_user_permissions_current(
                    self.frappe, cursor, actor, policy["user_permission_rules"],
                ):
                    return False
            finally:
                cursor.close()

            # Frappe includes these automatic roles for an ordinary System User.
            locked_roles = set(database_facts["actor_roles"])
            expected_roles = (locked_roles - {"Administrator"}) | {"All", "Guest", "Desk User"}
            if set(self.frappe.get_roles(actor)) != expected_roles:
                return False

            permissions = self.frappe.permissions
            if not reviewed_user_permission_cache_unrestricted(self.frappe, actor):
                return False

            user_meta = self.frappe.get_meta("User")
            role_meta = self.frappe.get_meta("Has Role")
            if not self._owner_assignment_native_types_safe(
                policy["custom_permission_types"], database_facts, user_meta,
                actor=actor, target=target, actor_roles=expected_roles,
            ):
                return False
            locked_grants = self._owner_assignment_native_grants(
                database_facts["user_permissions"], expected_roles
            )
            if locked_grants != self._owner_assignment_native_grants(
                user_meta.permissions, expected_roles
            ):
                return False

            parent_field = user_meta.get_field("roles")
            role_field = role_meta.get_field("role")
            if (
                (parent_field.fieldtype, parent_field.options, parent_field.permlevel,
                 parent_field.read_only) != ("Table", "Has Role", 1, 1)
                or (role_field.fieldtype, role_field.options, role_field.permlevel)
                != ("Link", "Role", 0) or role_field.read_only
            ):
                return False
            doc = self.frappe.get_doc("User", target, for_update=True)
            if (
                doc.doctype != "User" or doc.name != target or doc.email != target
                or sorted(row.role for row in doc.roles) != sorted(database_facts["target_roles"])
            ):
                return False

            for ptype, right in (("read", 3), ("write", 4)):
                direct_levels = {
                    row[1] for row in locked_grants if not row[2] and row[right]
                }
                if not {0, parent_field.permlevel, role_field.permlevel} <= direct_levels:
                    return False
                if not all(
                    permissions.get_role_permissions(user_meta, user=actor, is_owner=owner)
                    .get(ptype) == 1 for owner in (False, True)
                ):
                    return False
                if (
                    parent_field.permlevel not in user_meta.get_permlevel_access(ptype, user=actor)
                    or role_field.permlevel not in role_meta.get_permlevel_access(
                        ptype, parenttype="User", user=actor
                    )
                    or not self.frappe.has_permission(
                        "User", ptype=ptype, user=actor, doc=doc,
                        ignore_share_permissions=True,
                    )
                    # Pinned Has Role delegation does not propagate the no-share
                    # flag; never accept it in lieu of the direct User check.
                    or not self.frappe.has_permission(
                        "Has Role", ptype=ptype, user=actor, parent_doctype="User",
                    )
                ):
                    return False
            return True
        except Exception:
            return False

    def _owner_assignment_native_types_safe(
        self, definitions, database_facts, user_meta, *, actor, target, actor_roles,
    ):
        permissions = self.frappe.permissions
        live = permissions.get_doctype_ptype_map()
        # Pinned Frappe installs a definition and zero-default permission
        # columns; the definition alone does not grant impersonation.
        defined = definitions == (("user_impersonate", "User", "impersonate", 0),)
        if not defined and definitions != ():
            return False
        if live != ({"User": ["impersonate"]} if defined else {}):
            return False

        target_roles = (set(database_facts["target_roles"]) - {"Administrator"}) | {
            "All", "Guest", "Desk User",
        }
        if set(self.frappe.get_roles(target)) != target_roles:
            return False
        relevant_roles = actor_roles | target_roles | {
            role for bundle in database_facts["catalog"].values() for role in bundle
        }
        # Freshness selected complete effective User permissions (a Custom
        # DocPerm parent override replaces the standard permissions as a set).
        missing_flag = None if defined else 0
        for rows in (database_facts["user_permissions"], user_meta.permissions):
            for row in rows:
                if row.get("role") in relevant_roles:
                    flag = row.get("impersonate", missing_flag)
                    if type(flag) is not int or flag != 0:
                        return False
        for principal in (actor, target):
            for owner in (False, True):
                flag = permissions.get_role_permissions(
                    user_meta, user=principal, is_owner=owner
                ).get("impersonate", missing_flag)
                if type(flag) is not int or flag != 0:
                    return False
            # Pinned User.impersonate checks doctype-level permission and can
            # fall back to a DocShare; do not accept a current native grant.
            if defined and self.frappe.has_permission("User", ptype="impersonate", user=principal):
                return False
        return True

    @staticmethod
    def _owner_assignment_native_grants(rows, roles):
        return sorted(
            (row.get("role"), row.get("permlevel"), row.get("if_owner"),
             row.get("read"), row.get("write"))
            for row in rows if row.get("role") in roles
        )

    def _owner_assignment_native_link_snapshot_safe(self, target):
        # Pinned ERPNext callbacks use ordinary, nonlocking reads. An existing
        # consistent snapshot may still see a link absent in the locked view.
        if self.frappe.db.get_value("Employee", {"user_id": target}):
            return False
        contact = self.frappe.db.get_value("Contact", {"email_id": target})
        return not contact or not any(
            row.link_doctype in ("Customer", "Supplier", "Student", "Guardian")
            for row in self.frappe.get_doc("Contact", contact).links
        )

    def staff_role_edit_runtime_ready(self, connection):
        """Require reviewed User write runtime and deployment, not its enrolled actor."""
        return (
            self.staff_role_edit_deployment_ready(connection)
            and self._assignment_user_automation_safe()
        )

    def _staff_profile_edit_deployment_ready(self, connection):
        """Name changes can reach Contact and workers; neither is qualified."""
        return False

    def _staff_profile_contact_provider(self, identity, *, connection, cursor, scope):
        """The request scope is not installation identity or continuity."""
        from clinic_ui.runtime.staff_contact_mapping import _contact_provider

        return _contact_provider(self, identity, connection=connection, cursor=cursor)

    def _staff_profile_contact_trust(self, *, connection, cursor):
        """Installation scope, continuity, key version, key and qualified token derivation.

        None until deployment qualifies independent provenance, restore continuity,
        and derivation in the installed User/Contact/email comparison domains.
        """
        return None

    def _staff_profile_save(self, doc, user, *, actor, sid, connection, cursor):
        """Save the exact User already checked by the private profile transaction."""
        frappe = self.frappe
        if (
            connection is None or cursor is None
            or self._staff_profile_edit_deployment_ready(connection) is not True
            or frappe.db._conn is not connection or frappe.db._cursor is not cursor
            or frappe.db._disable_transaction_control
            or (frappe.session.user, frappe.session.sid) != (actor, sid)
            or user in (actor, "Administrator", "Guest")
            or (doc.doctype, doc.name, doc.email) != ("User", user, user)
            or doc.flags.get("ignore_permissions") or frappe.flags.get("ignore_permissions")
        ):
            self.deny()
        doc.save()

    def staff_role_edit_deployment_ready(self, connection):
        """Attest generic User write deployment, independently of automation."""
        from clinic_ui.runtime.owner_assignment_site_policy import attest_user_write

        self.refresh_site_config()
        return (
            attest_user_write(self.frappe, self.site, self._configuration(), connection)
            and self.frappe.db._conn is connection
        )

    def staff_activation_deployment_ready(self, connection):
        """Check installed native code, metadata and hooks, not physical storage."""
        from clinic_ui.runtime.owner_assignment_automation import _pinned_runtime
        from clinic_ui.runtime.owner_assignment_site_policy import (
            _linked_meta_matches,
            _linked_scope_matches,
            _native_matches,
            _observe_linked_creation_hooks,
            enrolled,
        )
        from clinic_ui.runtime.staff_activation import logout_runtime_matches

        self.refresh_site_config()
        conf = self._configuration()
        db_name = conf.get("db_name")
        return (
            connection is not None
            and self.frappe.db._conn is connection
            and not getattr(self.frappe, "in_test", False)
            and not getattr(self.frappe.flags, "in_install", False)
            and isinstance(db_name, str) and bool(db_name)
            and _linked_scope_matches(self.frappe, self.site, conf, db_name)
            and enrolled(self.frappe, self.site, conf) is True
            and _native_matches(self.frappe) is True
            and _linked_meta_matches(self.frappe) is True
            and _observe_linked_creation_hooks(self.frappe) is True
            and _pinned_runtime(self.frappe) is True
            and logout_runtime_matches(self.frappe) is True
            and self.frappe.db._conn is connection
            and _linked_scope_matches(self.frappe, self.site, self._configuration(), db_name)
        )

    @staticmethod
    def _staff_role_other_fields(doc):
        """Take an independent projection of User contents outside the role table."""
        def clean(row):
            return {key: value for key, value in row.items()
                    if key not in {"modified", "modified_by"}}
        return {
            key: [clean(row) for row in value] if isinstance(value, list) else value
            for key, value in clean(doc.as_dict(ignore_computed_child_tables=True)).items()
            if key != "roles"
        }

    def _staff_role_proposal_allowed(self, doc, actor):
        return all(self.frappe.has_permission(
            "User", ptype=permission, user=actor, doc=doc, ignore_share_permissions=True,
        ) is True for permission in ("read", "write"))

    def _staff_role_addition_allowed(self, doc, role, actor, *, lock=False):
        # An independently loaded existing User keeps native child-link
        # permission semantics without mutating the original User in memory.
        trial = self.frappe.get_doc("User", doc.name, for_update=lock)
        if (
            trial is doc or trial.name != doc.name
            or trial.modified != doc.modified or trial.owner != doc.owner
            or tuple(row.role for row in trial.roles) != tuple(row.role for row in doc.roles)
        ):
            return False
        trial.append("roles", {"role": role})
        return self._staff_role_proposal_allowed(trial, actor)

    def staff_role_edit_choices_for_target(self, doc, actor, existing, choices):
        from clinic_ui.runtime.staff_access import safe_discovery_probe

        return tuple(role for role in choices if role in existing or safe_discovery_probe(
            self, lambda: self._staff_role_addition_allowed(doc, role, actor),
        ))

    def owner_role_update(self, body, actor, *, sid, role_map, choices, reauthorize, workspace=None):
        from clinic_ui.runtime import staff_maintainer
        from clinic_ui.runtime.staff_access import (
            MGR_ADM_GENERIC_ROLES, REC_HEALTHCARE_ADMINISTRATOR, SYSTEM_MANAGER,
            single_company, system_manager_allowed,
        )
        from clinic_ui.runtime.staff_creation_freshness import staff_direct_role_count_valid, staff_role_edit_current

        user, version = body["userId"], body["version"]
        expected_roles = set(body["expectedRoles"])
        requested = set(body["roles"])
        intent = body.get("systemManager")
        maintainer_intent = body.get("clinicalMasterMaintainer")
        accounting_intent = body.get("accountingSetup")
        add_maintainer = maintainer_intent is not None and maintainer_intent["desired"]
        add_accounting = accounting_intent is not None and accounting_intent["desired"]
        accounting_role = staff_maintainer.ACCOUNTING_ROLE
        adm_role = MGR_ADM_GENERIC_ROLES["ADM"]
        started = False
        try:
            connection = self.frappe.db._conn
            if connection is None or not self.staff_role_edit_runtime_ready(connection):
                self.deny()
            self.frappe.db.savepoint("clinic_staff_role_edit")
            allowed = system_manager_allowed(self, actor, sid, workspace, role_map)
            if any(change is not None for change in (intent, maintainer_intent, accounting_intent)) and not allowed:
                self.deny()
            lane = {"system_manager": True} if allowed else {}
            doc, before = self.staff_role_edit_target(user, actor, role_map, lock=True, **lane)
            assigned = SYSTEM_MANAGER in before
            elevated = intent is not None or assigned
            if elevated and not self.staff_system_manager_target(doc, before, role_map):
                self.deny()
            maintainer_assigned = staff_maintainer.ROLE in before
            if maintainer_intent is not None and not staff_maintainer.target_allowed(
                self, doc, before, role_map, adding=add_maintainer,
            ):
                self.deny()
            if accounting_intent is not None and not staff_maintainer.accounting_target_allowed(
                self, doc, before, role_map,
            ):
                self.deny()
            before = set(before)
            # GET always shows existing catalog memberships; its proposal
            # checks can hide only additions. Compare before deciding removals.
            if (
                str(doc.modified) != version or expected_roles != before.intersection(choices)
                or (intent is not None and intent["expected"] != assigned)
                or (maintainer_intent is not None and maintainer_intent["expected"] != maintainer_assigned)
                or (accounting_intent is not None and accounting_intent["expected"] != (accounting_role in before))
            ):
                self.rollback()
                return self.respond_write(409, {"code": "STALE_VERSION"})
            allowed_changes = {REC_HEALTHCARE_ADMINISTRATOR}
            # Only an explicit withdrawal may combine with removal of the ADM base.
            if maintainer_intent is not None and not add_maintainer and adm_role not in requested:
                allowed_changes.add(adm_role)
            if not requested.issubset(choices) or (
                maintainer_intent is not None and (requested ^ expected_roles) - allowed_changes
            ):
                self.rollback()
                return self.respond_write(422, {"code": "VALIDATION"})
            expected = (before - set(choices)) | requested
            if intent is not None:
                if intent["desired"]:
                    expected.add(SYSTEM_MANAGER)
                else:
                    expected.remove(SYSTEM_MANAGER)
            if maintainer_intent is not None:
                if add_maintainer:
                    expected.add(staff_maintainer.ROLE)
                else:
                    expected.remove(staff_maintainer.ROLE)
            if accounting_intent is not None:
                if add_accounting:
                    expected.add(accounting_role)
                else:
                    expected.remove(accounting_role)
            if (
                not staff_direct_role_count_valid(expected)
                or (SYSTEM_MANAGER in expected and not self.staff_system_manager_target(doc, expected, role_map))
                or (add_maintainer and SYSTEM_MANAGER not in expected)
                or (adm_role in before and adm_role not in expected and staff_maintainer.ROLE in expected)
                or (adm_role in before and adm_role not in expected and accounting_role in expected)
                or not self.owner_roles_keep_desk(expected - {accounting_role} if add_accounting else expected)
            ):
                self.rollback()
                return self.respond_write(422, {"code": "VALIDATION"})
            company = single_company(self)
            if not company or not staff_role_edit_current(
                self, connection, actor, doc, before, choices, company,
                **({"system_manager": True} if elevated or accounting_intent is not None else {}),
                **({"clinical_master_maintainer_add": True} if add_maintainer else {}),
                **({"accounting_setup_add": True} if add_accounting else {}),
            ):
                self.deny()
            self.refresh_site_config()
            if not reauthorize() or single_company(self) != company:
                self.deny()
            # Target and catalog were reauthorized after fencing the exact
            # Role rows and shares. Native shared Read remains valid.
            current, roles = self.staff_role_edit_target(user, actor, role_map, lock=True, **lane)
            other_fields = self._staff_role_other_fields(current)
            if (
                str(current.modified) != version or set(roles) != before
                or other_fields != self._staff_role_other_fields(doc)
                or (maintainer_intent is not None and not staff_maintainer.target_allowed(
                    self, current, roles, role_map, adding=add_maintainer,
                ))
                or (accounting_intent is not None and not staff_maintainer.accounting_target_allowed(
                    self, current, roles, role_map,
                ))
                or self.frappe.db._conn is not connection
                or self.frappe.session.user != actor or self.frappe.session.sid != sid
            ):
                self.deny()
            if expected == before:
                self.rollback()
                after = current
            else:
                if not all(
                    self._staff_role_addition_allowed(current, role, actor, lock=True)
                    for role in sorted(expected - before)
                ):
                    self.deny()
                for row in list(current.roles):
                    if row.role not in expected:
                        current.remove(row)
                for role in sorted(expected - before):
                    current.append("roles", {"role": role})
                # User Permission rules can constrain a newly proposed child
                # Role link even when the current User is readable/writable.
                if (
                    not self._staff_role_proposal_allowed(current, actor)
                    or ((elevated or maintainer_intent is not None or accounting_intent is not None)
                        and not system_manager_allowed(
                        self, actor, sid, workspace, role_map, lock=True,
                    ))
                    or (add_maintainer and not staff_maintainer.grant_allowed(self, lock=True))
                    or (add_accounting and not staff_maintainer.accounting_grant_allowed(self, lock=True))
                    or self.frappe.db._conn is not connection
                    or (self.frappe.session.user, self.frappe.session.sid) != (actor, sid)
                ):
                    self.deny()
                # Check transaction continuity after every pre-save check.
                # Releasing the savepoint keeps the writer evidence locks.
                self.frappe.db.release_savepoint("clinic_staff_role_edit")
                self.frappe.db.savepoint("clinic_staff_role_edit")
                if self.frappe.db._conn is not connection:
                    self.deny()
                started = True
                current.save()
                if (
                    self.frappe.db._conn is not connection
                    or self.frappe.session.user != actor or self.frappe.session.sid != sid
                ):
                    raise ValueError("writer session changed")
                after, persisted = self.owner_role_readback(user)
                if (
                    after.name != user or after.enabled != 1 or after.user_type != "System User"
                    or self.frappe.has_permission(
                        "User", ptype="read", user=actor, doc=after, ignore_share_permissions=True,
                    ) is not True
                    or str(after.modified) == version or after.modified_by != actor
                    or len(persisted) != len(expected) or set(persisted) != expected
                    or self._staff_role_other_fields(after) != other_fields
                    or self.frappe.db._conn is not connection
                    or self.frappe.session.user != actor or self.frappe.session.sid != sid
                ):
                    raise ValueError("unexpected native User state")
                # Savepoint disappearing means a native callback ended the transaction.
                self.frappe.db.release_savepoint("clinic_staff_role_edit")
                if self.frappe.db._conn is not connection:
                    raise ValueError("writer connection changed")
                self.commit()
            self.strip_message_channels()
            result = {
                "userId": after.name, "version": str(after.modified),
                "beforeRoles": sorted(before), "afterRoles": sorted(expected),
                "automaticAdded": [], "automaticRemoved": [],
                "beforeUserType": doc.user_type, "afterUserType": after.user_type,
            }
            if intent is not None:
                result["systemManager"] = {"assigned": SYSTEM_MANAGER in expected}
            if maintainer_intent is not None:
                result["clinicalMasterMaintainer"] = {"assigned": staff_maintainer.ROLE in expected}
            if accounting_intent is not None:
                result["accountingSetup"] = {"assigned": accounting_role in expected}
            return result
        except Exception as exc:
            self.rollback()
            if started:
                return self.respond_write(409, {"code": "WRITE_UNCERTAIN"})
            if self.is_native_permission_denial(exc):
                raise
            self.deny()

    def owner_assignment_actor_authorized(self, view):
        """Return scoped Company for target-free potential, not target authority."""
        from clinic_ui.runtime.staff_access import reviewed_actor_rules_unrestricted, role_actor_company

        if self.staff_role_fields_potential(view.user, direct=True):
            try:
                if all(
                    self.frappe.has_permission(
                        "Has Role", ptype=permission, user=view.user, parent_doctype="User",
                    ) is True for permission in ("read", "write")
                ) and reviewed_actor_rules_unrestricted(self.frappe, view.user):
                    return role_actor_company(self, view)
            except Exception:
                pass
        return None

    def owner_assignment_role_choices(self):
        """Resolve the complete release; drift in any native role refuses all."""
        from clinic_ui.core import owner_clinic_role_assignment as assignment

        try:
            catalog = self.setting("clinic_ui_owner_role_assignment_catalog")
            owner_user = self.setting("clinic_ui_owner_role_assignment_owner_user")
            if (
                self.setting("clinic_ui_owner_role_assignment_enabled") is not True
                or self.setting("clinic_ui_owner_role_assignment_site") != self.site
                or not isinstance(owner_user, str) or not owner_user
                or owner_user != owner_user.strip()
                or not assignment.release_catalog_matches(catalog)
            ):
                return None
            installed = set()
            effects = {}
            for key, definition in catalog.items():
                name = definition["role"]
                if self.frappe.db.get_value("Role", name, "disabled") != 0:
                    continue
                role_doc = self.frappe.get_doc("Role", name)
                role_doc.check_permission("read")
                if role_doc.name != name or getattr(role_doc, "desk_access", None) != 0:
                    continue
                rows = self.frappe.permissions.get_all_perms(name)
                if not isinstance(rows, (tuple, list)):
                    return None
                role_rows = []
                for row in rows:
                    values = assignment.native_permission_mapping(row)
                    if not isinstance(values, dict) or values.get("role") != name:
                        return None
                    doctype = values.get("parent")
                    if not isinstance(doctype, str) or not doctype:
                        return None
                    rights = self.frappe.permissions.get_rights(doctype)
                    if (not isinstance(rights, (tuple, list, set))
                            or not set(rights).issubset(assignment.KNOWN_PERMISSION_FLAGS)):
                        return None
                    normalized = assignment.normalize_native_permission_row(
                        name, values, rights
                    )
                    if normalized is None or normalized["parent"] != doctype:
                        return None
                    role_rows.append(normalized)
                if not assignment.reviewed_native_permissions_match(key, role_rows):
                    continue
                effects[name] = assignment.REVIEWED_CATALOG[key]
                installed.add(name)
            resolved = assignment.resolved_catalog(catalog, installed, effects)
            return resolved if set(resolved) == set(catalog) else None
        except Exception:
            return None

    def owner_assignment_save_user_roles(self, doc, roles):
        """Perform the permitted additive native User mutation in this adapter."""
        for role in roles:
            doc.append("roles", {"role": role})
        doc.save()

    def owner_assignment_proposal_allowed(self, doc, actor, roles, *, lock=False):
        """Check the exact proposed role links without changing the original User."""
        from clinic_ui.runtime.staff_access import REC_HEALTHCARE_ADMINISTRATOR, eligible_role

        try:
            if any(role.casefold() == REC_HEALTHCARE_ADMINISTRATOR.casefold()
                   or not eligible_role(role) for role in roles):
                return False
            trial = self.frappe.get_doc("User", doc.name, for_update=lock)
            if (
                trial is doc or trial.name != doc.name or trial.modified != doc.modified
                or self._staff_role_other_fields(trial) != self._staff_role_other_fields(doc)
                or tuple(row.role for row in trial.roles) != tuple(row.role for row in doc.roles)
            ):
                return False
            for role in sorted(roles - {row.role for row in trial.roles}):
                trial.append("roles", {"role": role})
            return self._staff_role_proposal_allowed(trial, actor)
        except Exception:
            return False

    def _owner_assignment_reception_target_mapped(self):
        from clinic_ui.core.patient_registration_roles import ORDINARY_RECEPTION_EDITOR_ROLE
        from clinic_ui.runtime.staff_access import rec_healthcare_administrator_assignable

        raw_map = self.setting("clinic_ui_production_role_map")
        assignable = self.setting("clinic_ui_owner_assignable_roles")
        return (
            config._role_map(raw_map) is not None
            and all(
                isinstance(mapping, Mapping)
                and all(
                    isinstance(names, (tuple, list))
                    and all(
                        isinstance(name, str) and name == name.strip()
                        and name.casefold() != ORDINARY_RECEPTION_EDITOR_ROLE.casefold()
                        for name in names
                    )
                    for names in mapping.values()
                )
                for mapping in (raw_map, assignable)
            )
            and rec_healthcare_administrator_assignable(self, raw_map)
        )

    def _owner_assignment_target_mapped(self, keys, *role_maps):
        from clinic_ui.core import owner_clinic_role_assignment as assignment

        # Reception mapping is checked separately on the target document.
        groups = [
            keys & family for family in (
                assignment.CASHIER_OWN_PAYMENT_PRINTER_SUPPLEMENT_KEYS,
                assignment.PHARMACY_PICK_LIST_LINK_SUPPLEMENT_KEYS,
                assignment.DOCTOR_OWN_MEDICATION_SUBMITTER_SUPPLEMENT_KEYS,
            ) if keys & family
        ]
        if groups and groups[0] != keys:
            return all(self._owner_assignment_target_mapped(group, *role_maps) for group in groups)
        if keys in assignment.CASHIER_SUPPLEMENT_KEY_SETS:
            workspace, role = "CAS", "Clinic Cashier"
            supplements = keys
        elif keys and set(keys) <= assignment.DOCTOR_OWN_MEDICATION_SUBMITTER_SUPPLEMENT_KEYS:
            return self._owner_assignment_doctor_target_mapped(keys, *role_maps)
        elif keys in assignment.PHARMACY_SUPPLEMENT_KEY_SETS:
            workspace, role = "PHA", "Stock Manager"
            supplements = (
                assignment.PHARMACY_DISPENSING_SUPPLEMENT_KEYS
                | assignment.DOCTOR_OWN_MEDICATION_SUBMITTER_SUPPLEMENT_KEYS
                | (keys & {assignment.PICK_LIST_LINK_KEY})
                if keys in (
                    assignment.PHARMACY_MEDICATION_SUPPLEMENT_KEYS,
                    assignment.PHARMACY_DISPENSING_SUPPLEMENT_KEYS,
                    assignment.PHARMACY_PICK_LIST_LINK_SUPPLEMENT_KEYS,
                )
                else assignment.PHARMACY_ACCOUNT_READER_SUPPLEMENT_KEYS
            )
        else:
            return True
        raw_map = self.setting("clinic_ui_production_role_map")
        assignable = self.setting("clinic_ui_owner_assignable_roles")
        reserved = {role.casefold()} | {
            assignment.REVIEWED_CATALOG[key]["role"].casefold()
            for key in supplements
        }
        return config._role_map(raw_map) is not None and all(
            isinstance(mapping, Mapping)
            and isinstance(mapping.get(workspace), (tuple, list))
            and (role in mapping[workspace] if workspace == "CAS" and mapping is not assignable
                 else tuple(mapping[workspace]) == (role,))
            and all(
                isinstance(names, (tuple, list))
                and all(
                    isinstance(name, str) and name == name.strip()
                    and (name.casefold() not in reserved or (code == workspace and name == role))
                    for name in names
                )
                for code, names in mapping.items()
            )
            for mapping in (raw_map, assignable, *role_maps)
        )

    def _owner_assignment_doctor_target_mapped(self, keys, *role_maps):
        """Doctor lane is the existing Physician mapping, never an assignable workspace."""
        from clinic_ui.core import owner_clinic_role_assignment as assignment

        raw_map = self.setting("clinic_ui_production_role_map")
        assignable = self.setting("clinic_ui_owner_assignable_roles")
        physician = assignment.DOCTOR_PRODUCTION_ROLE
        reserved = {physician.casefold()} | {
            assignment.REVIEWED_CATALOG[key]["role"].casefold()
            for key in assignment.MEDICATION_SUPPLEMENT_KEYS | {assignment.OWN_MEDICATION_SUBMITTER_KEY}
        }

        def shapes_safe(mapping):
            return (
                isinstance(mapping, Mapping)
                and all(
                    isinstance(names, (tuple, list))
                    and all(
                        isinstance(name, str) and name == name.strip()
                        and (name.casefold() not in reserved
                             or (code == "DOC" and name == physician))
                        for name in names
                    )
                    for code, names in mapping.items()
                )
            )

        def doctor_lane(mapping):
            return (
                shapes_safe(mapping)
                and isinstance(mapping.get("DOC"), (tuple, list))
                and tuple(mapping["DOC"]) == (physician,)
            )

        return (
            config._role_map(raw_map) is not None
            and shapes_safe(assignable)
            and "DOC" not in assignable
            and all(doctor_lane(mapping) for mapping in (raw_map, *role_maps))
        )

    def owner_assignment_target(self, user, actor, role_map, lock=False):
        """Exact existing-User authority and reviewed target eligibility."""
        from clinic_ui.core import owner_clinic_role_assignment as assignment
        from clinic_ui.runtime.owner_assignment_freshness import assignment_target_matches
        from clinic_ui.runtime.staff_access import (
            REC_HEALTHCARE_ADMINISTRATOR, rec_healthcare_administrator_assignable,
        )

        try:
            doc = self._staff_role_document(user, actor, lock=lock)
            roles = [row.role for row in doc.roles]
            reception_target = REC_HEALTHCARE_ADMINISTRATOR in roles
            catalog = self.setting("clinic_ui_owner_role_assignment_catalog")
            if (
                doc.name != user or doc.email != user or doc.enabled != 1 or doc.user_type != "System User"
                or doc.role_profile_name or doc.role_profiles or doc.user_emails
                or doc.user_image or doc.banner_image
                or any(row.provider != "frappe" for row in doc.social_logins or ())
                or len(roles) != len(set(roles))
                or (reception_target and (
                    not assignment.release_catalog_matches(catalog)
                    or not self._owner_assignment_reception_target_mapped()
                    or not rec_healthcare_administrator_assignable(self, role_map)
                ))
                or not assignment_target_matches(actor, user, roles, catalog)
                or not self._owner_assignment_target_mapped(
                    assignment.assignment_allowed_keys(roles, catalog), role_map
                )
                or not self.owner_assignment_target_effects_safe(roles, reception_target=reception_target)
                or not self.owner_roles_keep_desk(roles)
            ):
                raise ValueError("ineligible target")
            return doc, roles
        except Exception as exc:
            if self.is_native_permission_denial(exc):
                raise
            raise ValueError("ineligible target") from exc

    def owner_assignment_target_effects_safe(self, roles, *, reception_target=False):
        """Refuse targets with native site-administration effects, not MGR/ADM labels."""
        try:
            from clinic_ui.core import owner_clinic_role_assignment as assignment
            from clinic_ui.runtime.staff_access import REC_HEALTHCARE_ADMINISTRATOR
            from clinic_ui.runtime.staff_creation_freshness import (
                REVIEWED_ADMIN_PARENTS, STAFF_ADMIN_PARENTS, STAFF_ADMIN_RIGHTS,
                staff_role_edit_native_effects_safe,
            )

            if not isinstance(roles, (tuple, list, set, frozenset)) or not roles:
                return False
            for role in roles:
                if (
                    not isinstance(role, str) or not role or role != role.strip()
                    or (role in assignment.PROTECTED_ROLE_NAMES
                        and not (reception_target and role == REC_HEALTHCARE_ADMINISTRATOR))
                    or "system manager" in role.casefold()
                    or "site administrator" in role.casefold()
                ):
                    return False
                rows = self.frappe.permissions.get_all_perms(role)
                if not isinstance(rows, (tuple, list)):
                    return False
                for row in rows:
                    values = assignment.native_permission_mapping(row)
                    if not isinstance(values, dict) or values.get("role") != role:
                        return False
                    doctype = values.get("parent")
                    if not isinstance(doctype, str) or not doctype:
                        return False
                    rights = self.frappe.permissions.get_rights(doctype)
                    if (not isinstance(rights, (tuple, list, set))
                            or not set(rights).issubset(assignment.KNOWN_PERMISSION_FLAGS)):
                        return False
                    if set(values).difference(
                        assignment.PERMISSION_ROW_METADATA | assignment.KNOWN_PERMISSION_FLAGS
                    ):
                        return False
                    mask = values.get("mask", 0)
                    match = values.get("match")
                    permlevel = values.get("permlevel", 0)
                    if (type(mask) not in (int, bool) or mask != 0
                            or match not in (None, "")
                            or type(permlevel) is not int or permlevel < 0
                            or type(values.get("if_owner", 0)) not in (int, bool)
                            or values.get("if_owner", 0) not in (0, 1, False, True)):
                        return False
                    grants = set()
                    for flag in assignment.KNOWN_PERMISSION_FLAGS:
                        value = values.get(flag, 0)
                        if type(value) not in (int, bool) or value not in (0, 1):
                            return False
                        if value and flag not in rights:
                            return False
                        if value:
                            grants.add(flag)
                    if (
                        "impersonate" in grants
                        or (doctype in REVIEWED_ADMIN_PARENTS and grants)
                        or (doctype in STAFF_ADMIN_PARENTS and grants.intersection(STAFF_ADMIN_RIGHTS))
                    ):
                        return False
            return staff_role_edit_native_effects_safe(self.frappe, roles, reviewed=True)
        except Exception:
            return False

    def owner_doctor_create_draft(self, values, name):
        doc = self.frappe.get_doc(values)
        doc.insert(set_name=name)
        return doc

    def owner_doctor_stage_schedule(self, practitioner, unit, slots):
        from uuid import uuid4

        schedule = self.frappe.new_doc("Practitioner Schedule")
        schedule.schedule_name = "Clinic doctor hours " + uuid4().hex
        schedule.disabled = 1
        schedule.allow_video_conferencing = 0
        for slot in slots:
            schedule.append("time_slots", dict(slot))
        schedule.insert()
        practitioner.append("practitioner_schedules", {
            "schedule": schedule.name, "service_unit": unit.name,
        })
        practitioner.save()
        return schedule

    def owner_doctor_finish_native_user_supported(self):
        import hashlib
        import inspect
        from frappe.core.doctype.user.user import User
        from frappe.model.document import Document, get_controller

        for cls, digest in (
            (User, "9b8cef481ac0508fcc14fc57fd7d30b2ebc717e2ad631ed6da668ba07b02dd9b"),
            (Document, "4c1bf95413517c7deed5ae2edd24a38cadf0e21869e0710c80ad62aaada459b3"),
        ):
            with open(inspect.getfile(cls), "rb") as source:
                if hashlib.sha256(source.read()).hexdigest() != digest:
                    return False
        return get_controller("User") is User

    def owner_doctor_finish_email_valid(self, email):
        from frappe.utils import validate_email_address

        return validate_email_address(email) == email

    def owner_doctor_finish_insert_user(self, user):
        user.insert()

    def owner_doctor_finish_propose(self, practitioner, email, schedule, unit, *, reuse):
        """Keep original fields and children; check the same document later saved."""
        if reuse:
            practitioner.append("practitioner_schedules", {"schedule": schedule, "service_unit": unit})
        else:
            practitioner.practitioner_schedules[0].schedule = schedule
        practitioner.user_id = email
        practitioner.status = "Active"
        practitioner._set_defaults()
        practitioner._restore_masked_fields_from_db()
        rows = practitioner.practitioner_schedules
        if (practitioner.user_id != email or practitioner.status != "Active" or len(rows) != 1
                or rows[0].schedule != schedule or rows[0].service_unit != unit):
            self.deny()
        practitioner.check_permission("write", "save")

    def owner_doctor_finish_prepare_schedule(self, slots):
        from uuid import uuid4

        published = self.frappe.new_doc("Practitioner Schedule")
        name = "Clinic doctor hours " + uuid4().hex
        published.schedule_name = name
        published.disabled = 0
        published.allow_video_conferencing = 0
        for slot in slots:
            published.append("time_slots", dict(slot))
        published._set_defaults()
        published.set_user_and_timestamp()
        published.set_docstatus()
        if (published.name or not published.is_new() or published.owner != self.frappe.session.user
                or published.schedule_name != name or published.disabled != 0
                or published.allow_video_conferencing != 0):
            self.deny()
        return published

    def _doctor_finish_stock_schedule(self, published):
        import hashlib
        import inspect

        from healthcare.healthcare.doctype.practitioner_schedule.practitioner_schedule import PractitionerSchedule

        if type(published) is not PractitionerSchedule:
            return False
        with open(inspect.getfile(PractitionerSchedule), "rb") as source:
            return hashlib.sha256(source.read()).hexdigest() == (
                "cdf33bc7ea991d19eea2fbba4e43169606896cdd8ea73bf185f15c315bc5548f"
            )

    def owner_doctor_finish_schedule_name(self, published):
        """Predict only the reviewed native name, without running naming code."""
        meta = self.frappe.get_meta("Practitioner Schedule")
        if (meta.autoname != "field:schedule_name"
                or not self._doctor_finish_stock_schedule(published)):
            self.deny()
        self._doctor_finish_require_native_naming(published, "Practitioner Schedule", meta)
        return published.schedule_name

    def owner_doctor_finish_require_user_name(self, user, email):
        """Require the already-verified stock User controller to name by email."""
        meta = self.frappe.get_meta("User")
        if meta.autoname not in (None, ""):
            self.deny()
        user._set_defaults()
        if user.email != email or user.get("is_admin") or user.get("is_guest"):
            self.deny()
        self._doctor_finish_require_native_naming(user, "User", meta)

    def _doctor_finish_require_native_naming(self, doc, doctype, meta):
        frappe = self.frappe
        if (meta.issingle or meta.is_virtual or doc.name or doc.flags.name_set
                or doc.get("amended_from")):
            self.deny()
        hooks = frappe.get_doc_hooks()
        if any(hooks.get(target, {}).get(event) for target in (doctype, "*")
               for event in ("before_insert", "before_naming", "autoname")):
            self.deny()
        rules = {"document_type": doctype, "disabled": 0}
        if (frappe.db.exists("Document Naming Rule", rules)
                or frappe.cache_manager.get_doctype_map(
                    "Document Naming Rule", doctype, filters=rules, order_by="priority desc",
                )
                or frappe.db.exists("Server Script", {
                    "reference_doctype": doctype, "script_type": "DocType Event",
                    "doctype_event": "Before Insert", "disabled": 0,
                })):
            self.deny()
        # Pinned Before Insert dispatch uses this map and does not recheck a
        # cached script's disabled flag. A cache miss rebuilds from live rows.
        scripts = frappe.client_cache.get_value("server_script_map")
        if scripts is not None:
            if not isinstance(scripts, Mapping):
                self.deny()
            events = scripts.get(doctype, {})
            if not isinstance(events, Mapping) or events.get("Before Insert"):
                self.deny()

    def owner_doctor_finish_publish(self, published, expected_name):
        published.insert()
        if published.name != expected_name or published.schedule_name != expected_name:
            raise ValueError("Native schedule name mismatch")

    def owner_doctor_finish_save_practitioner(self, practitioner):
        practitioner.save()

    def owner_doctor_invitation_native(self):
        import hashlib
        import inspect
        from frappe.core.doctype.communication.communication import Communication
        from frappe.core.doctype.user.user import User
        from frappe.email import sendmail
        from frappe.email.doctype.email_queue.email_queue import EmailQueue
        from frappe.model.document import Document, get_controller

        for obj, digest in (
            (User, "9b8cef481ac0508fcc14fc57fd7d30b2ebc717e2ad631ed6da668ba07b02dd9b"),
            (Document, "4c1bf95413517c7deed5ae2edd24a38cadf0e21869e0710c80ad62aaada459b3"),
            (sendmail, "8d0ba0009feddfe1ab2abe243e4b01fa486aacd144048643a2123b265f9c0c90"),
            (EmailQueue, "e2aee51e809d452db4e22d23f4155eed333f916c815ba375c5a8282b7c3cfc11"),
            (Communication, "bd32c4c9ff0e54a3e2eb997cbbaff9eb1e3e2b5faa435d868079ba27b8922a81"),
        ):
            with open(inspect.getfile(obj), "rb") as source:
                if hashlib.sha256(source.read()).hexdigest() != digest:
                    raise ValueError("Unsupported native implementation")
        if (self.frappe.sendmail is not sendmail or get_controller("User") is not User
                or get_controller("Communication") is not Communication
                or get_controller("Email Queue") is not EmailQueue):
            raise ValueError("Unsupported native controller")

    def owner_doctor_invitation_retry(self, queue_id):
        from frappe.email.doctype.email_queue.email_queue import retry_sending

        retry_sending([queue_id])

    def owner_doctor_invitation_enqueue(self, marker, marker_name, user):
        from html import escape

        marker.insert(set_name=marker_name)
        marker.check_permission("read")
        link = user._reset_password(send_email=False)
        return self.frappe.sendmail(
            recipients=[user.email], subject="Set up your clinic account",
            message='<p>Set up your account: <a href="%s">Set password</a></p>' % escape(link, quote=True),
            delayed=True, now=False, reference_doctype="User", reference_name=user.name,
            communication=marker.name, add_unsubscribe_link=0, redact_message_after_send=True,
        )

    def owner_deployment_insert_role(self, role_name):
        self.frappe.get_doc({
            "doctype": "Role", "role_name": role_name, "is_custom": 1, "desk_access": 0,
        }).insert()

    def owner_deployment_insert_permission(self, practitioner, role_name, checks):
        self.frappe.get_doc({
            "doctype": "Custom DocPerm", "parent": practitioner,
            "role": role_name, "permlevel": 0, **checks,
        }).insert()

    def owner_deployment_save_roles(self, owner, roles):
        for role in roles:
            owner.append("roles", {"role": role})
        owner.save()

    def owner_deployment_copy_permissions(self, doctype):
        from frappe.permissions import copy_perms

        copy_perms(doctype)

    def owner_deployment_validate_permissions(self, doctype):
        from frappe.core.doctype.doctype.doctype import validate_permissions

        validate_permissions(self.frappe.get_meta(doctype))

    def owner_deployment_clear_permissions_cache(self, doctype):
        from frappe.core.doctype.doctype.doctype import clear_permissions_cache

        clear_permissions_cache(doctype)

    def __init__(self, frappe_module=None):
        self._frappe = frappe_module
        self._site_config = None
        self._write_ledger = None

    def stock_item_native_supported(self):
        import hashlib
        import inspect

        import erpnext
        from erpnext.stock.doctype.item.item import Item
        from erpnext.stock.doctype.item.item_search import reindex_item
        from frappe.model.document import Document, get_controller

        if (erpnext.__version__ != stock_contract.REVIEWED_VERSIONS["erpnext"]
                or self.frappe.__version__ != stock_contract.REVIEWED_VERSIONS["frappe"]
                or get_controller("Item") is not Item):
            return False
        for obj, digest in (
            (Item, "2ce212c30fde67a266a914740dafdb8701a8b0737f8b877c5c1cd8c76a5d1f89"),
            (Document, "4c1bf95413517c7deed5ae2edd24a38cadf0e21869e0710c80ad62aaada459b3"),
            (reindex_item, "ef7b31fc79f19f805c3294958b28b6c89952364d5b0a128d5ad85c4012388240"),
        ):
            with open(inspect.getfile(obj), "rb") as source:
                if hashlib.sha256(source.read()).hexdigest() != digest:
                    return False
        return True

    def stock_item_setup_supported(self):
        frappe = self.frappe
        try:
            meta = frappe.get_meta("Item")
            if (not self.stock_item_native_supported()
                    or frappe.db.get_default("item_naming_by") != "Item Code"
                    or meta.autoname != "field:item_code" or meta.issingle or meta.is_submittable
                    or meta.title_field != "item_name"
                    or not self._stock_item_setup_schema_supported(meta)
                    or frappe.get_cached_value("User", frappe.session.user, "follow_created_documents")):
                return False
            return self._stock_setup_site_safe("Item", {"on_update": _SETUP_ITEM_REINDEX})
        except Exception:
            self.suppress_traceback()
            return False

    def _stock_setup_site_safe(self, doctype, allowed):
        frappe = self.frappe
        events = frappe.get_hooks("doc_events", default={})
        for target, handlers in ((doctype, allowed), ("*", procedure_contract.REVIEWED_WILDCARD_EVENTS)):
            configured = events.get(target, {})
            if any(tuple(configured.get(event, ())) not in ((), handlers.get(event, ()))
                   for event in _SETUP_ITEM_EVENTS):
                return False
        return not any(frappe.db.exists(target, {field: doctype, active: value, **extra})
                       for target, field, active, value, extra in (
            ("Document Naming Rule", "document_type", "disabled", 0, {}),
            ("Server Script", "reference_doctype", "disabled", 0, {"script_type": "DocType Event"}),
            ("Webhook", "webhook_doctype", "enabled", 1, {}),
            ("Notification", "document_type", "enabled", 1, {}),
            ("Workflow", "document_type", "is_active", 1, {}),
            ("Assignment Rule", "document_type", "disabled", 0, {}),
            ("Automation Flow", "document_type", "enabled", 1, {}),
            ("Milestone Tracker", "document_type", "disabled", 0, {}),
        ))

    def _stock_item_setup_schema_supported(self, meta):
        for field, fieldtype in _SETUP_ITEM_TYPES.items():
            df = meta.get_field(field)
            if (df is None or df.fieldtype != fieldtype or getattr(df, "is_virtual", None)
                    or (field in _SETUP_ITEM_TARGETS and df.options != _SETUP_ITEM_TARGETS[field])):
                return False

        # Link validation runs before Item.validate/after_insert and may
        # overwrite even an explicit zero or fill an attachment from a link.
        if any(getattr(df, "fetch_from", None) for df in meta.fields):
            return False
        for field in meta.fields:
            if field.fieldtype not in _SETUP_TABLE_TYPES:
                continue
            child = self.frappe.get_meta(field.options)
            allowed = _SETUP_ITEM_CHILD_FETCHES.get(field.options, ())
            if not child.istable or any(
                df.fieldtype in _SETUP_TABLE_TYPES or (
                    getattr(df, "fetch_from", None)
                    and (df.fieldname, df.fieldtype, df.options or None, df.fetch_from) not in allowed
                ) for df in child.fields
            ):
                return False
        return True

    def stock_item_doc_permitted(self, doctype, doc, ptype):
        frappe = self.frappe
        return (frappe.has_permission(doctype, doc=doc, ptype=ptype, ignore_share_permissions=True)
                and frappe.permissions.has_user_permission(doc, user=frappe.session.user, ptype=ptype))

    def _stock_item_fields_readable(self, doc):
        masked = {field.fieldname for field in doc.meta.get_masked_fields(parenttype=None)}
        read_levels = doc.get_permlevel_access("read")
        return all((df := doc.meta.get_field(field)) is not None and field not in masked
                   and (df.permlevel == 0 or df.permlevel in read_levels) for field in _SETUP_ITEM_FIELDS)

    def _stock_item_setup_fields_permitted(self, draft, *, native=False):
        # Frappe insert checks Create, not Write. It uses Write levels only
        # for permlevel > 0 fields and can reset prohibited values silently.
        if not self._stock_item_fields_readable(draft):
            return False
        write_levels = draft.get_permlevel_access("write")
        fields = (*_SETUP_ITEM_INPUTS, *_SETUP_ITEM_FIXED)
        if native:
            fields += ("shelf_life_in_days",)
        return all((df := draft.meta.get_field(field)).permlevel == 0 or df.permlevel in write_levels
                   for field in fields)

    def _stock_item_setup_draft_permitted(self, draft, *, native=False):
        empty = _SETUP_ITEM_EMPTY if native else (*_SETUP_ITEM_EMPTY, "shelf_life_in_days")
        return (self._stock_item_setup_fields_permitted(draft, native=native)
                and all(draft.get(field) in (None, "", 0) for field in empty)
                # Native insert owns child generation. Refuse preloaded rows
                # and defaults that can attach files or extract inline images.
                and not draft.get("__temporary_name")
                and not any(draft.get(df.fieldname) for df in draft.meta.fields
                            if df.fieldtype in _SETUP_ITEM_EMPTY_TYPES))

    def stock_item_setup_defaults_permitted(self):
        return self._stock_item_setup_draft_permitted(self.frappe.new_doc("Item"))

    @staticmethod
    def _stock_item_native_values(doc):
        checks = {key: doc.get(key) for key in _SETUP_NATIVE_CHECKS}
        days = doc.get("shelf_life_in_days")
        if days is None or days == "":
            days = 0
        if type(days) is not int or any(value not in (0, 1) for value in checks.values()):
            return None
        return {**{key: bool(value) for key, value in checks.items()}, "shelf_life_in_days": days}

    @staticmethod
    def _stock_item_native_unexposed_defaults_safe(draft):
        # This lane cannot configure automatic batch numbering, serials, or
        # other excluded behaviors. Refuse conflicting site defaults, not silently erase them.
        return all(draft.get(field) in (None, "", value) for field, value in _SETUP_ITEM_FIXED.items()
                   if field not in _SETUP_NATIVE_CHECKS)

    def stock_item_native_defaults(self):
        draft = self.frappe.new_doc("Item")
        if not self._stock_item_fields_readable(draft):
            return None, False
        defaults = self._stock_item_native_values(draft)
        return defaults, (self._stock_item_setup_draft_permitted(draft, native=True)
                          and self._stock_item_native_unexposed_defaults_safe(draft))

    def prepare_setup_stock_item(self, payload, *, native=False):
        draft = self.frappe.new_doc("Item")
        if native and not self._stock_item_native_unexposed_defaults_safe(draft):
            self.deny()
        tracking = ({
            **{field: int(payload[field]) for field in _SETUP_NATIVE_CHECKS},
            "shelf_life_in_days": payload["shelf_life_in_days"],
        } if native else {
            "has_batch_no": int(payload["tracking"] == "batch"), "has_expiry_date": int(payload["track_expiry"]),
        })
        draft.update({
            **_SETUP_ITEM_FIXED,
            "item_code": payload["code"], "item_name": payload["name"],
            "item_group": payload["group"], "stock_uom": payload["uom"],
            **tracking,
        })
        if (not self._stock_item_setup_draft_permitted(draft, native=native)
                or not self.stock_item_doc_permitted("Item", draft, "create")
                or not self.stock_item_doc_permitted("Item", draft, "read")):
            self.deny()
        return draft

    def insert_setup_stock_item(self, draft):
        draft.insert()

    def find_setup_stock_item(self, code, *, for_update=False, require_authoritative_miss=True):
        frappe = self.frappe
        if not frappe.has_permission("Item", ptype="read", ignore_share_permissions=True):
            self.deny()
        rows = frappe.get_list("Item", or_filters={"name": code, "item_code": code},
                               pluck="name", limit_page_length=2)
        if not rows:
            if not require_authoritative_miss or self._stock_item_unrestricted_read():
                return None
            self.deny()
        if rows != [code]:
            self.deny()
        try:
            doc = frappe.get_doc("Item", code, for_update=for_update)
        except (frappe.DoesNotExistError, frappe.PermissionError):
            self.deny()
        if not self.stock_item_doc_permitted("Item", doc, "read"):
            self.deny()
        return doc

    def _stock_item_unrestricted_read(self, doctype="Item"):
        frappe = self.frappe
        user = frappe.session.user
        role = frappe.permissions.get_role_permissions(frappe.get_meta(doctype), user=user, is_owner=False)
        if not role.get("read") or "read" in role.get("if_owner", {}):
            return False
        # The document (including its children) can link to any User Permission target;
        # a filtered empty list is not an authoritative miss in that case.
        if (rules := frappe.permissions.get_user_permissions(user)) and any(
            frappe.permissions.get_allowed_docs_for_doctype(entries, doctype) for entries in rules.values()
        ):
            return False
        for hook in ("has_permission", "permission_query_conditions", "override_doctype_class", "extend_doctype_class"):
            entries = frappe.get_hooks(hook, default={})
            if not isinstance(entries, dict) or entries.get(doctype) or entries.get("*"):
                return False
        return not frappe.db.exists("Server Script", {
            "reference_doctype": doctype, "script_type": "Permission Query", "disabled": 0,
        })

    def project_setup_stock_item(self, doc, code, *, native=False):
        if not self._stock_item_fields_readable(doc):
            return None
        if (doc.get("name") != code or doc.get("item_code") != code or doc.get("docstatus") != 0
                or any(doc.get(field) != value for field, value in _SETUP_ITEM_FIXED.items()
                       if not native or field not in _SETUP_NATIVE_CHECKS)
                or any(doc.get(field) not in (None, "", 0) for field in _SETUP_ITEM_EMPTY)):
            return None
        basic = {"code": code, "name": doc.get("item_name"), "group": doc.get("item_group"),
                 "uom": doc.get("stock_uom")}
        if native:
            values = self._stock_item_native_values(doc)
            return {**basic, **values} if values is not None else None
        if doc.get("shelf_life_in_days") not in (None, "", 0):
            return None
        batch, expiry = doc.get("has_batch_no"), doc.get("has_expiry_date")
        if batch not in (0, 1) or expiry not in (0, 1) or (expiry and not batch):
            return None
        return {**basic, "tracking": "batch" if batch else "ordinary", "track_expiry": bool(expiry)}

    def stock_item_price_native_supported(self):
        import hashlib
        import inspect

        import erpnext
        from erpnext.stock.doctype.item_price.item_price import ItemPrice
        from frappe.model.document import Document, get_controller

        if (erpnext.__version__ != stock_contract.REVIEWED_VERSIONS["erpnext"]
                or self.frappe.__version__ != stock_contract.REVIEWED_VERSIONS["frappe"]
                or get_controller("Item Price") is not ItemPrice):
            return False
        for native, digest in (
            (ItemPrice, "b33fa49088649a5d87959286aaf15f95e4c82d1194925c6dca830bc61f05023a"),
            (Document, "4c1bf95413517c7deed5ae2edd24a38cadf0e21869e0710c80ad62aaada459b3"),
        ):
            with open(inspect.getfile(native), "rb") as source:
                if hashlib.sha256(source.read()).hexdigest() != digest:
                    return False
        return True

    def stock_item_price_write_supported(self):
        frappe = self.frappe
        try:
            if (not all(frappe.has_permission("Item Price", ptype=ptype, ignore_share_permissions=True)
                        for ptype in ("create", "read"))
                    or not self.stock_item_price_native_supported()
                    or frappe.get_cached_value("User", frappe.session.user, "follow_created_documents")
                    or not self._stock_setup_site_safe("Item Price", {})):
                return False
            meta = self._linked_fields("Item Price", _SETUP_PRICE_FIELDS)
            allowed_fetches = {"uom": "item_code.stock_uom", "brand": "item_code.brand",
                               "currency": "price_list.currency"}
            return not meta.issingle and not meta.is_submittable and all(
                getattr(df, "fetch_from", None) in (None, "", allowed_fetches.get(df.fieldname))
                for df in meta.fields
            )
        except Exception:
            self.suppress_traceback()
            return False

    def stock_item_price_uom(self, code, *, for_update=False):
        try:
            self._linked_fields("Item", ("item_code", "stock_uom"))
        except LinkedFieldAccessError:
            self.deny()
        item = self.find_setup_stock_item(code, for_update=for_update, require_authoritative_miss=False)
        if (item is None or item.get("name") != code or item.get("item_code") != code
                or item.get("docstatus") != 0 or not item.get("stock_uom")):
            self.deny()
        return item.get("stock_uom")

    def stock_item_price_lists(self, price_list=None):
        frappe = self.frappe
        eligible = []
        try:
            self._linked_fields("Price List", ("enabled", "selling", "currency"))
            filters = {"enabled": 1, "selling": 1}
            if price_list is not None:
                filters["name"] = price_list
            rows = frappe.get_list("Price List", filters=filters, fields=["name", "currency"],
                                   order_by="name asc", limit_page_length=0)
            for row in rows:
                name = row.get("name")
                if not name or (price_list is not None and name != price_list):
                    continue
                doc = frappe.get_doc("Price List", name)
                if (doc.get("name") == name and doc.get("enabled") == doc.get("selling") == 1
                        and row.get("currency") and row.get("currency") == doc.get("currency")
                        and self.stock_item_doc_permitted("Price List", doc, "read")):
                    eligible.append({"name": name, "currency": doc.get("currency")})
        except (LinkedFieldAccessError, frappe.DoesNotExistError, frappe.PermissionError):
            self.suppress_traceback()
        return eligible

    def stock_item_price_currency(self, price_list):
        rows = self.stock_item_price_lists(price_list)
        return rows[0]["currency"] if len(rows) == 1 else None

    def prepare_stock_item_price(self, payload, uom, currency):
        frappe = self.frappe
        price = frappe.new_doc("Item Price", **payload, uom=uom, currency=currency)
        levels = price.get_permlevel_access("write")
        if (not all(self.stock_item_doc_permitted("Item Price", price, ptype) for ptype in ("create", "read"))
                or any((df := price.meta.get_field(field)).permlevel != 0 and df.permlevel not in levels
                       for field in (*payload, "uom", "currency"))
                or price.get("__temporary_name")
                or any(price.get(df.fieldname) for df in price.meta.fields
                       if df.fieldtype in (*_SETUP_ITEM_EMPTY_TYPES, "HTML Editor"))
                or any(price.get(field) not in (None, "", 0) for field in _SETUP_PRICE_GENERIC_EMPTY)
                or (price.get("valid_from") and str(price.get("valid_from")) != frappe.utils.today())):
            self.deny()
        # The Item lock orders this lane's writers. A current read of the
        # exact native duplicate predicate also sees the previous writer under
        # REPEATABLE READ even if authorization already took a snapshot.
        original_name = price.get("name")
        price.name = original_name or ""
        try:
            duplicates = price.get_duplicate_price_query().for_update().run()
        finally:
            price.name = original_name
        if duplicates:
            self.suppress_traceback()
            frappe.throw("An Item Price already exists for this scope.", frappe.ValidationError)
        return price

    @staticmethod
    def insert_stock_item_price(price):
        price.insert()

    def read_stock_item_price(self, payload, uom, currency, *, inserted_name=None):
        frappe = self.frappe
        try:
            self._linked_fields("Item Price", _SETUP_PRICE_FIELDS)
            name = inserted_name
            if name is None:
                if (not frappe.has_permission("Item Price", ptype="read", ignore_share_permissions=True)
                        or not self._stock_item_unrestricted_read("Item Price")):
                    return None
                names = frappe.get_list("Item Price", filters={
                    "item_code": payload["item_code"], "price_list": payload["price_list"],
                    "uom": uom, "selling": 1, "price_list_rate": payload["price_list_rate"],
                }, pluck="name", limit_page_length=2)
                if len(names) != 1:
                    return None
                name = names[0]
            elif frappe.get_list("Item Price", filters={"name": name}, pluck="name", limit_page_length=1) != [name]:
                return None
            doc = frappe.get_doc("Item Price", name, for_update=inserted_name is not None)
            if (not self.stock_item_doc_permitted("Item Price", doc, "read")
                    or any(doc.get(field) != value for field, value in {
                        "name": name, "docstatus": 0, "item_code": payload["item_code"],
                        "price_list": payload["price_list"], "uom": uom, "currency": currency, "selling": 1,
                    }.items())
                    or any(doc.get(field) not in (None, "", 0) for field in _SETUP_PRICE_GENERIC_EMPTY)
                    or (doc.get("valid_from") and (str(doc.get("valid_from")) != str(doc.get("creation"))[:10]
                                                  or str(doc.get("valid_from")) > frappe.utils.today()))
                    or Decimal(str(doc.get("price_list_rate"))) != Decimal(str(payload["price_list_rate"]))):
                return None
            return {**payload, "currency": currency, "item_price": name}
        except (InvalidOperation, LinkedFieldAccessError, frappe.DoesNotExistError, frappe.PermissionError):
            self.suppress_traceback()
            return None

    def medication_tracking_fields_available(self):
        frappe = self.frappe
        meta = frappe.get_meta("Item")
        write_levels = meta.get_permlevel_access("write")

        def permitted(fields):
            # Create is checked at the endpoint. Native insert only needs
            # Write at higher levels; it may silently reset fields otherwise.
            return self._fields_readable(meta, fields) and all(
                (level := meta.get_field(field).permlevel) == 0 or level in write_levels for field in fields
            )

        batch = permitted(("has_batch_no", "create_new_batch"))
        return batch, batch and permitted(("has_expiry_date", "shelf_life_in_days"))

    def create_inventory_product(self, payload, currency):
        frappe = self.frappe
        code = payload["code"]
        price = frappe.get_doc({
            "doctype": "Item Price", "item_code": code, "uom": payload["uom"],
            "price_list": payload["price_list"], "currency": currency,
            "price_list_rate": payload["rate"],
        })
        self._require_inventory_precision(price, "price_list_rate", "Selling rate")
        medication = None
        if payload["is_medication"]:
            medication = frappe.get_doc({
                "doctype": "Medication", "generic_name": payload["name"],
                "medication_class": payload["medication_class"], "dosage_form": payload["dosage_form"],
                "strength": payload["strength"], "strength_uom": payload["strength_uom"],
                "is_orderable": 1, "price_list": payload["price_list"],
            })
            self._require_inventory_precision(medication, "strength", "Strength")
        tracking = {}
        if payload.get("has_batch_no"):
            tracking = {"has_batch_no": 1, "create_new_batch": 0}
            if payload.get("has_expiry_date"):
                tracking.update(has_expiry_date=1, shelf_life_in_days=payload["shelf_life_in_days"])
        item = frappe.get_doc({
            "doctype": "Item", "item_code": code, "item_name": payload["name"],
            "item_group": payload["group"], "stock_uom": payload["uom"],
            "is_stock_item": 1, "is_sales_item": 1, "opening_stock": 0, "standard_rate": 0,
            **tracking,
        })
        # The unique insert is the first write. An escaping exception leaves
        # Frappe's request transaction to roll back every write on failure.
        try:
            item.insert()
        except (frappe.DuplicateEntryError, frappe.UniqueValidationError):
            self.suppress_traceback()
            frappe.throw("Item code already exists.", ItemCodeConflict)
        if item.name != code or item.item_code != code:
            frappe.throw("Native item naming must preserve the submitted item code.", frappe.ValidationError)

        if medication is not None:
            # Marley creates or updates Items from rows present at insert.
            # Saving one prelinked billable row with change_in_item=0 skips that path.
            medication.insert()
            medication.append("linked_items", {
                "item": code, "item_code": code, "item_group": payload["group"], "stock_uom": payload["uom"],
                "is_billable": 1, "change_in_item": 0, "rate": payload["rate"],
            })
            medication.save()

        price.insert()
        if price.currency != currency or price.selling != 1:
            frappe.throw("The selling price list changed. Reload product setup options.", frappe.ValidationError)
        if tracking:
            saved_item = frappe.get_doc("Item", code)
            expected = {"name": code, "item_code": code, "is_stock_item": 1, "has_serial_no": 0,
                        "has_expiry_date": 0, **tracking}
            saved_medication = frappe.get_doc("Medication", medication.name)
            links = saved_medication.get("linked_items") or []
            if (any(saved_item.get(field) != value for field, value in expected.items())
                    or len(links) != 1 or links[0].get("is_billable") != 1
                    or links[0].get("item") != code or links[0].get("item_code") != code):
                frappe.throw("Saved medication tracking or linkage did not match.", frappe.ValidationError)
        return {"item_code": code, "medication": medication.name if medication is not None else None,
                "item_price": price.name}

    def save_inventory_item(self, item, fields):
        for field, value in fields.items():
            setattr(item, field, value)
        item.save()

    def save_inventory_price(self, price, rate):
        price.price_list_rate = rate
        price.save()

    def _require_inventory_precision(self, doc, field, label):
        precision = min(doc.precision(field), 9)
        number = Decimal(str(doc.get(field)))
        if number != number.quantize(Decimal(1).scaleb(-precision)):
            self.frappe.throw(f"{label} supports at most {precision} decimal places.", self.frappe.ValidationError)

    def preview_native_invoice(self, data):
        if isinstance(data, str):
            data = json.loads(data)
        if not isinstance(data, dict) or data.get("doctype", "Sales Invoice") != "Sales Invoice":
            raise ValueError("Expected a Sales Invoice draft")
        # Company scopes the native User Permission checks and must not come from controller defaults.
        company = data.get("company")
        if not isinstance(company, str) or not company.strip():
            raise ValueError("Expected an explicit invoice company")

        def bound(invoice):
            if invoice.company != company:
                raise ValueError("Invoice company changed during preview")

        invoice = self.frappe.new_doc("Sales Invoice")
        invoice.check_permission("create")

        def fields(meta, values, children=False):
            result = {}
            for field in meta.fields:
                key = field.fieldname
                if not key or key not in values or key in {
                    "doctype", "name", "docstatus", "parent", "parenttype",
                    "parentfield", "idx", "flags", "owner", "creation",
                    "modified", "modified_by",
                }:
                    continue
                value = values[key]
                if field.fieldtype == "Table":
                    if children or not isinstance(value, list):
                        raise ValueError("Invalid invoice child table")
                    child_meta = self.frappe.get_meta(field.options)
                    if any(not isinstance(row, dict) for row in value):
                        raise ValueError("Invalid invoice child row")
                    result[key] = [fields(child_meta, row, children=True) for row in value]
                elif field.fieldtype != "Table MultiSelect":
                    if isinstance(value, (dict, list)):
                        raise ValueError("Invalid invoice field value")
                    result[key] = value
            return result

        for key, value in fields(invoice.meta, data).items():
            invoice.set(key, value)
        bound(invoice)
        invoice.check_permission("create")
        invoice.validate_higher_perm_levels()
        bound(invoice)
        invoice.check_permission("read")
        invoice.set_missing_values()
        bound(invoice)
        invoice.calculate_taxes_and_totals()
        bound(invoice)
        invoice.check_permission("read")
        invoice.apply_fieldlevel_read_permissions()
        return {"doctype": "Sales Invoice", "docstatus": 0,
                **fields(invoice.meta, invoice.as_dict())}

    def preview_native_healthcare_invoice(self, *, patient, customer, company, checked_values):
        """Unavailable: native item details can write Item Price before save."""
        return None

    def cashier_default_selling_price_list(self):
        return (
            self.frappe.new_doc("Sales Invoice").selling_price_list
            or self.frappe.defaults.get_user_default("selling_price_list")
        )

    def new_cashier_estimate(self, *, company, patient, customer, today, price_list, lines):
        """In-memory selling-price calculation only, not an invoice creation path."""
        if not self._fields_readable(self.frappe.get_meta("Sales Invoice"), ("currency", "items", "grand_total")):
            return None
        if not self._fields_readable(
            self.frappe.get_meta("Sales Invoice Item"), ("qty", "rate", "amount"), parenttype="Sales Invoice"
        ):
            return None
        doc = self.frappe.new_doc("Sales Invoice")
        doc.update({
            "company": company, "patient": patient, "customer": customer, "posting_date": today,
            "selling_price_list": price_list, "currency": "THB", "price_list_currency": "THB",
            "conversion_rate": 1, "plc_conversion_rate": 1, "items": lines, "taxes": [],
            "advances": [], "payments": [],
        })
        doc.check_permission("read")
        return doc

    def map_cashier_invoice(self, *, company, patient, customer, today, price_list, lines):
        """Map healthcare sources onto an unsaved invoice for internal review."""
        doc = self.new_cashier_estimate(
            company=company, patient=patient, customer=customer, today=today, price_list=price_list, lines=[],
        )
        if doc is None:
            return None
        if any(line["reference_dt"] == "Medication Request" for line in lines):
            doc.update({"update_stock": 0})
        doc.set_healthcare_services([
            {"dt": line["reference_dt"], "dn": line["reference_dn"], "item": line["item_code"], "qty": line["qty"]}
            for line in lines
        ])
        doc.check_permission("read")
        return doc

    def prepare_cashier_issue_defaults(self, doc):
        """Fill zeroed native item defaults on a new invoice at issue time."""
        doc.check_permission("read")
        status = getattr(doc, "docstatus", None)
        if (
            getattr(doc, "doctype", None) != "Sales Invoice"
            or not isinstance(status, int) or isinstance(status, bool) or status != 0
            or getattr(doc, "name", None) or not doc.is_new()
        ):
            return None
        items = getattr(doc, "items", None)
        if not items or any(
            type(value) not in (int, float) or value != 0
            for row in items
            for value in (getattr(row, "stock_qty", None), getattr(row, "price_list_rate", None))
        ):
            return None

        doc.set_qty_as_per_stock_uom()
        for row in items:
            row.price_list_rate = None
        doc.set_missing_item_details(for_validate=True)
        doc.calculate_taxes_and_totals()
        doc.check_permission("read")
        return doc

    @property
    def frappe(self):
        if self._frappe is None:
            import frappe

            self._frappe = frappe
        return self._frappe

    @property
    def site(self):
        return getattr(self.frappe.local, "site", None)

    def _configuration(self):
        if self._site_config is None:
            try:
                path = self.frappe.get_site_path("site_config.json")
                with open(path, encoding="utf-8") as handle:
                    loaded = json.load(handle)
            except Exception:
                loaded = {}
            self._site_config = loaded if isinstance(loaded, dict) else {}
        return self._site_config

    def refresh_site_config(self):
        """Drop the cached site configuration so the next gate rereads the file.

        Only the encounter write path calls this: it runs a second gate under the
        held lease and must see the file as it is now, not as it was when this
        request first read it. Every other route keeps the single read it already
        makes.
        """

        self._site_config = None

    def setting(self, key):
        return self._configuration().get(key)

    def linked_resolve(self, ref):
        """Resolve identity only; native permissions remain authoritative."""
        from types import SimpleNamespace
        from clinic_ui.core import config, appointment_write
        from clinic_ui.endpoints import appointments

        fixtures = config._appointment_allowlist(self.setting(config.APPOINTMENTS_KEY))
        if fixtures is None or any(alias == ref for alias, _ in fixtures):
            raise LinkedEncounterError("invalid appointment reference")
        if ref.startswith(appointment_write.ALIAS_PREFIX):
            if not appointment_write.is_alias_shaped(ref):
                raise LinkedEncounterError("invalid appointment reference")
            secret = self.setting(config.EPOCH_SECRET_KEY)
            if not isinstance(secret, str) or len(secret.encode("utf-8")) < 32:
                raise LinkedEncounterError("invalid appointment reference")
            settings = SimpleNamespace(epoch_secret=secret.encode("utf-8"))
            matches = [item for item in appointments.discover_booked(self, settings)
                       if item.workspace_appointment_id == ref]
            if len(matches) != 1:
                raise LinkedEncounterError("invalid appointment reference")
            return matches[0].native_appointment_id
        return ref

    def insert_lab_report(self, values):
        doc = self.frappe.get_doc(values)
        doc.insert()
        return doc

    def payment_evidence_jpeg_bytes(self, content):
        """Predict the native JPEG storage policy without changing it."""
        if self.frappe.get_system_settings("strip_exif_metadata_from_uploaded_images"):
            from frappe.utils.image import strip_exif_data

            return strip_exif_data(content, "image/jpeg")
        return content

    def insert_payment_evidence(self, payment, filename, content):
        """Insert only a private File on the already checked Payment Entry."""
        doc = self.frappe.get_doc({
            "doctype": "File", "file_name": filename, "content": content,
            "is_private": 1, "attached_to_doctype": finance_contract.PAYMENT_DOCTYPE,
            "attached_to_name": payment,
        })
        doc.check_permission("create")
        doc.insert()
        return doc

    def insert_batch_master(self, doc):
        """Insert one caller-authorized new Batch through the native controller.

        The endpoint has already checked the item, native naming mode, field
        visibility and the caller's own Batch create authority. This seam is
        Batch-specific, inserts with the installed controller and returns the
        persisted document; it never passes a permission bypass and is not a
        general-purpose insertion helper.
        """

        if getattr(doc, "doctype", None) != "Batch" or getattr(doc, "name", None):
            raise ValueError("batch master insert requires a new Batch document")
        doc.insert()
        return doc

    def _new_dispensing_pick(self, company):
        return self.frappe.new_doc(
            "Pick List", company=company, purpose="Delivery", pick_manually=1,
            per_delivered=0, delivery_status="Not Delivered", customer=None, customer_name=None,
            parent_warehouse=None, material_request=None, work_order=None, amended_from=None,
        )

    def _insert_dispensing_pick(self, pick):
        status = getattr(pick, "docstatus", None)
        if (
            getattr(pick, "doctype", None) != "Pick List"
            or not isinstance(status, int) or isinstance(status, bool) or status != 0
            or getattr(pick, "name", None) or not pick.is_new()
        ):
            raise ValueError("dispensing pick insert requires a new Pick List draft")
        pick.insert()

    def _submit_dispensing_pick(self, pick):
        status = getattr(pick, "docstatus", None)
        name = getattr(pick, "name", None)
        if (
            getattr(pick, "doctype", None) != "Pick List"
            or not isinstance(status, int) or isinstance(status, bool) or status != 0
            or not is_valid_text(name, 140) or name != name.strip() or pick.is_new()
        ):
            raise ValueError("dispensing pick submit requires an existing Pick List draft")
        pick.submit()

    def _linked_fields(self, doctype, fields, ptype="read", parent_meta=None):
        meta = self.frappe.get_meta(doctype)
        authority = parent_meta or meta
        levels = set(authority.get_permlevel_access(ptype, user=self.frappe.session.user))
        masks = meta.get_masked_fields()
        if masks is None:
            raise LinkedFieldAccessError("field access unavailable")
        masked = {getattr(item, "fieldname", None) for item in masks}
        for field in fields:
            definition = meta.get_field(field)
            if definition is None or definition.permlevel not in levels or field in masked:
                raise LinkedFieldAccessError("field access denied")
        return meta

    def linked_context(self, ref):
        doc = self.frappe.get_doc("Patient Appointment", ref)
        return self._linked_context_from_doc(doc)

    def _linked_context_from_doc(self, doc):
        doc.check_permission("read")
        self._linked_fields("Patient Appointment", (
            "patient", "practitioner", "status", "procedure_template",
            "therapy_type", "template_dt",
        ))
        if not doc.patient or not doc.practitioner:
            raise LinkedEncounterError("appointment missing clinical identity")
        self.frappe.get_doc("Patient", doc.patient).check_permission("read")
        return {
            "appointment": doc.name,
            "patient": doc.patient,
            "practitioner": doc.practitioner,
            "status": doc.status,
            "_alternative": bool(doc.procedure_template or doc.therapy_type
                                 or doc.template_dt in ("Therapy Type", "Clinical Procedure Template", "Observation Template")),
        }

    def _linked_doc(self, context, encounter_id):
        doc = self.frappe.get_doc("Patient Encounter", encounter_id)
        self._linked_validate_doc(context, doc)
        return doc

    def _linked_validate_doc(self, context, doc):
        doc.check_permission("read")
        self._linked_fields("Patient Encounter", ("appointment", "patient", "practitioner"))
        if (doc.appointment != context["appointment"] or doc.patient != context["patient"]
                or doc.practitioner != context["practitioner"]):
            raise LinkedEncounterError("encounter identity mismatch")

    def _linked_map(self, context):
        from healthcare.healthcare.doctype.patient_appointment.patient_appointment import make_encounter
        doc = make_encounter(context["appointment"])
        if (doc.appointment != context["appointment"] or doc.patient != context["patient"]
                or doc.practitioner != context["practitioner"]):
            raise LinkedEncounterError("mapped identity mismatch")
        return doc

    def linked_find(self, context):
        from clinic_ui.runtime.production_linked import _linked_encounter_rows

        rows = _linked_encounter_rows(self, context["appointment"])
        if len(rows) > 1:
            raise LinkedEncounterError("ambiguous linked encounter")
        if not rows:
            if context["status"] not in ("Open", "Checked In", "Confirmed", "Scheduled") or context["_alternative"]:
                raise LinkedEncounterError("appointment not eligible")
            self._linked_map(context)
            return None
        doc = self._linked_doc(context, rows[0]["name"])
        return {"id": doc.name, "modified": str(doc.modified), "docstatus": int(doc.docstatus)}

    def _linked_note(self, context, encounter_id, note_id, *, for_update=False):
        if for_update:
            note = self.frappe.get_doc("Clinical Note", note_id, for_update=True)
        else:
            note = self.frappe.get_doc("Clinical Note", note_id)
        note.check_permission("read")
        self._linked_fields("Clinical Note", (
            "patient", "practitioner", "reference_doc", "reference_name", "note", "clinical_note_type",
        ))
        self._validate_linked_note_identity(context, encounter_id, note)
        return note

    def _validate_linked_note_identity(self, context, encounter_id, note):
        if (note.patient != context["patient"] or note.practitioner != context["practitioner"]
                or note.reference_doc != "Patient Encounter" or note.reference_name != encounter_id
                or not is_ordinary_note_type(getattr(note, "clinical_note_type", ...))):
            raise LinkedNoteMismatch("note identity mismatch")

    @staticmethod
    def _insert_ordinary_clinical_note(note):
        if not is_ordinary_note_type(getattr(note, "clinical_note_type", ...)):
            raise LinkedNoteMismatch("note identity mismatch")
        note.insert()
        if not is_ordinary_note_type(getattr(note, "clinical_note_type", ...)):
            raise LinkedNoteMismatch("note identity mismatch")

    def _save_locked_linked_note(self, context, encounter_id, incoming):
        note_id = incoming["id"]
        if note_id is None:
            fields = ("patient", "practitioner", "reference_doc", "reference_name", "note")
            self._linked_fields("Clinical Note", fields, "read")
            self._linked_fields("Clinical Note", fields, "write")
            note = self.frappe.new_doc("Clinical Note")
            note.patient = context["patient"]
            note.practitioner = context["practitioner"]
            note.reference_doc = "Patient Encounter"
            note.reference_name = encounter_id
            note.note = incoming["text"]
            note.check_permission("create")
            self._insert_ordinary_clinical_note(note)
            note.check_permission("read")
        else:
            note = self._linked_note(context, encounter_id, note_id, for_update=True)
            if note.name != note_id or not note.modified or str(note.modified) != incoming["modified"]:
                raise LinkedEncounterError("stale note")
            note.check_permission("write")
            self._linked_fields("Clinical Note", ("note",), "write")
            note.note = incoming["text"]
            note.save()
        self._validate_linked_note_identity(context, encounter_id, note)
        if not note.name or not note.modified or (note_id is not None and note.name != note_id):
            raise LinkedEncounterError("invalid saved note")

    def _linked_notes(self, context, encounter_id, offset):
        unavailable = {"state": "unavailable", "items": [], "next_offset": None}
        try:
            self._linked_fields("Clinical Note", (
                "patient", "practitioner", "reference_doc", "reference_name", "note", "clinical_note_type",
            ))
            rows = self.frappe.get_list("Clinical Note", filters={
                "reference_doc": "Patient Encounter", "reference_name": encounter_id,
                "patient": context["patient"], "practitioner": context["practitioner"],
                "clinical_note_type": ["!=", MEDICAL_CERTIFICATE_NOTE_TYPE],
            }, fields=["name"], order_by="name asc", start=offset, page_length=21)
            items = []
            for row in rows[:20]:
                note = self._linked_note(context, encounter_id, row["name"])
                items.append({"id": note.name, "modified": str(note.modified), "text": note.note})
            next_offset = None
            if len(rows) > 20:
                try:
                    self._linked_note(context, encounter_id, rows[20]["name"])
                except (self.frappe.PermissionError, self.frappe.DoesNotExistError,
                        LinkedFieldAccessError, LinkedNoteMismatch):
                    pass
                else:
                    next_offset = offset + 20
            return {"state": "available", "items": items,
                    "next_offset": next_offset}
        except (self.frappe.PermissionError, self.frappe.DoesNotExistError,
                LinkedFieldAccessError, LinkedNoteMismatch):
            return unavailable

    def _linked_medication_schema(self, ptype="read"):
        parent = self._linked_fields("Patient Encounter", ("drug_prescription",), ptype)
        table = parent.get_field("drug_prescription")
        if table.options != "Drug Prescription":
            raise LinkedFieldAccessError("medication table unavailable")
        meta = self.frappe.get_meta("Drug Prescription")
        layout = {"Section Break", "Column Break", "Tab Break", "HTML", "Heading"}
        definitions = getattr(meta, "fields", None)
        if not isinstance(definitions, (list, tuple)):
            raise LinkedFieldAccessError("medication schema unavailable")
        if any(getattr(field, "fieldname", None) and not isinstance(getattr(field, "fieldtype", None), str)
               for field in definitions):
            raise LinkedFieldAccessError("medication schema unavailable")
        fields = [field.fieldname for field in definitions
                  if getattr(field, "fieldname", None) and getattr(field, "fieldtype", None) not in layout]
        expected = {
            "medication": ("Link", "Medication"),
            "drug_code": ("Link", "Item"),
            "dosage": ("Link", "Prescription Dosage"),
            "period": ("Link", "Prescription Duration"),
            "dosage_form": ("Link", "Dosage Form"),
            "medication_request": ("Data", None),
            "strength_uom": ("Link", "UOM"),
            "intent": ("Link", "Code Value"),
            "priority": ("Link", "Code Value"),
            "comment": ("Small Text", None),
            "interval": ("Int", None),
            "interval_uom": ("Select", None),
            "strength": ("Float", None),
            "dosage_by_interval": ("Check", None),
            "number_of_repeats_allowed": ("Float", None),
            "update_schedule": ("Check", None),
        }
        if not set(expected).issubset(fields):
            raise LinkedFieldAccessError("medication fields unavailable")
        if any(len([field for field in definitions if getattr(field, "fieldname", None) == key
                    and getattr(field, "fieldtype", None) == kind
                    and (target is None or getattr(field, "options", None) == target)]) != 1
               or fields.count(key) != 1 for key, (kind, target) in expected.items()):
            raise LinkedFieldAccessError("medication link schema unavailable")
        self._linked_fields("Drug Prescription", fields, "read", parent)
        if ptype == "write":
            self._linked_fields("Drug Prescription", ("medication", "drug_code", "dosage", "period", "dosage_form"), "write", parent)
        return fields

    def _linked_medication_pair(self, medication_name, item_name):
        medication_meta = self._linked_fields(
            "Medication", ("generic_name", "disabled", "is_orderable", "linked_items")
        )
        table = medication_meta.get_field("linked_items")
        if (table is None or getattr(table, "fieldtype", None) != "Table"
                or table.options != "Medication Linked Item"):
            raise LinkedFieldAccessError("medication links unavailable")
        child_meta = self._linked_fields(
            "Medication Linked Item", ("item",),
            parent_meta=medication_meta,
        )
        if child_meta.get_field("item").options != "Item":
            raise LinkedFieldAccessError("medication item link unavailable")
        medication = self.frappe.get_doc("Medication", medication_name)
        medication.check_permission("read")
        if medication.disabled or not medication.is_orderable:
            raise LinkedEncounterError("medication unavailable")
        matches = [
            row for row in (getattr(medication, "linked_items", None) or [])
            if self._row_value(row, "parent") == medication_name
            and self._row_value(row, "parenttype") == "Medication"
            and self._row_value(row, "parentfield") == "linked_items"
            and self._row_value(row, "item") == item_name
        ]
        if not matches:
            raise LinkedEncounterError("medication item pair unavailable")
        item_meta = self._linked_fields("Item", ("item_name", "disabled", "is_stock_item"))
        item = self.frappe.get_doc("Item", item_name)
        item.check_permission("read")
        if item.disabled or not item.is_stock_item:
            raise LinkedEncounterError("medication item unavailable")
        return item, item_meta

    def _linked_medication_strength(self, row, lock=False):
        strength = self._row_value(row, "strength")
        uom = self._row_value(row, "strength_uom")
        if strength in (None, "", 0, 0.0, False) and uom in (None, ""):
            return None
        if isinstance(strength, bool) or not isinstance(strength, (int, float, Decimal)):
            raise LinkedEncounterError("invalid medication strength")
        value = Decimal(str(strength))
        if (not value.is_finite() or value <= 0 or not isinstance(uom, str)
                or not uom or uom != uom.strip()):
            raise LinkedEncounterError("invalid medication strength")
        parent = self._linked_fields("Patient Encounter", ("drug_prescription",))
        child = self._linked_fields(
            "Drug Prescription", ("strength", "strength_uom"), parent_meta=parent,
        )
        source = self._linked_fields("Medication", ("strength", "strength_uom"))
        for meta in (child, source):
            strength_field = meta.get_field("strength")
            uom_field = meta.get_field("strength_uom")
            if (strength_field is None or strength_field.fieldtype != "Float"
                    or uom_field is None or uom_field.fieldtype != "Link"
                    or uom_field.options != "UOM"):
                raise LinkedFieldAccessError("medication strength schema unavailable")
        name = self._row_value(row, "medication")
        medication = (
            self.frappe.get_doc("Medication", name, for_update=True)
            if lock else self.frappe.get_doc("Medication", name)
        )
        medication.check_permission("read")
        self.frappe.get_doc("UOM", uom).check_permission("read")
        master_strength = getattr(medication, "strength", None)
        if (medication.disabled or not medication.is_orderable
                or isinstance(master_strength, bool)
                or not isinstance(master_strength, (int, float, Decimal))
                or not Decimal(str(master_strength)).is_finite()
                or Decimal(str(master_strength)) != value
                or getattr(medication, "strength_uom", None) != uom):
            raise LinkedEncounterError("medication strength mismatch")
        return (value, uom)

    def _linked_medication_derived(self, row, lock=False, lock_item=False):
        name = self._row_value(row, "drug_name")
        interval = self._row_value(row, "interval")
        unit = self._row_value(row, "interval_uom")
        if interval not in (None, "", 0, 0.0, False):
            raise LinkedEncounterError("unsupported medication interval")
        if name in (None, "") and unit in (None, ""):
            return
        parent = self._linked_fields("Patient Encounter", ("drug_prescription",))
        child = self._linked_fields(
            "Drug Prescription", ("drug_name", "interval", "interval_uom"),
            parent_meta=parent,
        )
        if any(child.get_field(field).fieldtype != kind for field, kind in (
            ("drug_name", "Data"), ("interval", "Int"), ("interval_uom", "Select"),
        )):
            raise LinkedFieldAccessError("medication defaults schema unavailable")
        if name not in (None, ""):
            item, _ = self._linked_medication_pair(
                self._row_value(row, "medication"), self._row_value(row, "drug_code"),
            )
            if lock_item:
                item = self.frappe.get_doc(
                    "Item", self._row_value(row, "drug_code"), for_update=True,
                )
                item.check_permission("read")
                if item.disabled or not item.is_stock_item:
                    raise LinkedEncounterError("medication item unavailable")
            if not isinstance(name, str) or name != item.item_name:
                raise LinkedEncounterError("medication name mismatch")
        if unit not in (None, ""):
            meta = self._linked_fields("Medication", ("default_interval_uom",))
            if meta.get_field("default_interval_uom").fieldtype != "Select":
                raise LinkedFieldAccessError("medication defaults schema unavailable")
            medication_name = self._row_value(row, "medication")
            medication = (
                self.frappe.get_doc("Medication", medication_name, for_update=True)
                if lock else self.frappe.get_doc("Medication", medication_name)
            )
            medication.check_permission("read")
            if (medication.disabled or not medication.is_orderable
                    or unit not in ("Day", "Hour")
                    or unit != getattr(medication, "default_interval_uom", None)):
                raise LinkedEncounterError("medication interval unit mismatch")

    def prescription_choices(self, context, search="", medication=None):
        # `context` is built from the permission-checked linked appointment.
        if not isinstance(context.get("appointment"), str):
            raise LinkedEncounterError("linked visit unavailable")
        if medication is None:
            medication_meta = self._linked_fields(
                "Medication", ("generic_name", "disabled", "is_orderable")
            )
            rows = self.frappe.get_list(
                "Medication",
                filters={"disabled": 0, "is_orderable": 1},
                or_filters=(
                    [["Medication", "name", "like", f"%{search}%"],
                     ["Medication", "generic_name", "like", f"%{search}%"]]
                    if search else None
                ),
                fields=["name", "generic_name"],
                order_by="name asc",
                page_length=21,
            )
            items = []
            for row in rows[:20]:
                name = row.get("name")
                if not isinstance(name, str) or not name:
                    raise LinkedFieldAccessError("medication choice unavailable")
                document = self.frappe.get_doc("Medication", name)
                document.check_permission("read")
                if document.disabled or not document.is_orderable:
                    continue
                label = row.get("generic_name")
                items.append({
                    "id": name,
                    "label": label.strip() if isinstance(label, str) and label.strip() else name,
                })
            return {"items": items, "complete": len(rows) <= 20}

        medication_meta = self._linked_fields(
            "Medication", ("generic_name", "disabled", "is_orderable", "linked_items")
        )
        medication_doc = self.frappe.get_doc("Medication", medication)
        medication_doc.check_permission("read")
        if medication_doc.disabled or not medication_doc.is_orderable:
            return {"items": [], "complete": True}
        child_meta = self._linked_fields(
            "Medication Linked Item", ("item",),
            parent_meta=medication_meta,
        )
        table = medication_meta.get_field("linked_items")
        if (table.options != "Medication Linked Item"
                or child_meta.get_field("item").options != "Item"):
            raise LinkedFieldAccessError("medication links unavailable")
        self._linked_fields("Item", ("item_name", "disabled", "is_stock_item"))
        linked_ids = set()
        for row in (getattr(medication_doc, "linked_items", None) or []):
            if (self._row_value(row, "parent") != medication
                    or self._row_value(row, "parenttype") != "Medication"
                    or self._row_value(row, "parentfield") != "linked_items"):
                continue
            item_name = self._row_value(row, "item")
            if not isinstance(item_name, str) or not item_name:
                continue
            linked_ids.add(item_name)
        choices = []
        for item_name in sorted(linked_ids):
            item = self.frappe.get_doc("Item", item_name)
            item.check_permission("read")
            if item.disabled or not item.is_stock_item:
                continue
            label = getattr(item, "item_name", None)
            label = label.strip() if isinstance(label, str) and label.strip() else item_name
            if search and search.casefold() not in (item_name + " " + label).casefold():
                continue
            choices.append({"id": item_name, "label": label})
            if len(choices) == 21:
                return {"items": choices[:20], "complete": False}
        return {"items": choices, "complete": True}

    def _linked_procedure_schema(self, permission="read"):
        meta = self._linked_fields("Patient Encounter", ("procedure_prescription",), permission)
        table = meta.get_field("procedure_prescription")
        if table.fieldtype != "Table" or table.options != "Procedure Prescription":
            raise LinkedFieldAccessError("procedure prescriptions unavailable")
        if permission == "write":
            child = self._linked_fields(
                "Procedure Prescription", ("procedure", "no_of_sessions"),
                "write", parent_meta=meta,
            )
            read_child = self._linked_fields(
                "Procedure Prescription", ("service_request",),
                "read", parent_meta=meta,
            )
        else:
            child = self._linked_fields(
                "Procedure Prescription", ("procedure", "no_of_sessions", "service_request"),
                "read", parent_meta=meta,
            )
            read_child = child
        expected = {
            "procedure": ("Link", "Clinical Procedure Template"),
            "no_of_sessions": ("Int", None),
            "service_request": ("Data", None),
        }
        if any(
            (read_child if field == "service_request" else child).get_field(field).fieldtype != fieldtype
            or (options is not None and
                (read_child if field == "service_request" else child).get_field(field).options != options)
            for field, (fieldtype, options) in expected.items()
        ) or not child.get_field("procedure").reqd:
            raise LinkedFieldAccessError("procedure prescription schema unavailable")
        return child

    def validate_procedure_template(self, name):
        """Read the eligible template and its exact Item under Doctor authority."""
        unavailable = "procedure template unavailable"
        if not is_procedure_template_name(name):
            raise LinkedEncounterError(unavailable)
        frappe = self.frappe
        try:
            template = frappe.get_doc("Clinical Procedure Template", name)
            template.check_permission("read")
            self._linked_fields(
                "Clinical Procedure Template",
                ("template", "disabled", "is_billable", "consume_stock", "item"),
            )
            if (
                template.name != name
                or template.disabled != 0
                or template.is_billable != 1
                or template.consume_stock != 0
                or not is_valid_identifier(template.item)
            ):
                raise LinkedEncounterError(unavailable)
            item = frappe.get_doc("Item", template.item)
            item.check_permission("read")
            self._linked_fields("Item", ("disabled", "is_sales_item", "is_stock_item"))
            if (
                item.name != template.item
                or item.disabled != 0
                or item.is_sales_item != 1
                or item.is_stock_item != 0
            ):
                raise LinkedEncounterError(unavailable)
            return template, item
        except (frappe.PermissionError, frappe.DoesNotExistError):
            self.suppress_traceback()
            raise LinkedEncounterError(unavailable) from None
        except LinkedFieldAccessError:
            raise LinkedEncounterError(unavailable) from None

    def procedure_choices(self, context, search=""):
        if not isinstance(context.get("appointment"), str):
            raise LinkedEncounterError("linked visit unavailable")
        template_meta = self._linked_fields(
            "Clinical Procedure Template", ("template", "disabled", "is_billable", "consume_stock"),
            "read",
        )
        if (template_meta.get_field("template").fieldtype != "Data"
                or template_meta.get_field("disabled").fieldtype != "Check"):
            raise LinkedFieldAccessError("procedure templates unavailable")
        rows = self.frappe.get_list(
            "Clinical Procedure Template",
            filters={"disabled": 0, "is_billable": 1, "consume_stock": 0},
            or_filters=(
                [["Clinical Procedure Template", "name", "like", f"%{search}%"],
                 ["Clinical Procedure Template", "template", "like", f"%{search}%"]]
                if search else None
            ),
            fields=["name", "template"],
            order_by="name asc",
            page_length=21,
        )
        items = []
        for row in rows[:20]:
            name = row.get("name")
            if not isinstance(name, str) or not name:
                raise LinkedFieldAccessError("procedure choice unavailable")
            try:
                template, _ = self.validate_procedure_template(name)
            except LinkedEncounterError:
                continue
            label = template.template
            items.append({
                "id": name,
                "label": label.strip() if isinstance(label, str) and label.strip() else name,
            })
        return {"items": items, "complete": len(rows) <= 20}

    def _linked_lab_schema(self, permission="read"):
        meta = self._linked_fields(
            "Patient Encounter", ("lab_test_prescription",), permission
        )
        table = meta.get_field("lab_test_prescription")
        if table.fieldtype != "Table" or table.options != "Lab Prescription":
            raise LinkedFieldAccessError("lab prescriptions unavailable")
        child_fields = ("lab_test_code", "service_request") if permission == "read" else ("lab_test_code",)
        child = self._linked_fields(
            "Lab Prescription", child_fields, permission, parent_meta=meta
        )
        code = child.get_field("lab_test_code")
        if code.fieldtype != "Link" or code.options != "Lab Test Template":
            raise LinkedFieldAccessError("lab prescription schema unavailable")
        if permission == "read" and child.get_field("service_request").fieldtype != "Data":
            raise LinkedFieldAccessError("lab prescription request field unavailable")
        return child

    def lab_choices(self, context, search=""):
        if not isinstance(context.get("appointment"), str):
            raise LinkedEncounterError("linked visit unavailable")
        template_meta = self._linked_fields(
            "Lab Test Template", ("lab_test_name", "disabled"), "read"
        )
        if (template_meta.get_field("lab_test_name").fieldtype != "Data"
                or template_meta.get_field("disabled").fieldtype != "Check"):
            raise LinkedFieldAccessError("lab templates unavailable")
        rows = self.frappe.get_list(
            "Lab Test Template",
            filters={"disabled": 0},
            or_filters=(
                [["Lab Test Template", "name", "like", f"%{search}%"],
                 ["Lab Test Template", "lab_test_name", "like", f"%{search}%"]]
                if search else None
            ),
            fields=["name", "lab_test_name"],
            order_by="name asc",
            page_length=21,
        )
        items = []
        for row in rows[:20]:
            name = row.get("name")
            if not isinstance(name, str) or not name:
                raise LinkedFieldAccessError("lab choice unavailable")
            template = self.frappe.get_doc("Lab Test Template", name)
            template.check_permission("read")
            if template.disabled:
                continue
            label = template.lab_test_name
            items.append({
                "id": name,
                "label": label.strip() if isinstance(label, str) and label.strip() else name,
            })
        return {"items": items, "complete": len(rows) <= 20}

    def _apply_linked_labs(self, doc, additions):
        self._linked_lab_schema("write")
        templates = []
        for name in additions:
            template = self.frappe.get_doc("Lab Test Template", name)
            template.check_permission("read")
            if template.disabled:
                raise LinkedEncounterError("lab template unavailable")
            templates.append(name)
        for name in templates:
            doc.append("lab_test_prescription", {"lab_test_code": name})

    def _linked_labs(self, doc):
        unavailable = {"state": "unavailable", "items": [], "complete": False}
        try:
            self._linked_lab_schema("read")
            rows = getattr(doc, "lab_test_prescription", None)
            if not isinstance(rows, (list, tuple)):
                raise LinkedFieldAccessError("lab rows unavailable")
            items = []
            seen_ids = set()
            for row in rows[:100]:
                row_id = self._row_value(row, "name")
                if (not isinstance(row_id, str) or not is_valid_identifier(row_id)
                        or row_id in seen_ids):
                    raise LinkedFieldAccessError("lab row identity unavailable")
                seen_ids.add(row_id)
                code = self._row_value(row, "lab_test_code")
                if not isinstance(code, str) or not code:
                    raise LinkedFieldAccessError("lab template reference unavailable")
                self.frappe.get_doc("Lab Test Template", code).check_permission("read")
                items.append({
                    "id": row_id,
                    "lab_test_code": code,
                    "issued": bool(self._row_value(row, "service_request")),
                })
            return {"state": "available", "items": items, "complete": len(rows) <= 100}
        except (
            self.frappe.PermissionError, self.frappe.DoesNotExistError,
            LinkedFieldAccessError, AttributeError, TypeError,
        ):
            return unavailable

    def _apply_linked_procedures(self, doc, additions):
        self._linked_procedure_schema("write")
        # Validate all additions before appending any child row.
        for name in additions:
            self.validate_procedure_template(name)
        for name in additions:
            doc.append("procedure_prescription", {
                "procedure": name,
                "no_of_sessions": 1,
            })

    def _linked_procedures(self, doc):
        unavailable = {"state": "unavailable", "items": [], "complete": False}
        try:
            self._linked_procedure_schema("read")
            rows = getattr(doc, "procedure_prescription", None)
            if not isinstance(rows, (list, tuple)):
                raise LinkedFieldAccessError("procedure rows unavailable")
            items = []
            seen_ids = set()
            for row in rows[:100]:
                row_id = self._row_value(row, "name")
                if (not isinstance(row_id, str) or not is_valid_identifier(row_id)
                        or row_id in seen_ids):
                    raise LinkedFieldAccessError("procedure row identity unavailable")
                seen_ids.add(row_id)
                name = self._row_value(row, "procedure")
                if not isinstance(name, str) or not name:
                    raise LinkedFieldAccessError("procedure reference unavailable")
                self.frappe.get_doc("Clinical Procedure Template", name).check_permission("read")
                items.append({
                    "id": row_id,
                    "procedure": name,
                    "issued": bool(self._row_value(row, "service_request")),
                })
            return {"state": "available", "items": items, "complete": len(rows) <= 100}
        except (
            self.frappe.PermissionError, self.frappe.DoesNotExistError,
            LinkedFieldAccessError, AttributeError, TypeError,
        ):
            return unavailable

    def _apply_linked_medications(self, doc, operations, is_new=False):
        self._linked_medication_schema("write")
        if is_new and operations["edit"]:
            raise LinkedEncounterError("medication edit requires a persisted draft")
        if operations["edit"]:
            projected = self._linked_medications(doc)
            visible = {row["id"] for row in projected["items"] if row["supported"]}
            if projected["state"] != "available" or any(row["id"] not in visible for row in operations["edit"]):
                raise LinkedEncounterError("medication row unavailable or unsupported")
        for edit in operations["edit"]:
            rows = [row for row in doc.drug_prescription if self._row_value(row, "name") == edit["id"]]
            if len(rows) != 1 or not self._linked_medication_supported(rows[0], self._linked_medication_schema()):
                raise LinkedEncounterError("medication row unavailable or unsupported")
            row = rows[0]
            for key, doctype in (("dosage", "Prescription Dosage"), ("period", "Prescription Duration"), ("dosage_form", "Dosage Form")):
                self.frappe.get_doc(doctype, edit[key]).check_permission("read")
                if isinstance(row, dict):
                    row[key] = edit[key]
                else:
                    row.set(key, edit[key])
        for add in operations["add"]:
            self._linked_medication_pair(add["medication"], add["drug_code"])
            for key, doctype in (("dosage", "Prescription Dosage"), ("period", "Prescription Duration"), ("dosage_form", "Dosage Form")):
                self.frappe.get_doc(doctype, add[key]).check_permission("read")
            doc.append("drug_prescription", add)

    def _linked_medication_supported(self, row, fields):
        allowed = {"drug_code", "drug_name", "dosage", "period", "dosage_form",
                   "medication", "medication_request", "update_schedule", "strength", "strength_uom",
                   "interval_uom"}
        try:
            self._linked_medication_strength(row)
            self._linked_medication_derived(row)
        except (self.frappe.PermissionError, self.frappe.DoesNotExistError,
                LinkedFieldAccessError, LinkedEncounterError):
            return False
        return (
            all(isinstance(self._row_value(row, key), str) and self._row_value(row, key).strip()
                for key in ("drug_code", "dosage", "period", "dosage_form"))
            and not self._row_value(row, "medication_request")
            and all(self._row_value(row, key) in (None, "", 0, 0.0, False)
                    for key in fields if key not in allowed)
            and self._row_value(row, "update_schedule") in (None, 1, True)
        )

    def _linked_medications(self, doc, display_identity=False):
        unavailable = {"state": "unavailable", "items": [], "complete": False}
        try:
            fields = self._linked_medication_schema()
            rows = doc.drug_prescription
            items = []
            checked = set()
            restricted_uom = False
            references = {
                "medication": "Medication",
                "drug_code": "Item", "dosage": "Prescription Dosage",
                "period": "Prescription Duration", "dosage_form": "Dosage Form",
                "medication_request": "Medication Request", "strength_uom": "UOM",
                "intent": "Code Value", "priority": "Code Value",
            }
            for row in rows[:100]:
                for field, doctype in references.items():
                    value = self._row_value(row, field)
                    if value in (None, ""):
                        continue
                    if not isinstance(value, str) or not value.strip():
                        raise LinkedFieldAccessError("medication reference unavailable")
                    ref = (doctype, value)
                    if ref not in checked:
                        try:
                            self.frappe.get_doc(doctype, value).check_permission("read")
                        except self.frappe.PermissionError:
                            if not display_identity or field != "strength_uom":
                                raise
                            restricted_uom = True
                        checked.add(ref)
                items.append({
                    "id": self._row_value(row, "name"),
                    **{key: self._row_value(row, key) for key in
                       ("medication", "drug_code", "dosage", "period", "dosage_form", "medication_request")},
                    "details": {key: self._row_value(row, key) for key in (
                        "comment", "interval", "interval_uom", "strength",
                        "strength_uom", "dosage_by_interval", "number_of_repeats_allowed",
                        "intent", "priority", "update_schedule",
                    )},
                    "supported": self._linked_medication_supported(row, fields),
                })
            if restricted_uom:
                display_items = []
                seen = set()
                for row in rows[:100]:
                    row_id = self._row_value(row, "name")
                    medication = self._row_value(row, "medication")
                    item = self._row_value(row, "drug_code")
                    if (self._row_value(row, "doctype") != "Drug Prescription"
                            or self._row_value(row, "parent") != doc.name
                            or self._row_value(row, "parenttype") != "Patient Encounter"
                            or self._row_value(row, "parentfield") != "drug_prescription"
                            or any(not isinstance(value, str) or not is_valid_identifier(value)
                                   for value in (row_id, medication, item))
                            or row_id in seen):
                        continue
                    seen.add(row_id)
                    try:
                        self._linked_medication_pair(medication, item)
                    except (self.frappe.PermissionError, self.frappe.DoesNotExistError,
                            LinkedFieldAccessError, LinkedEncounterError):
                        continue
                    display_items.append({"id": row_id, "medication": medication, "drug_code": item})
                if display_items:
                    unavailable["display_items"] = display_items
                return unavailable
            return {"state": "available", "items": items, "complete": len(rows) <= 100}
        except (self.frappe.PermissionError, self.frappe.DoesNotExistError, LinkedFieldAccessError):
            return unavailable

    def linked_project(self, context, encounter, note_offset=0, *, include_labs=False):
        public_context = {key: value for key, value in context.items() if not key.startswith("_")}
        if encounter is None:
            result = {
                "context": public_context, "encounter": None,
                "medications": {"state": "available", "items": [], "complete": True},
                "procedures": {"state": "available", "items": [], "complete": True},
                "notes": {"state": "available", "items": [], "next_offset": None},
            }
            if include_labs:
                result["lab_tests"] = {
                    "state": "available", "items": [], "complete": True,
                }
            return result
        doc = self.frappe.get_doc("Patient Encounter", encounter["id"])
        return self._linked_project_doc(
            context, encounter, doc, note_offset, display_identity=True,
            include_labs=include_labs,
        )

    def _linked_project_doc(self, context, encounter, doc, note_offset=0,
                            display_identity=False, include_labs=False):
        self._linked_validate_doc(context, doc)
        if doc.name != encounter["id"]:
            raise LinkedEncounterError("encounter identity mismatch")
        public_context = {key: value for key, value in context.items() if not key.startswith("_")}
        meta = self.frappe.get_meta("Patient Encounter")
        symptoms = self._encounter_read_children(doc, meta, "symptoms", "Patient Encounter Symptom", "complaint")
        diagnoses = self._encounter_read_children(doc, meta, "diagnosis", "Patient Encounter Diagnosis", "diagnosis")
        if symptoms is None or diagnoses is None:
            raise LinkedEncounterError("clinical fields unavailable")
        result = {
            "context": public_context,
            "encounter": {**encounter, "symptoms": symptoms, "diagnoses": diagnoses},
            "medications": self._linked_medications(doc, display_identity=display_identity),
            "procedures": self._linked_procedures(doc),
            "notes": self._linked_notes(context, doc.name, note_offset),
        }
        if include_labs:
            result["lab_tests"] = self._linked_labs(doc)
        return result

    def _persist_linked_draft(self, doc, is_new):
        if is_new:
            doc.insert()
        else:
            doc.save()

    def _submit_linked_encounter_native(self, doc):
        rows = getattr(doc, "procedure_prescription", None)
        if not rows:
            doc.submit()
            return

        doc.check_permission("submit")
        self._linked_procedure_schema()
        expected = {}
        for row in rows:
            child = self._row_value(row, "name")
            template = self._row_value(row, "procedure")
            quantity = self._row_value(row, "no_of_sessions")
            prior_request = self._row_value(row, "service_request")
            if not is_valid_identifier(child) or child in expected:
                raise LinkedEncounterError("procedure order unavailable")
            if quantity != 1:
                raise LinkedEncounterError("procedure prescriptions require one session")
            _, item = self.validate_procedure_template(template)
            expected[child] = (template, item.name, quantity, prior_request)
        identity = {
            field: getattr(doc, field)
            for field in ("name", "appointment", "patient", "company", "practitioner")
        }
        doc.submit()
        self._verify_submitted_procedure_orders(identity, expected)

    def _verify_submitted_procedure_orders(self, identity, expected):
        """Verify persisted native links; any failure must abort the submit transaction."""
        unavailable = "procedure order unavailable"
        frappe = self.frappe
        try:
            encounter = frappe.get_doc("Patient Encounter", identity["name"])
            encounter.check_permission("read")
            self._linked_fields("Patient Encounter", ("appointment", "patient", "company", "practitioner"))
            rows = getattr(encounter, "procedure_prescription", None)
            if (
                encounter.docstatus != 1
                or any(getattr(encounter, field, None) != value for field, value in identity.items())
                or not isinstance(rows, (list, tuple))
                or len(rows) != len(expected)
            ):
                raise LinkedEncounterError(unavailable)
            self._linked_fields("Service Request", (
                "source_doc", "order_group", "patient", "company", "practitioner",
                "template_dt", "template_dn", "item_code", "quantity",
            ))
            seen = set()
            for row in rows:
                child = self._row_value(row, "name")
                ref = self._row_value(row, "service_request")
                if not is_valid_identifier(child) or child not in expected:
                    raise LinkedEncounterError(unavailable)
                template, item, quantity, prior_request = expected.pop(child)
                if (
                    self._row_value(row, "procedure") != template
                    or self._row_value(row, "no_of_sessions") != quantity
                    or not is_valid_identifier(ref)
                    or ref in seen
                    or (prior_request and ref != prior_request)
                ):
                    raise LinkedEncounterError(unavailable)
                seen.add(ref)
                request = frappe.get_doc("Service Request", ref)
                request.check_permission("read")
                if (
                    request.doctype != "Service Request" or request.name != ref
                    or request.docstatus != 1 or request.source_doc != "Patient Encounter"
                    or request.order_group != identity["name"]
                    or request.patient != identity["patient"]
                    or request.company != identity["company"]
                    or request.practitioner != identity["practitioner"]
                    or request.template_dt != "Clinical Procedure Template"
                    or request.template_dn != template or request.item_code != item
                    or request.quantity != quantity
                ):
                    raise LinkedEncounterError(unavailable)
        except (frappe.PermissionError, frappe.DoesNotExistError):
            self.suppress_traceback()
            raise LinkedEncounterError(unavailable) from None
        except LinkedFieldAccessError:
            raise LinkedEncounterError(unavailable) from None

    def linked_save(self, context, encounter, clinical):
        if encounter is None:
            doc = self._linked_map(context)
        else:
            doc = self._linked_doc(context, encounter["id"])
            if str(doc.modified) != encounter["modified"] or int(doc.docstatus) != 0:
                raise LinkedEncounterError("stale encounter")
            doc.check_permission("write")
        for key, table, child, field in (
            ("symptoms", "symptoms", "Patient Encounter Symptom", "complaint"),
            ("diagnoses", "diagnosis", "Patient Encounter Diagnosis", "diagnosis"),
        ):
            if key in clinical:
                meta = self._linked_fields("Patient Encounter", (table,), "write")
                self._linked_fields(child, (field,), "write", meta)
                doc.set(table, [])
                for value in clinical[key]:
                    doc.append(table, {field: value})
        if "medications" in clinical:
            self._apply_linked_medications(
                doc, clinical["medications"], is_new=encounter is None
            )
        if "procedures" in clinical:
            self._apply_linked_procedures(doc, clinical["procedures"])
        self._linked_fields("Patient Encounter", ("submit_orders_on_save",), "write")
        doc.submit_orders_on_save = 0
        if encounter is None:
            doc.insert()
        else:
            doc.save()
        if "note" in clinical:
            incoming = clinical["note"]
            if incoming["id"] is None:
                self._linked_fields("Clinical Note", ("patient", "practitioner", "reference_doc", "reference_name", "note"), "write")
                note = self.frappe.new_doc("Clinical Note")
                note.patient = context["patient"]
                note.practitioner = context["practitioner"]
                note.reference_doc = "Patient Encounter"
                note.reference_name = doc.name
                note.note = incoming["text"]
                self._insert_ordinary_clinical_note(note)
            else:
                note = self._linked_note(context, doc.name, incoming["id"])
                if note.name != incoming["id"] or str(note.modified) != incoming["modified"]:
                    raise LinkedEncounterError("stale note")
                note.check_permission("write")
                self._linked_fields("Clinical Note", ("note",), "write")
                note.note = incoming["text"]
                note.save()
        return {"id": doc.name, "modified": str(doc.modified), "docstatus": int(doc.docstatus)}

    def linked_complete(self, context, encounter):
        doc = self._linked_doc(context, encounter["id"])
        if str(doc.modified) != encounter["modified"] or int(doc.docstatus) != 0:
            raise LinkedEncounterError("stale encounter")
        prescription_rows = getattr(doc, "drug_prescription", []) or []
        if any(self._row_value(row, "medication") for row in prescription_rows):
            self._linked_medication_schema("read")
            for row in prescription_rows:
                medication = self._row_value(row, "medication")
                if medication:
                    self._linked_medication_pair(
                        medication, self._row_value(row, "drug_code")
                    )
        self._linked_fields("Patient Encounter", ("submit_orders_on_save",), "write")
        doc.submit_orders_on_save = 0
        doc.submit()
        return {"id": doc.name, "modified": str(doc.modified), "docstatus": int(doc.docstatus)}

    @property
    def current_session(self):
        from clinic_ui.core.policy import SessionView

        try:
            frappe = self.frappe
            local = getattr(frappe, "local", None)
            if local is None or getattr(local, "session", None) is None:
                return None
            user = frappe.session.user
            sid = frappe.session.sid
            if not isinstance(user, str) or user == "Guest":
                return SessionView(
                    sid=sid if isinstance(sid, str) else "",
                    user=user if isinstance(user, str) else "",
                    full_name="",
                    enabled=False,
                    roles=(),
                )
            record_full_name = frappe.db.get_value("User", user, "full_name")
            record_enabled = frappe.db.get_value("User", user, "enabled")
            roles = frappe.get_roles(user)
        except Exception:
            return None

        return SessionView(
            sid=sid if isinstance(sid, str) else "",
            user=user,
            full_name=(
                record_full_name
                if isinstance(record_full_name, str) and record_full_name.strip()
                else user
            ),
            enabled=bool(record_enabled),
            roles=tuple(role for role in (roles or ()) if isinstance(role, str)),
        )

    def native_default_company(self) -> str | None:
        """Return the ERPNext default only if the current user can select it."""
        from clinic_ui.runtime.staff_access import safe_discovery_probe

        name = None

        def selectable():
            from erpnext import get_default_company

            nonlocal name
            name = get_default_company()
            if not isinstance(name, str) or not name.strip():
                return False
            frappe = self.frappe
            if not frappe.has_permission("Company", ptype="select", doc=name):
                return False
            return frappe.get_list(
                "Company", filters={"name": name}, pluck="name", limit_page_length=1,
            ) == [name]

        return name if safe_discovery_probe(self, selectable) else None

    def fresh_user_roles(self, user):
        """Read ``user``'s native roles from the ``Has Role`` rows, uncached.

        ``frappe.get_roles`` memoises its answer in the framework cache
        (``frappe.cache.hget("roles", user, ...)`` in the pinned v16), so a role
        granted or revoked mid-request stays invisible to it. This read goes
        straight to the installed table with the pinned parent/parenttype filters
        and the pinned automatic-role exclusion. It never calls ``get_roles`` and
        never writes or purges a cache, so it can neither mask nor manufacture a
        role.

        ``None`` means the read failed or could not be trusted; callers must
        refuse. An empty tuple means the read succeeded and the user has no
        stored role row.
        """

        if not isinstance(user, str) or not user.strip():
            return None
        try:
            rows = self.frappe.db.get_all(
                "Has Role",
                filters={
                    "parenttype": "User",
                    "parent": user,
                    "role": ["not in", list(policy.AUTOMATIC_FRAMEWORK_ROLES)],
                },
                pluck="role",
            )
        except Exception:
            return None
        if not isinstance(rows, (list, tuple)):
            return None
        roles = tuple(row for row in rows if isinstance(row, str) and row)
        if len(roles) != len(rows):
            return None
        return roles

    def csrf_token(self):
        try:
            from frappe.sessions import get_csrf_token

            token = get_csrf_token()
        except Exception:
            return None
        if not isinstance(token, str) or not token.strip():
            return None
        return token

    def _saved_csrf_token(self):
        """Read the initialized session CSRF token without framework bypasses.

        Frappe v16 stores it at ``frappe.local.session.data.csrf_token``
        (``frappe/sessions.py:202-206``); ``frappe.session.data`` exposes that
        mapping. The framework's ``ignore_csrf`` and allowed-referrer branches
        are deliberately not consulted here.
        """

        session = self.frappe.session
        data = getattr(session, "data", None)
        token = None
        if data is not None and hasattr(data, "get"):
            token = data.get("csrf_token")
        if token is None:
            token = getattr(session, "csrf_token", None)
        return token

    def csrf_token_valid(self, supplied=None):
        """Explicit same-session CSRF check, independent of framework config.

        Both the initialized session token and the supplied token must be
        non-empty strings and equal. A missing token, ``frappe.conf.ignore_csrf``
        and an allowed referrer do not bypass this check.
        """

        try:
            saved = self._saved_csrf_token()
            if not isinstance(saved, str) or not saved:
                return False
            if not isinstance(supplied, str) or not supplied:
                return False
            return hmac.compare_digest(saved, supplied)
        except Exception:
            return False

    def mark_no_store(self):
        headers = getattr(self.frappe.local, "response_headers", None)
        if headers is None:
            headers = {}
            self.frappe.local.response_headers = headers
        headers[NO_STORE_HEADER] = NO_STORE_VALUE

    def suppress_traceback(self):
        """Disable traceback and message-channel leakage for this error response.

        ``frappe.utils.response.is_traceback_allowed`` honours
        ``frappe.local.flags.disable_traceback``. Message channels are
        serialized even when tracebacks are disabled, so a caught
        ``frappe.throw`` message, ``_server_messages`` and ``_error_message``
        are cleared here before the generic denial is raised. The flag changes
        no status and no data; a missing container or framework failure is
        ignored so suppression can never become a new error path.
        """

        try:
            local = self.frappe.local
            flags = getattr(local, "flags", None)
            if flags is not None:
                flags.disable_traceback = True
                flags.error_message = None
            if hasattr(local, "message_log"):
                local.message_log = []
            response = getattr(local, "response", None)
            if isinstance(response, dict):
                for key in UNSAFE_V1_KEYS:
                    response.pop(key, None)
                response.pop("messages", None)
        except Exception:
            return

    def deny(self):
        self.suppress_traceback()
        raise self.frappe.PermissionError(DENIAL_MESSAGE)

    def is_native_permission_denial(self, exc):
        """True only for the installed framework's own ``PermissionError`` type.

        Identity-based on purpose: the endpoint layer never classifies by class
        name, so an unrelated exception that merely happens to be called
        ``PermissionError`` cannot turn an uncertain write into a definite
        denial. When the framework type is unreadable this returns ``False``.
        """

        try:
            return isinstance(exc, self.frappe.PermissionError)
        except Exception:
            return False

    def is_native_validation_error(self, exc):
        """True only for the installed framework's own ``ValidationError`` family.

        The pinned v16 hierarchy makes ``MandatoryError`` and
        ``LinkValidationError`` subclasses of ``frappe.exceptions.
        ValidationError`` (``PermissionError`` is a separate type), so one
        identity check covers all three. Identity-based on purpose: a class that
        merely has a similar name stays an uncertain outcome. When the framework
        type is unreadable this returns ``False``.
        """

        try:
            return isinstance(exc, self.frappe.ValidationError)
        except Exception:
            return False

    def respond_anonymous(self):
        """Return the fixed anonymous body with an explicit 401 status.

        Frappe reads ``frappe.local.response["http_status_code"]`` for the status
        and removes it from the JSON body, so the client receives
        ``{"message": {"code": "AUTH_EXPIRED"}}`` with HTTP 401. No identity,
        role, epoch, CSRF token or configuration value is included.
        """

        from clinic_ui.core import dto

        self.frappe.local.response["http_status_code"] = ANONYMOUS_STATUS
        return dto.build_anonymous()

    def native_patient_display_name(self, native_patient_id):
        """Current-user native read authority plus the display-only field.

        Returns ``None`` for a missing record, a denied user, a malformed value
        or any adapter failure; the caller then omits the entry. The document
        read is followed by the same field-level checks as every other Patient
        read: ``patient_name`` must be at an accessible read permlevel and must
        not be masked for the current user. No field value is fetched before
        both checks pass. Record fields other than the display name are never
        read into the response.
        """

        try:
            frappe = self.frappe
            user = frappe.session.user
            if not frappe.has_permission(
                PATIENT_DOCTYPE, ptype="read", doc=native_patient_id, user=user
            ):
                return None
            meta = frappe.get_meta(PATIENT_DOCTYPE)
            accessible_permlevels = meta.get_permlevel_access("read", user=user)
            field_definition = meta.get_field(DISPLAY_NAME_FIELD)
            if (
                field_definition is None
                or field_definition.permlevel not in accessible_permlevels
            ):
                return None
            masked_fields = meta.get_masked_fields() or ()
            masked_names = {
                masked.fieldname
                for masked in masked_fields
                if getattr(masked, "fieldname", None)
            }
            if DISPLAY_NAME_FIELD in masked_names:
                return None
            display_name = frappe.db.get_value(
                PATIENT_DOCTYPE, native_patient_id, DISPLAY_NAME_FIELD
            )
        except Exception:
            return None

        if not isinstance(display_name, str) or not display_name.strip():
            return None
        return display_name.strip()

    def list_readable_patients(self, limit):
        """Bounded, permission-aware Patient names for the current user.

        ``frappe.get_list`` applies the framework's own permission filtering and
        permission-query conditions for the session user; ``get_all`` and raw
        SQL are deliberately never used on this discovery path. The caller still
        applies the document and field-level display-name checks per record. Any
        failure returns ``None`` so discovery omits the native slice instead of
        guessing.
        """

        if (
            not isinstance(limit, int)
            or isinstance(limit, bool)
            or limit < 1
            or limit > 1000
        ):
            return None
        try:
            rows = self.frappe.get_list(
                PATIENT_DOCTYPE,
                fields=["name"],
                order_by="modified desc, name asc",
                limit_page_length=limit,
            )
        except Exception:
            return None
        if not isinstance(rows, (list, tuple)):
            return None
        names = []
        for row in rows:
            name = (
                row.get("name")
                if hasattr(row, "get")
                else getattr(row, "name", None)
            )
            if isinstance(name, str) and name.strip():
                names.append(name.strip())
        return names

    def search_readable_patients(self, query, limit, offset, *, contact_fields=()):
        """Search names and the contact fields authorized by the REC endpoint."""
        if (
            not isinstance(query, str)
            or any(field not in ("mobile", "phone", "email") for field in contact_fields)
            or not isinstance(limit, int)
            or isinstance(limit, bool)
            or not 1 <= limit <= 100
            or not isinstance(offset, int)
            or isinstance(offset, bool)
            or not 0 <= offset < 1000
        ):
            return None
        # Escape SQL LIKE metacharacters so user input remains a literal term.
        literal = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        match = {"filters": {"patient_name": ["like", f"%{literal}%"]}}
        if contact_fields:
            terms = [
                [field, "like", f"%{literal}%"] for field in ("patient_name", *contact_fields)
            ]
            # Registered mobile numbers are stored as digits even when entered with separators.
            compact = re.sub(r"[ ()-]", "", query)
            if compact != query and re.fullmatch(r"\+?[0-9]+", compact):
                terms.extend(
                    [field, "like", f"%{compact}%"]
                    for field in contact_fields if field in ("mobile", "phone")
                )
            match = {"or_filters": terms}
        try:
            rows = self.frappe.get_list(
                PATIENT_DOCTYPE,
                **match,
                fields=["name"],
                order_by="name asc",
                limit_start=offset,
                limit_page_length=limit,
            )
        except Exception:
            return None
        if not isinstance(rows, (list, tuple)):
            return None
        names = []
        for row in rows:
            name = row.get("name") if hasattr(row, "get") else getattr(row, "name", None)
            if not isinstance(name, str) or not name.strip():
                return None
            names.append(name.strip())
        return names

    def native_appointment_doctor_practitioner(self, actor):
        """Resolve exactly one currently readable active practitioner for actor."""
        from clinic_ui.runtime.production_read_gateway import _projected_fields_readable

        try:
            if (
                not is_valid_text(actor, 140)
                or actor != actor.strip()
                or actor != self.frappe.session.user
                or not _projected_fields_readable(
                    self, "Healthcare Practitioner", ("user_id", "status")
                )
            ):
                return None
            rows = self.frappe.get_list(
                "Healthcare Practitioner",
                filters={"user_id": actor, "status": "Active"},
                fields=["name", "user_id", "status"],
                limit_page_length=2,
            )
            if not isinstance(rows, (list, tuple)) or len(rows) != 1 or not isinstance(rows[0], dict):
                return None
            row = rows[0]
            name = row.get("name")
            if (
                not is_valid_text(name, 140)
                or name != name.strip()
                or row.get("user_id") != actor
                or row.get("status") != "Active"
            ):
                return None
            count = self.frappe.db.count(
                "Healthcare Practitioner", filters={"user_id": actor, "status": "Active"}
            )
            if type(count) is not int or count != 1:
                return None
            doc = self.frappe.get_doc("Healthcare Practitioner", name)
            if (
                not self.frappe.has_permission(
                    "Healthcare Practitioner", ptype="read", doc=doc, user=actor
                )
                or getattr(doc, "name", None) != name
                or getattr(doc, "user_id", None) != actor
                or getattr(doc, "status", None) != "Active"
            ):
                return None
            return name
        except Exception:
            return None

    def native_reception_appointment_profile_valid(self, profile):
        """Verify Appointment metadata, configured leaves and legacy naming policy."""
        try:
            legacy = profile.get("patient_identity_mode") != "native"
            if legacy:
                if self.frappe.db.get_single_value("Healthcare Settings", "patient_name_by") != "Naming Series":
                    return False
                patient_meta = self.frappe.get_meta("Patient")
                if getattr(patient_meta, "autoname", None) != "naming_series:":
                    return False
                field = patient_meta.get_field("naming_series")
                options = getattr(field, "options", None)
                if (getattr(field, "fieldtype", None) != "Select"
                    or not isinstance(options, str) or profile["patient_naming_series"] not in options.splitlines()):
                    return False
            appt_meta = self.frappe.get_meta(APPOINTMENT_DOCTYPE)
            patient_link = appt_meta.get_field("patient")
            patient_name = appt_meta.get_field("patient_name")
            if (getattr(patient_link, "fieldtype", None) != "Link"
                or getattr(patient_link, "options", None) != "Patient"
                or getattr(patient_name, "fieldtype", None) != "Data"
                or getattr(patient_name, "fetch_from", None) != "patient.patient_name"):
                return False
            if legacy:
                rules = self.frappe.get_all(
                    "Document Naming Rule", filters={"document_type": "Patient", "disabled": 0},
                    fields=["name"], limit_page_length=1,
                )
                if not isinstance(rules, (list, tuple)) or rules:
                    return False
            for unit in profile["service_units"]:
                row = self.frappe.db.get_value(
                    "Healthcare Service Unit", unit, ["name", "company", "is_group", "allow_appointments"], as_dict=True
                )
                if not row or row.get("name") != unit or row.get("company") != profile["company"] or row.get("is_group") != 0 or row.get("allow_appointments") != 1:
                    return False
            return True
        except Exception:
            return False

    def _queue_fields_readable(self, fields, *, doctype=APPOINTMENT_DOCTYPE):
        """Distinguish known field restrictions from metadata failures."""
        meta = self.frappe.get_meta(doctype)
        levels = meta.get_permlevel_access("read", user=self.frappe.session.user)
        masked = meta.get_masked_fields()
        if not isinstance(levels, (list, tuple, set)) or not isinstance(masked, (list, tuple)):
            raise ValueError("queue field metadata unavailable")
        if doctype == PATIENT_DOCTYPE and any(type(level) is not int for level in levels):
            raise ValueError("queue field metadata unavailable")
        if any(not isinstance(getattr(field, "fieldname", None), str) or not field.fieldname.strip() for field in masked):
            raise ValueError("queue field metadata unavailable")
        masked_names = {field.fieldname for field in masked}
        for field in fields:
            definition = meta.get_field(field)
            permlevel = getattr(definition, "permlevel", None)
            if not isinstance(permlevel, int) or (doctype == PATIENT_DOCTYPE and type(permlevel) is not int):
                raise ValueError("queue field metadata unavailable")
            if field in masked_names or permlevel not in levels:
                return False
        return True

    def native_reception_appointment(self, appointment, *, detail=False, strict=False):
        """Read only checked Appointment fields from one authorized snapshot."""
        from clinic_ui.runtime.production_read_gateway import _projected_fields_readable

        fields = APPOINTMENT_DOCFIELD_FIELDS + ("patient_name", "company", "service_unit")
        try:
            if not is_valid_text(appointment, 140) or appointment != appointment.strip():
                return None
            doc = self.frappe.get_doc(APPOINTMENT_DOCTYPE, appointment)
            permission = self.frappe.has_permission(APPOINTMENT_DOCTYPE, ptype="read", doc=doc, user=self.frappe.session.user)
            if strict and type(permission) not in (bool, int):
                raise ValueError("appointment permission unavailable")
            if not permission:
                return None
            if getattr(doc, "name", None) != appointment:
                if strict:
                    raise ValueError("appointment identity unavailable")
                return None
            if not (self._queue_fields_readable(fields) if strict else _projected_fields_readable(self, APPOINTMENT_DOCTYPE, fields)):
                return None
            result = {}
            for field in fields:
                value = getattr(doc, field, None)
                value = self._time_value(value) if field == "appointment_time" else self._text_value(value)
                if not isinstance(value, str) or not value.strip():
                    if strict:
                        raise ValueError("appointment field unavailable")
                    return None
                if field in ("company", "service_unit") and value != value.strip():
                    if strict:
                        raise ValueError("appointment field unavailable")
                    return None
                result[field] = value if strict and field in ("patient", "patient_name") else value.strip()
            if detail:
                modified = self._text_value(getattr(doc, "modified", None))
                if not isinstance(modified, str) or not modified.strip():
                    return None
                result["modified"] = modified.strip()
            return result
        except Exception:
            if strict:
                raise ValueError("appointment unavailable") from None
            return None

    def native_doctor_appointment(self, appointment, practitioner, *, detail=False):
        """Authorize and project one native appointment document snapshot."""
        from clinic_ui.runtime.production_read_gateway import _projected_fields_readable

        try:
            if (
                not is_valid_text(appointment, 140)
                or appointment != appointment.strip()
                or not is_valid_text(practitioner, 140)
                or practitioner != practitioner.strip()
            ):
                return None
            doc = self.frappe.get_doc(APPOINTMENT_DOCTYPE, appointment)
            if (
                not self.frappe.has_permission(
                    APPOINTMENT_DOCTYPE, ptype="read", doc=doc,
                    user=self.frappe.session.user,
                )
                or getattr(doc, "name", None) != appointment
                or not _projected_fields_readable(
                    self, APPOINTMENT_DOCTYPE, APPOINTMENT_DOCFIELD_FIELDS + ("practitioner",)
                )
                or getattr(doc, "practitioner", None) != practitioner
            ):
                return None
            result = {}
            for field in APPOINTMENT_DOCFIELD_FIELDS:
                value = getattr(doc, field, None)
                value = self._time_value(value) if field == "appointment_time" else self._text_value(value)
                if not isinstance(value, str) or not value.strip():
                    return None
                result[field] = value.strip()
            if detail:
                modified = self._text_value(getattr(doc, "modified", None))
                if not isinstance(modified, str) or not modified.strip():
                    return None
                result["modified"] = modified.strip()
            return result
        except Exception:
            return None

    def native_calendar_appointment(self, appointment, *, practitioner=None, company=None, service_units=None):
        """Recheck scope and project only readable fields from one document."""
        frappe = self.frappe
        doc = frappe.get_doc(APPOINTMENT_DOCTYPE, appointment)
        allowed = frappe.has_permission(
            APPOINTMENT_DOCTYPE, ptype="read", doc=doc, user=frappe.session.user,
        )
        if type(allowed) not in (bool, int) or getattr(doc, "name", None) != appointment:
            raise ValueError("calendar appointment unavailable")
        if allowed != 1:
            return None
        fields = APPOINTMENT_DOCFIELD_FIELDS + (
            ("practitioner",) if practitioner is not None else ("patient_name", "company", "service_unit")
        )
        if not self._queue_fields_readable(fields):
            return None
        if practitioner is not None:
            if getattr(doc, "practitioner", None) != practitioner:
                return None
        elif getattr(doc, "company", None) != company or getattr(doc, "service_unit", None) not in service_units:
            return None

        row = {}
        for field in fields:
            value = getattr(doc, field, None)
            value = self._time_value(value) if field == "appointment_time" else self._text_value(value)
            if not isinstance(value, str) or not value.strip():
                raise ValueError("calendar appointment field unavailable")
            row[field] = value if field in ("patient", "patient_name", "company", "service_unit") else value.strip()

        row["calendar_practitioner"] = None
        row["appointment_type"] = None
        if self._queue_fields_readable(("practitioner", "practitioner_name")):
            link = getattr(doc, "practitioner", None)
            label = getattr(doc, "practitioner_name", None)
            if (is_wire_safe_text(link, 140) and is_wire_safe_text(label, 140)
                and "XXXXXXXX" not in (link, label) and "<" not in label and ">" not in label):
                row["calendar_practitioner"] = {"id": link, "label": label}
        if self._queue_fields_readable(("appointment_type",)):
            value = getattr(doc, "appointment_type", None)
            if is_wire_safe_text(value, 140) and value != "XXXXXXXX" and "<" not in value and ">" not in value:
                row["appointment_type"] = value
        return row

    def list_readable_appointments_for_window(self, start_date, end_date, *, practitioner=None, company=None, service_units=None):
        """Discovery scopes the complete date window before document projection."""
        filters = {"appointment_date": ["between", [start_date, end_date]]}
        if practitioner is not None:
            filters["practitioner"] = practitioner
        else:
            filters.update({"company": company, "service_unit": ["in", service_units]})
        try:
            rows = self.frappe.get_list(
                APPOINTMENT_DOCTYPE, filters=filters, fields=["name"],
                order_by="appointment_date asc, appointment_time asc, name asc",
                limit_page_length=0,
            )
            if isinstance(rows, (list, tuple)):
                return [row.get("name") for row in rows]
        except Exception:
            return None
        return None

    def list_readable_appointments(self, limit):
        """Bounded, permission-aware Patient Appointment names for the user.

        ``frappe.get_list`` applies the framework's own permission filtering and
        permission-query conditions for the session user; ``get_all`` and raw
        SQL are deliberately never used on this discovery path. The caller still
        applies the document and field-level checks per record. Any failure
        returns ``None`` so discovery omits the native slice instead of
        guessing.
        """

        if (
            not isinstance(limit, int)
            or isinstance(limit, bool)
            or limit < 1
            or limit > 1000
        ):
            return None
        try:
            rows = self.frappe.get_list(
                APPOINTMENT_DOCTYPE,
                fields=["name"],
                order_by="modified desc, name asc",
                limit_page_length=limit,
            )
        except Exception:
            return None
        if not isinstance(rows, (list, tuple)):
            return None
        names = []
        for row in rows:
            name = (
                row.get("name")
                if hasattr(row, "get")
                else getattr(row, "name", None)
            )
            if isinstance(name, str) and name.strip():
                names.append(name.strip())
        return names

    def list_readable_appointments_for_date(self, clinic_date, *, company=None, service_units=None):
        """Discover a complete site-day slice with native permissions."""
        if not isinstance(clinic_date, str):
            return None
        filters = {"appointment_date": clinic_date}
        if company is not None or service_units is not None:
            if (
                not isinstance(company, str) or not company.strip() or company != company.strip()
                or not isinstance(service_units, list) or not service_units
                or any(not isinstance(unit, str) or not unit.strip() or unit != unit.strip() for unit in service_units)
            ):
                return None
            filters.update({"company": company, "service_unit": ["in", service_units]})
        try:
            if _date.fromisoformat(clinic_date).isoformat() != clinic_date:
                return None
            rows = self.frappe.get_list(
                APPOINTMENT_DOCTYPE, filters=filters,
                fields=["name"], order_by="modified desc, name asc",
                limit_page_length=0,
            )
        except Exception:
            return None
        if not isinstance(rows, (list, tuple)):
            return None
        names = []
        for row in rows:
            name = row.get("name") if hasattr(row, "get") else getattr(row, "name", None)
            if not isinstance(name, str) or not name.strip() or name != name.strip():
                return None
            names.append(name)
        return names

    @staticmethod
    def _text_value(value):
        """Return a JSON-safe scalar: text as-is, date/datetime as ISO, else None.

        A blank optional field is reported as ``None`` rather than as an empty
        value, so an unset name part or gender does not refuse the whole read.
        """

        if value is None:
            return None
        if isinstance(value, str):
            return value if value.strip() else None
        isoformat = getattr(value, "isoformat", None)
        if callable(isoformat):
            try:
                return isoformat()
            except Exception:
                return None
        return None

    @staticmethod
    def _time_value(value):
        """Return a wall-clock time as ``HH:MM:SS`` or ``None``.

        Frappe may return a Time column as ``datetime.time``, a string or a
        ``datetime.timedelta`` depending on the driver and conversion. A
        malformed or out-of-range value is ``None`` so the caller fails closed.
        """

        if value is None:
            return None
        if isinstance(value, str):
            text = value.strip()
            return text if APPOINTMENT_TIME_PATTERN.fullmatch(text) else None
        total_seconds = getattr(value, "total_seconds", None)
        if callable(total_seconds):
            try:
                seconds = int(total_seconds())
            except Exception:
                return None
            if seconds < 0 or seconds >= 24 * 60 * 60:
                return None
            hours, remainder = divmod(seconds, 3600)
            minutes, seconds = divmod(remainder, 60)
            return f"{hours:02d}:{minutes:02d}:{seconds:02d}"
        text = Gateway._text_value(value)
        if not isinstance(text, str) or not APPOINTMENT_TIME_PATTERN.fullmatch(text):
            return None
        return text

    def native_appointment_view(self, native_appointment_id, *, strict=False):
        """Allowlisted appointment fields under document and field-level rights.

        The document read permission is checked first. Every allowlisted field
        must then exist at a readable permlevel and must not be masked for the
        current user. Only after all checks pass are the four internal values
        fetched. ``None`` covers a denied document, a restricted or masked
        field, a malformed record and any adapter failure.

        The native patient id and appointment docname are returned to the
        endpoint only. The converted development lane may publish them as the
        record's client-facing identifier, but only behind the current user's
        own native document permissions; this adapter never decides that.
        """

        try:
            frappe = self.frappe
            user = frappe.session.user
            permission = frappe.has_permission(
                APPOINTMENT_DOCTYPE,
                ptype="read",
                doc=native_appointment_id,
                user=user,
            )
            if strict and type(permission) not in (bool, int):
                raise ValueError("appointment permission unavailable")
            if not permission:
                return None
            if strict:
                if not self._queue_fields_readable(APPOINTMENT_DOCFIELD_FIELDS):
                    return None
            else:
                meta = frappe.get_meta(APPOINTMENT_DOCTYPE)
                accessible_permlevels = meta.get_permlevel_access("read", user=user)
                for field in APPOINTMENT_DOCFIELD_FIELDS:
                    field_definition = meta.get_field(field)
                    if (
                        field_definition is None
                        or field_definition.permlevel not in accessible_permlevels
                    ):
                        return None
                masked_fields = meta.get_masked_fields() or ()
                masked_names = {
                    masked.fieldname
                    for masked in masked_fields
                    if getattr(masked, "fieldname", None)
                }
                if any(field in masked_names for field in APPOINTMENT_DOCFIELD_FIELDS):
                    return None
            detail = {}
            for field in APPOINTMENT_DOCFIELD_FIELDS:
                value = frappe.db.get_value(
                    APPOINTMENT_DOCTYPE, native_appointment_id, field
                )
                if field == "appointment_time":
                    value = self._time_value(value)
                else:
                    value = self._text_value(value)
                if not isinstance(value, str) or not value.strip():
                    if strict:
                        raise ValueError("appointment field unavailable")
                    return None
                detail[field] = value.strip()
        except Exception:
            if strict:
                raise ValueError("appointment unavailable") from None
            return None
        return detail

    def native_appointment_detail(self, native_appointment_id):
        """The five list fields plus the authoritative ``modified`` version.

        It reuses the verified document and field-level read checks of
        :meth:`native_appointment_view`; ``modified`` is a standard column with
        no DocField metadata, so it is read only after those checks succeed.
        """

        detail = self.native_appointment_view(native_appointment_id)
        if detail is None:
            return None
        try:
            modified = self._text_value(
                self.frappe.db.get_value(
                    APPOINTMENT_DOCTYPE, native_appointment_id, "modified"
                )
            )
        except Exception:
            return None
        if not isinstance(modified, str) or not modified.strip():
            return None
        detail["modified"] = modified.strip()
        return detail

    def site_today(self):
        """Return the site's current local date as strict ISO ``YYYY-MM-DD``.

        This is the pinned ``frappe.utils.nowdate()`` source, not the browser's
        date and not a client value. A malformed or unreadable value returns
        ``None`` so the caller fails closed.
        """

        try:
            value = self.frappe.utils.nowdate()
        except Exception:
            return None
        if not isinstance(value, str) or len(value) != 10:
            return None
        try:
            parsed = _date.fromisoformat(value)
        except ValueError:
            return None
        if parsed.isoformat() != value:
            return None
        return value

    def native_patient_can_read(self, native_patient_id):
        """The current user's own document-level Patient read authority."""

        try:
            return bool(
                self.frappe.has_permission(
                    PATIENT_DOCTYPE,
                    ptype="read",
                    doc=native_patient_id,
                    user=self.frappe.session.user,
                )
            )
        except Exception:
            return False

    def queue_patient_creation(self, patient, *, exact_generation=False, expected_label=None):
        """Check existing Patient authority without hiding indeterminate reads."""
        try:
            try:
                rows = self.frappe.get_list(
                    PATIENT_DOCTYPE, filters={"name": patient}, fields=["name"], limit_page_length=2
                )
                if not isinstance(rows, (list, tuple)):
                    raise ValueError("patient discovery unavailable")
                if not rows:
                    return None
                if len(rows) != 1 or not isinstance(rows[0], dict) or rows[0] != {"name": patient}:
                    raise ValueError("patient discovery unavailable")
                allowed = self.frappe.has_permission(
                    PATIENT_DOCTYPE, ptype="read", doc=patient, user=self.frappe.session.user
                )
            except Exception as exc:
                if exact_generation and self.is_native_permission_denial(exc):
                    self.strip_message_channels()
                    return None
                raise
            if type(allowed) not in (bool, int):
                raise ValueError("patient permission unavailable")
            if not allowed:
                if exact_generation:
                    self.strip_message_channels()
                return None
            if exact_generation:
                fields = ["name", "creation"]
                if expected_label is not None:
                    if not self._queue_fields_readable(("patient_name",), doctype=PATIENT_DOCTYPE):
                        return None
                    fields.append("patient_name")
                row = self.frappe.db.get_value(
                    PATIENT_DOCTYPE, {"name": patient}, fields,
                    as_dict=True, cache=False, order_by=None,
                )
                if not isinstance(row, dict) or row.get("name") != patient:
                    raise ValueError("patient generation unavailable")
                creation = row.get("creation")
            else:
                creation = self.frappe.db.get_value(PATIENT_DOCTYPE, patient, "creation")
            if not isinstance(creation, _datetime) or creation.tzinfo is not None:
                raise ValueError("patient creation unavailable")
            if exact_generation and expected_label is not None and row.get("patient_name") != expected_label:
                return None
            return creation
        except Exception:
            raise ValueError("patient unavailable") from None

    def _encounter_read_denied(self):
        self.frappe.throw("Not permitted", self.frappe.PermissionError)

    def _resolve_encounter_alias(self, ref):
        from clinic_ui.core.policy import PATIENT_VIEW_ROLE_CODES
        from clinic_ui.endpoints import aliases, common

        settings, session, role = common.authorize(self, PATIENT_VIEW_ROLE_CODES)
        resolved = aliases.resolve_read(self, settings, session.user, role, ref)
        return resolved.native_patient_id

    def _encounter_patient_ref(self, ref):
        from clinic_ui.core import config, patient_alias
        from clinic_ui.core.text import is_valid_identifier, normalize_identifier

        ref = normalize_identifier(ref)
        if not is_valid_identifier(ref):
            self._encounter_read_denied()
        if ref.startswith(patient_alias.PREFIX) and patient_alias.ALIAS_RE.fullmatch(ref) is None:
            self._encounter_read_denied()
        configured = self.setting(config.ALLOWLIST_KEY)
        is_static = isinstance(configured, (list, tuple)) and any(
            isinstance(item, dict) and item.get("workspace_patient_id") == ref
            for item in configured
        )
        if is_static or ref.startswith(patient_alias.PREFIX):
            ref = self._resolve_encounter_alias(ref)
        if not ref or not self.native_patient_can_read(ref):
            self._encounter_read_denied()
        return ref

    def _encounter_read_meta(self):
        meta = self.frappe.get_meta(ENCOUNTER_DOCTYPE)
        if not self._fields_readable(meta, ("patient", "practitioner", "encounter_date")):
            self._encounter_read_denied()
        return meta

    def _production_patient_ref_optional(self, patient):
        """Return an opaque ref only when current Patient detail is readable.

        Unlike the encounter-facing strict wrapper, this projection never calls
        ``frappe.throw``. Its helpers use permission predicates and return
        ``False``/``None`` on refusal, so a skipped search candidate cannot add
        a message to Frappe's successful response metadata.
        """
        from clinic_ui.core import production_patient_ref
        from clinic_ui.endpoints import production_read
        from clinic_ui.runtime.production_read_gateway import exact_readable, patient_creation

        if not exact_readable(self, "Patient", patient) or self.native_patient_can_read(patient) is not True:
            return None
        if self.native_patient_view(patient) is None:
            return None
        creation = patient_creation(self, patient)
        if creation is None:
            return None
        try:
            return production_patient_ref.encode(
                production_read.patient_ref_key(self), self.site, patient, creation
            )
        except ValueError:
            return None

    def _production_encounter_patient_ref(self, patient):
        """Strict encounter wrapper; preserve denial behavior for callers."""
        patient_ref = self._production_patient_ref_optional(patient)
        if patient_ref is None:
            self._encounter_read_denied()
        return patient_ref

    def _encounter_summary(self, row, production=False):
        patient = self._row_value(row, "patient")
        if not patient or not self.native_patient_can_read(patient):
            self._encounter_read_denied()
        name = self.native_patient_display_name(patient)
        if name is None:
            self._encounter_read_denied()
        return {
            "id": self._row_value(row, "name"),
            "patientId": self._production_encounter_patient_ref(patient) if production else patient,
            "patientName": name,
            "practitioner": self._text_value(self._row_value(row, "practitioner")),
            "encounterDate": self._text_value(self._row_value(row, "encounter_date")),
            "docstatus": self._row_value(row, "docstatus"),
        }

    def list_patient_encounters(self, patient_ref, offset=0):
        from clinic_ui.core import production_patient_ref
        from clinic_ui.core.policy import PATIENT_VIEW_ROLE_CODES
        from clinic_ui.endpoints import production_read
        from clinic_ui.runtime.production_linked import history_appointment_ref

        self.mark_no_store()
        self.suppress_traceback()
        selected = production_read.authorize_if_selected(self, PATIENT_VIEW_ROLE_CODES)
        production = selected is not None
        doctor = selected[1].user if isinstance(selected, tuple) and selected[2] == "DOC" else None
        if production:
            decoded = production_patient_ref.decode(
                production_read.patient_ref_key(self), self.site, patient_ref
            )
            if decoded is None:
                self._encounter_read_denied()
            patient, _ = decoded
            if self._production_encounter_patient_ref(patient) != patient_ref:
                self._encounter_read_denied()
        else:
            patient = self._encounter_patient_ref(patient_ref)
        if isinstance(offset, bool) or not (
            isinstance(offset, int)
            or isinstance(offset, str)
            and len(offset) <= 7
            and offset.isascii()
            and offset.isdecimal()
        ):
            self._encounter_read_denied()
        offset = int(offset)
        if offset < 0 or offset > 1000000:
            self._encounter_read_denied()
        self._encounter_read_meta()
        rows = self.frappe.get_list(
            ENCOUNTER_DOCTYPE,
            filters={"patient": patient},
            fields=["name", "patient", "practitioner", "encounter_date", "docstatus"],
            order_by="encounter_date desc, name desc",
            start=offset,
            page_length=21,
        )
        items = []
        for row in rows[:20]:
            try:
                doc = self.frappe.get_doc(ENCOUNTER_DOCTYPE, self._row_value(row, "name"))
                if not self.frappe.has_permission(
                    ENCOUNTER_DOCTYPE, ptype="read", doc=doc, user=self.frappe.session.user
                ):
                    continue
                if self._row_value(doc, "patient") != patient:
                    continue
            except (self.frappe.PermissionError, self.frappe.DoesNotExistError):
                continue
            item = self._encounter_summary(doc, production)
            if doctor is not None and item["id"] == self._row_value(row, "name"):
                appointment = history_appointment_ref(self, doc, doctor)
                if appointment is not None:
                    item["appointmentRef"] = appointment
            items.append(item)
        return {
            "items": items,
            "nextOffset": offset + 20 if len(rows) > 20 and offset + 20 <= 1000000 else None,
        }

    def _encounter_read_children(self, doc, meta, table, doctype, field):
        try:
            definition = meta.get_field(table)
            parent_masks = meta.get_masked_fields()
            if (
                not definition
                or definition.options != doctype
                or parent_masks is None
                or any(not getattr(item, "fieldname", None) for item in parent_masks)
                or not self._fields_readable(meta, (table,))
            ):
                return None
            child_meta = self.frappe.get_meta(doctype)
            child_field = child_meta.get_field(field)
            accessible = meta.get_permlevel_access("read", user=self.frappe.session.user)
            masked_fields = child_meta.get_masked_fields()
            if masked_fields is None or any(
                not isinstance(getattr(item, "fieldname", None), str)
                or not item.fieldname.strip()
                for item in masked_fields
            ):
                return None
            masked = {item.fieldname for item in masked_fields}
            if not child_field or child_field.permlevel not in accessible or field in masked:
                return None
            rows = getattr(doc, table)
            if not isinstance(rows, (list, tuple)):
                return None
            values = [self._row_value(row, field) for row in rows]
            if any(not isinstance(value, str) for value in values):
                return None
            return values
        except Exception:
            return None

    def view_patient_encounter(self, encounter_id):
        from clinic_ui.core.policy import PATIENT_VIEW_ROLE_CODES
        from clinic_ui.core.text import is_valid_identifier, normalize_identifier
        from clinic_ui.endpoints import production_read

        self.mark_no_store()
        self.suppress_traceback()
        production = production_read.authorize_if_selected(self, PATIENT_VIEW_ROLE_CODES) is not None
        encounter_id = normalize_identifier(encounter_id)
        if not is_valid_identifier(encounter_id):
            self._encounter_read_denied()
        doc = self.frappe.get_doc(ENCOUNTER_DOCTYPE, encounter_id)
        if not self.frappe.has_permission(
            ENCOUNTER_DOCTYPE, ptype="read", doc=doc, user=self.frappe.session.user
        ):
            self._encounter_read_denied()
        meta = self._encounter_read_meta()
        result = self._encounter_summary(doc, production)
        result["symptoms"] = self._encounter_read_children(
            doc, meta, "symptoms", "Patient Encounter Symptom", "complaint"
        )
        result["diagnoses"] = self._encounter_read_children(
            doc, meta, "diagnosis", "Patient Encounter Diagnosis", "diagnosis"
        )
        return result

    def native_doctype_can_read(self, doctype, doc=None):
        """Current-user native read authority for one linked DocType/document."""

        try:
            if not isinstance(doctype, str) or not doctype.strip():
                return False
            if doc is not None and (
                not isinstance(doc, str) or not doc.strip()
            ):
                return False
            return bool(
                self.frappe.has_permission(
                    doctype,
                    ptype="read",
                    doc=doc,
                    user=self.frappe.session.user,
                )
            )
        except Exception:
            return False

    def native_appointment_can_create(self):
        """Role-level native Patient Appointment create authority."""

        try:
            return bool(
                self.frappe.has_permission(
                    APPOINTMENT_DOCTYPE,
                    ptype="create",
                    user=self.frappe.session.user,
                )
            )
        except Exception:
            return False

    def native_appointment_can_write(self, native_appointment_id=None):
        """Role-level or exact-document native Patient Appointment write authority."""

        try:
            return bool(
                self.frappe.has_permission(
                    APPOINTMENT_DOCTYPE,
                    ptype="write",
                    doc=native_appointment_id,
                    user=self.frappe.session.user,
                )
            )
        except Exception:
            return False

    def healthcare_appointment_side_effects_unsafe(self):
        """True when any installed controller side-effect switch is active.

        Every switch is read by its pinned Healthcare Settings field name. A
        truthy confirmation/reminder/payment/free-follow-up switch, a configured
        default calendar, or an unreadable settings row fails closed. The
        adapter never changes a setting.
        """

        try:
            for field in APPOINTMENT_UNSAFE_SETTINGS:
                if self.frappe.db.get_single_value("Healthcare Settings", field):
                    return True
            for field in APPOINTMENT_UNSAFE_SETTING_LINKS:
                if self.frappe.db.get_single_value("Healthcare Settings", field) not in (
                    None,
                    "",
                ):
                    return True
            return False
        except Exception:
            return True

    def _staff_user_meta_snapshot(self):
        """Load native User Meta without publishing it through get_meta."""
        from frappe.model.meta import load_meta

        return load_meta("User")

    def _staff_user_masked_fieldnames(self, meta):
        """Require the native DocField list before using User field data."""
        masked = meta.get_masked_fields()
        if not isinstance(masked, list):
            raise ValueError("User mask metadata unavailable")
        names = {field.fieldname for field in masked}
        if not all(is_valid_text(name) and name == name.strip() for name in names):
            raise ValueError("User mask metadata malformed")
        return names

    def _fields_readable(self, meta, fields, parenttype=None, *, masked_fieldnames=None):
        """True when every named DocField is readable for the current user.

        Mirrors the verified v16 API: ``get_permlevel_access("read")`` for the
        field's permlevel and ``get_masked_fields()`` for masking. Callers may
        supply fieldnames from a validated mask list.
        """

        try:
            user = self.frappe.session.user
            if parenttype is None:
                accessible = set(meta.get_permlevel_access("read", user=user))
            else:
                accessible = set(
                    meta.get_permlevel_access("read", parenttype=parenttype, user=user)
                )
            if masked_fieldnames is None:
                masked_fields = (
                    meta.get_masked_fields() if parenttype is None
                    else meta.get_masked_fields(parenttype=parenttype)
                )
                masked_fieldnames = {
                    getattr(masked, "fieldname", None)
                    for masked in (masked_fields or ())
                }
            for field in fields:
                if field in masked_fieldnames:
                    return False
                definition = meta.get_field(field)
                if definition is None or definition.permlevel not in accessible:
                    return False
            return True
        except Exception:
            return False

    def _staff_active_actor(self):
        """Require the current signed-in principal to be an active System User."""
        try:
            actor = self.frappe.session.user
            sid = self.frappe.session.sid
            # Built-in principals are excluded by the Clinic staff policy;
            # Administrator's native roles are the entire Role catalog rather
            # than its stored Has Role rows.
            if not isinstance(actor, str) or not actor or actor in ("Guest", "Administrator"):
                return False
            if not isinstance(sid, str) or not sid:
                return False
            account = self.frappe.db.get_value(
                "User", actor, ["name", "enabled", "user_type"],
                as_dict=True, cache=False,
            )
            if not (
                account and account.get("name") == actor
                and account.get("enabled") == 1
                and account.get("user_type") == "System User"
            ):
                return False
            fresh = self.fresh_user_roles(actor)
            cached = self.frappe.get_roles(actor)
            if (fresh is None or not isinstance(cached, (tuple, list))
                    or any(not isinstance(role, str) or not role for role in cached)
                    or len(fresh) != len(set(fresh))
                    or len(cached) != len(set(cached))):
                return False
            automatic = set(policy.AUTOMATIC_FRAMEWORK_ROLES)
            return set(fresh) == set(cached).difference(automatic)
        except Exception:
            return False

    def _staff_fields_authorized(self, doctype, permission, fields, *, user, parenttype=None):
        """Check native doctype, DocField level, and masked-field authority."""
        try:
            if not self.frappe.has_permission(
                doctype, ptype=permission, user=user, parent_doctype=parenttype
            ):
                return False
            if not fields:
                return False
            meta = self.frappe.get_meta(doctype)
            if permission == "read":
                return self._fields_readable(meta, fields, parenttype=parenttype)
            levels = set(meta.get_permlevel_access(permission, parenttype=parenttype, user=user))
            write_levels = (
                set(meta.get_permlevel_access("write", parenttype=parenttype, user=user))
                if permission == "create" else levels
            )
            for field in fields:
                definition = meta.get_field(field)
                if definition is None:
                    return False
                level = definition.permlevel
                # Document.insert checks create on the document and then uses
                # write authority to preserve higher-permlevel fields.
                if level not in levels and not (permission == "create" and level > 0 and level in write_levels):
                    return False
            return True
        except Exception:
            return False

    def _staff_create_fields_authorized(self, fields, *, user):
        """Check the verified User insert projection after native create authority."""
        try:
            if tuple(fields) != _STAFF_CREATE_FIELDS:
                return False
            meta = self.frappe.get_meta("User")
            table = meta.get_field("roles")
            child_meta = self.frappe.get_meta("Has Role")
            role = child_meta.get_field("role")
            if (
                table is None or table.fieldtype != "Table" or table.options != "Has Role"
                or type(table.permlevel) is not int or table.permlevel < 1
                or child_meta.istable != 1
                or role is None or role.fieldtype != "Link" or role.options != "Role"
                or type(role.permlevel) is not int or role.permlevel != 0
            ):
                return False
            # Document.insert checks create for level 0 and resets only
            # higher-level parent fields by exact write level on new docs.
            levels = set(meta.get_permlevel_access("write", user=user))
            for field in _STAFF_CREATE_FIELDS:
                definition = meta.get_field(field)
                if (
                    definition is None or type(definition.permlevel) is not int
                    or definition.permlevel < 0
                    or (definition.permlevel > 0 and definition.permlevel not in levels)
                ):
                    return False
            return True
        except Exception:
            return False

    def _staff_role_map(self):
        """Resolve the production role map only for protected-target screening."""
        try:
            from clinic_ui.core import config

            parsed = config._role_map(self.setting("clinic_ui_production_role_map"))
            return dict(parsed) if parsed is not None else None
        except Exception:
            return None

    def staff_target(self, doctype, target):
        """Confirm a requested document under its native read permission."""
        try:
            actor = self.frappe.session.user
            if doctype == "User" and (target in ("Administrator", "Guest") or target == actor):
                return False
            doc = self.frappe.get_doc(doctype, target)
            doc.check_permission("read")
            return doc.name == target
        except Exception:
            return False

    def staff_user_target(self, user, actor, role_map, *, doc=None):
        """Check existing staff-target protections without borrowing role-write authority."""
        return self._staff_user_target(user, actor, role_map, doc=doc)

    def _staff_activation_target(self, user, actor, role_map, *, doc=None, enabled=None):
        """Veto an ineligible activation target; does not authorize the action."""
        if doc is None or type(enabled) is not bool or not is_wire_safe_text(user, 140):
            return False
        if (
            not isinstance(actor, str)
            or user.casefold() in (actor.casefold(), "administrator", "guest")
            or self._staff_system_manager_owner(user)
        ):
            return False
        return self._staff_user_target(
            user, actor, role_map, doc=doc, activation_state=enabled,
        )

    def _staff_user_target(self, user, actor, role_map, *, doc, activation_state=None):
        try:
            if user == actor or user in ("Administrator", "Guest"):
                return False
            exact = doc is not None
            if exact and (
                doc.doctype != "User" or doc.name != user or doc.email != user
                or actor != self.frappe.session.user
            ):
                return False
            meta = self.frappe.get_meta("User")
            if not self._fields_readable(
                meta, ("roles", "enabled", "user_type", "role_profile_name", "role_profiles",
                       "social_logins", "user_emails", "user_image", "banner_image"),
                masked_fieldnames=self._staff_user_masked_fieldnames(meta) if exact else None,
            ) or not self._fields_readable(
                self.frappe.get_meta("Has Role"), ("role",), parenttype="User"
            ) or not self._fields_readable(
                self.frappe.get_meta("User Social Login"), ("provider",), parenttype="User"
            ):
                return False
            if not exact:
                doc = self.frappe.get_doc("User", user)
            for permission in ("read", "write"):
                doc.check_permission(permission)
                if exact and self.frappe.has_permission(
                    "User", ptype=permission, user=actor, doc=doc,
                    ignore_share_permissions=True, throw=False,
                ) is not True:
                    return False
            enabled = doc.enabled
            if activation_state is None:
                if enabled != 1:
                    return False
            elif type(enabled) is not int or enabled != int(not activation_state):
                return False
            roles = [row.role for row in doc.roles or ()]
            if (
                doc.name != user or doc.user_type != "System User"
                or doc.role_profile_name or doc.role_profiles
                or any(row.provider != "frappe" for row in doc.social_logins or ())
                or doc.user_emails or doc.user_image or doc.banner_image
                or any(not isinstance(role, str) or not role for role in roles)
                or len(set(roles)) != len(roles)
                or (activation_state is None and any(
                    any(word in role.casefold() for word in ("admin", "manager")) for role in roles
                ))
            ):
                return False
            target_roles = set(roles)
            mapped_management = {role for code in ("MGR", "ADM") for role in role_map.get(code, ())}
            if activation_state is not None:
                target_roles = {role.casefold() for role in roles}
                mapped_management = {role.casefold() for role in mapped_management}
            if target_roles.intersection(mapped_management):
                return False
            if exact:
                from clinic_ui.core.owner_clinic_role_assignment import PROTECTED_ROLE_NAMES

                protected_roles = PROTECTED_ROLE_NAMES
                if activation_state is not None:
                    protected_roles = {role.casefold() for role in protected_roles | {"Workspace Manager"}}
                if target_roles.intersection(protected_roles) or not self.staff_role_edit_effects_safe(roles):
                    return False
            return self.owner_roles_keep_desk(roles)
        except Exception:
            return False

    def reset_native_read_snapshot(self):
        """Restart the native transaction so later locks read current rows."""

        self.frappe.db.rollback()

    def native_appointment_boundary_problem(self):
        """Return pinned-boundary drift, or ``None`` when fully reviewed.

        Tests supply ``frappe.appointment_boundary_snapshot``; production
        collects versions, controller hashes, hooks, overrides, server scripts
        and effective DocFields. Any failure is a non-empty problem so callers
        fail closed.
        """

        try:
            snapshot = getattr(
                self.frappe, "appointment_boundary_snapshot", None
            )
            if snapshot is None:
                snapshot = self._collect_appointment_boundary_snapshot()
            return appointment_contract.boundary_problem(snapshot)
        except Exception:
            return "boundary unreadable"

    def _checkin_profile_snapshot(self, hooks=None):
        if hooks is None:
            hooks = self.frappe.get_hooks() or {}
        overrides = hooks.get("override_whitelisted_methods") or {}
        key = f"{appointment_contract.CHECKIN_MODULE}.{appointment_contract.CHECKIN_NAME}"
        installed = self.frappe.get_installed_apps()
        if not isinstance(installed, (tuple, list)) or not all(
            isinstance(app, str) for app in installed
        ):
            raise ValueError("installed apps unreadable")
        return {
            "clinic_photos_installed": "clinic_photos" in installed,
            "checkin_whitelisted_override": overrides.get(key, ()),
        }

    def _collect_appointment_boundary_snapshot(self):
        """Collect the executable and effective-metadata boundary from Frappe."""

        import hashlib
        import importlib

        frappe = self.frappe

        def version(module_name, module=None):
            if module is not None:
                return getattr(module, "__version__", None)
            return getattr(importlib.import_module(module_name), "__version__", None)

        def source_hash(*parts):
            path = frappe.get_app_path("healthcare", *parts)
            with open(path, "rb") as handle:
                return hashlib.sha256(handle.read()).hexdigest()

        hooks = frappe.get_hooks() or {}
        doc_events = hooks.get("doc_events") or {}
        wildcard = doc_events.get("*") or {}
        overrides = hooks.get("override_doctype_class") or {}
        whitelisted = hooks.get("override_whitelisted_methods") or {}
        scheduler = hooks.get("scheduler_events") or {}
        server_scripts = frappe.get_all(
            "Server Script", filters={"disabled": 0}, limit=1, pluck="name"
        ) or ()

        def matching(doctype, filters):
            return frappe.get_all(
                doctype, filters=filters, limit=1, pluck="name"
            ) or ()

        controller = frappe.get_attr(
            appointment_contract.APPOINTMENT_CLASS_PATH
        )
        extend = hooks.get("extend_doctype_class") or {}
        meta = frappe.get_meta(appointment_contract.APPOINTMENT_DOCTYPE)
        behavior = {}
        for name in appointment_contract.APPOINTMENT_DOCTYPE_BEHAVIOR:
            value = meta.get(name)
            behavior[name] = "" if value is None else value
        return {
            **self._checkin_profile_snapshot(hooks),
            "versions": {
                "frappe": version("frappe", frappe),
                "erpnext": version("erpnext"),
                "healthcare": version("healthcare"),
            },
            "source_sha256": {
                "patient_appointment": source_hash(
                    "healthcare",
                    "doctype",
                    "patient_appointment",
                    "patient_appointment.py",
                ),
                "fee_validity": source_hash(
                    "healthcare", "doctype", "fee_validity", "fee_validity.py"
                ),
            },
            "controller_mro": tuple(
                f"{item.__module__}.{item.__name__}" for item in controller.__mro__
            ),
            "extend_doctype_class": tuple(
                extend.get(appointment_contract.APPOINTMENT_DOCTYPE) or ()
            ),
            "appointment_behavior": behavior,
            "enabled_notifications": len(
                matching(
                    "Notification",
                    {
                        "enabled": 1,
                        "document_type": appointment_contract.APPOINTMENT_DOCTYPE,
                    },
                )
            ),
            "enabled_webhooks": len(
                matching(
                    "Webhook",
                    {
                        "enabled": 1,
                        "webhook_doctype": appointment_contract.APPOINTMENT_DOCTYPE,
                    },
                )
            ),
            "active_workflows": len(
                matching(
                    "Workflow",
                    {
                        "is_active": 1,
                        "document_type": appointment_contract.APPOINTMENT_DOCTYPE,
                    },
                )
            ),
            "active_assignment_rules": len(
                matching(
                    "Assignment Rule",
                    {
                        "disabled": 0,
                        "document_type": appointment_contract.APPOINTMENT_DOCTYPE,
                    },
                )
            ),
            "enabled_automations": len(
                matching(
                    "Automation Flow",
                    {
                        "enabled": 1,
                        "document_type": appointment_contract.APPOINTMENT_DOCTYPE,
                    },
                )
            ),
            # Milestone Tracker has no `enabled` column: `disabled = 0` is the
            # live filter the wildcard on_change evaluator itself uses.
            "enabled_milestone_trackers": len(
                matching(
                    "Milestone Tracker",
                    {
                        "disabled": 0,
                        "document_type": appointment_contract.APPOINTMENT_DOCTYPE,
                    },
                )
            ),
            "patient_appointment_class": getattr(
                controller, "__module__", None
            ),
            "checkin_module": getattr(
                frappe.get_attr(
                    f"{appointment_contract.CHECKIN_MODULE}."
                    f"{appointment_contract.CHECKIN_NAME}"
                ),
                "__module__",
                None,
            ),
            "checkin_name": getattr(
                frappe.get_attr(
                    f"{appointment_contract.CHECKIN_MODULE}."
                    f"{appointment_contract.CHECKIN_NAME}"
                ),
                "__name__",
                None,
            ),
            "cancel_module": getattr(
                frappe.get_attr(
                    f"{appointment_contract.CANCEL_MODULE}."
                    f"{appointment_contract.CANCEL_NAME}"
                ),
                "__module__",
                None,
            ),
            "cancel_name": getattr(
                frappe.get_attr(
                    f"{appointment_contract.CANCEL_MODULE}."
                    f"{appointment_contract.CANCEL_NAME}"
                ),
                "__name__",
                None,
            ),
            "doc_events_patient_appointment": tuple(
                doc_events.get(appointment_contract.APPOINTMENT_DOCTYPE) or ()
            ),
            "wildcard_before_insert": tuple(
                wildcard.get("before_insert") or ()
            ),
            "wildcard_before_validate": tuple(
                wildcard.get("before_validate") or ()
            ),
            "wildcard_before_save": tuple(wildcard.get("before_save") or ()),
            "wildcard_after_insert": tuple(
                wildcard.get("after_insert") or ()
            ),
            "wildcard_on_update": tuple(wildcard.get("on_update") or ()),
            "wildcard_validate": tuple(wildcard.get("validate") or ()),
            "wildcard_on_change": tuple(wildcard.get("on_change") or ()),
            "override_doctype_class": tuple(
                overrides.get(appointment_contract.APPOINTMENT_DOCTYPE) or ()
            ),
            "cancel_whitelisted_override": tuple(
                whitelisted.get(
                    f"{appointment_contract.CANCEL_MODULE}."
                    f"{appointment_contract.CANCEL_NAME}"
                )
                or ()
            ),
            "scheduler_all": tuple(scheduler.get("all") or ()),
            "scheduler_daily": tuple(scheduler.get("daily") or ()),
            "enabled_server_scripts": len(server_scripts),
            "appointment_metadata": appointment_contract.normalize_meta_fields(
                frappe.get_meta(appointment_contract.APPOINTMENT_DOCTYPE).fields
            ),
            "patient_metadata": {
                name: value
                for name, value in appointment_contract.normalize_meta_fields(
                    frappe.get_meta(PATIENT_DOCTYPE).fields
                ).items()
                if name in appointment_contract.PATIENT_SOURCE_FIELDS
            },
            "appointment_type_metadata": {
                name: value
                for name, value in appointment_contract.normalize_meta_fields(
                    frappe.get_meta("Appointment Type").fields
                ).items()
                if name
                in appointment_contract.APPOINTMENT_TYPE_SOURCE_FIELDS
            },
        }

    def native_appointment_type_contract(self, appointment_type):
        """Return the reviewed Appointment Type mode and duration, or ``None``."""

        try:
            frappe = self.frappe
            user = frappe.session.user
            if not frappe.has_permission(
                "Appointment Type", ptype="read", doc=appointment_type, user=user
            ):
                return None
            meta = frappe.get_meta("Appointment Type")
            if not self._fields_readable(
                meta, appointment_contract.APPOINTMENT_TYPE_SOURCE_FIELDS
            ):
                return None
            row = frappe.db.get_value(
                "Appointment Type",
                appointment_type,
                list(appointment_contract.APPOINTMENT_TYPE_SOURCE_FIELDS),
                as_dict=True,
                cache=False,
            )
        except Exception:
            return None
        if not row:
            return None
        duration = self._row_value(row, "default_duration")
        mode = self._text_value(self._row_value(row, "allow_booking_for"))
        if isinstance(duration, bool) or not isinstance(duration, int) or duration <= 0:
            return None
        return {
            "appointment_type": self._text_value(
                self._row_value(row, "appointment_type")
            ),
            "default_duration": duration,
            "allow_booking_for": mode,
        }

    def native_appointment_type_duration(self, appointment_type):
        """Reviewed positive default duration, or ``None``."""

        contract = self.native_appointment_type_contract(appointment_type)
        return None if contract is None else contract["default_duration"]

    def _appointment_source_row(self, patient, appointment_type, *, for_update):
        """Read and normalize the locked Patient and Appointment Type sources."""

        frappe = self.frappe
        user = frappe.session.user
        if not frappe.has_permission(
            PATIENT_DOCTYPE, ptype="read", doc=patient, user=user
        ):
            return None
        if not frappe.has_permission(
            "Appointment Type", ptype="read", doc=appointment_type, user=user
        ):
            return None
        if not self._fields_readable(
            frappe.get_meta(PATIENT_DOCTYPE),
            appointment_contract.PATIENT_SOURCE_FIELDS,
        ):
            return None
        if not self._fields_readable(
            frappe.get_meta("Appointment Type"),
            appointment_contract.APPOINTMENT_TYPE_SOURCE_FIELDS,
        ):
            return None
        # Deterministic dependency lock order: Patient, then Appointment Type.
        patient_row = frappe.db.get_value(
            PATIENT_DOCTYPE,
            patient,
            list(appointment_contract.PATIENT_SOURCE_FIELDS),
            as_dict=True,
            cache=False,
            for_update=for_update,
        )
        type_row = frappe.db.get_value(
            "Appointment Type",
            appointment_type,
            list(appointment_contract.APPOINTMENT_TYPE_SOURCE_FIELDS),
            as_dict=True,
            cache=False,
            for_update=for_update,
        )
        if not patient_row or not type_row:
            return None
        sex = self._text_value(self._row_value(patient_row, "sex"))
        if sex and not frappe.has_permission(
            "Gender", ptype="read", doc=sex, user=user
        ):
            return None
        return {
            "patient_name": self._text_value(
                self._row_value(patient_row, "patient_name")
            ),
            "patient_sex": sex,
            "inpatient_record": self._text_value(
                self._row_value(patient_row, "inpatient_record")
            ),
            "emergency_record": self._text_value(
                self._row_value(patient_row, "emergency_record")
            ),
            "duration": self._row_value(type_row, "default_duration"),
            "allow_booking_for": self._text_value(
                self._row_value(type_row, "allow_booking_for")
            ),
        }

    def native_appointment_sources(self, patient, appointment_type, *, lock=True):
        """Lock and verify the exact Patient/Appointment Type fetch sources."""

        try:
            sources = self._appointment_source_row(
                patient, appointment_type, for_update=lock
            )
        except Exception:
            raise patient_write.WriteUncertain() from None
        if sources is None:
            raise patient_write.WriteUncertain()
        problem = appointment_contract.source_problem(sources)
        if problem is not None:
            raise patient_write.UnsafeSideEffect(problem)
        return sources

    def prepare_native_appointment_create(self, fields, *, expected=None):
        """Build and vet one department booking before any insert."""

        frappe = self.frappe
        doc = frappe.new_doc(APPOINTMENT_DOCTYPE)
        doc.patient = fields["patient"]
        doc.company = fields["company"]
        doc.appointment_type = fields["appointment_type"]
        doc.department = fields["department"]
        doc.appointment_for = "Department"
        doc.duration = fields["duration"]
        doc.appointment_date = fields["appointment_date"]
        doc.appointment_time = fields["appointment_time"]
        self._require_prepared_appointment(doc, expected or fields)
        return doc

    @staticmethod
    def _require_prepared_appointment(doc, expected):
        problem = appointment_contract.prepared_problem(doc, expected)
        if problem is not None:
            raise patient_write.UnsafeSideEffect(problem)

    def insert_native_appointment(self, doc, *, expected=None, today=None):
        """Insert once with the exact frozen expectation checked first."""

        self._require_prepared_appointment(doc, expected or {})
        doc.insert()
        native_appointment_id = getattr(doc, "name", None)
        if (
            not isinstance(native_appointment_id, str)
            or not native_appointment_id.strip()
        ):
            raise patient_write.WriteUncertain()
        return native_appointment_id

    def verify_native_appointment_insert(
        self, native_appointment_id, expected, sources, today
    ):
        """Revalidate the inserted booking, allowing only reviewed deltas.

        ``expected`` must be the snapshot frozen before ``doc.insert()``; the
        prepared document itself is never used here because insert mutates it.
        """

        try:
            doc = self.frappe.get_doc(
                APPOINTMENT_DOCTYPE, native_appointment_id, for_update=True
            )
        except Exception:
            raise patient_write.WriteUncertain() from None
        if doc is None or getattr(doc, "name", None) != native_appointment_id:
            raise patient_write.WriteUncertain()
        frozen = {
            key: expected.get(key) for key in APPOINTMENT_EXPECTED_KEYS
        }
        frozen.update(sources or {})
        problem = appointment_contract.inserted_problem(doc, frozen, today=today)
        if problem is not None:
            raise patient_write.WriteUncertain()
        return doc

    def _appointment_target_row(self, native_appointment_id):
        frappe = self.frappe
        user = frappe.session.user
        if not frappe.has_permission(
            APPOINTMENT_DOCTYPE,
            ptype="write",
            doc=native_appointment_id,
            user=user,
        ):
            return None
        meta = frappe.get_meta(APPOINTMENT_DOCTYPE)
        if not self._fields_readable(meta, APPOINTMENT_CONTRACT_FIELDS):
            return None
        try:
            doc = frappe.get_doc(APPOINTMENT_DOCTYPE, native_appointment_id)
        except Exception:
            return None
        return doc if doc is not None else None

    def native_appointment_target_problem(
        self, native_appointment_id, *, expected=None
    ):
        """Non-mutating closed-world target check used by detail action flags."""

        try:
            row = self._appointment_target_row(native_appointment_id)
        except Exception:
            return "target unreadable"
        if row is None:
            return "target unreadable"
        problem = appointment_contract.target_problem(row)
        if problem is not None:
            return problem
        problem = appointment_contract.identity_config_problem(row, expected)
        if problem is not None:
            return problem
        try:
            self._require_row_links_readable(row)
        except Exception:
            return "target links unreadable"
        try:
            sources = self.native_appointment_sources(
                self._text_value(self._row_value(row, "patient")),
                self._text_value(self._row_value(row, "appointment_type")),
                lock=False,
            )
        except Exception:
            return "target sources unreadable"
        if (
            self._text_value(self._row_value(row, "patient_name"))
            != sources["patient_name"]
            or self._text_value(self._row_value(row, "patient_sex"))
            != sources["patient_sex"]
            or self._row_value(row, "duration") != sources["duration"]
            or self._text_value(self._row_value(row, "appointment_for"))
            != sources["allow_booking_for"]
        ):
            return "target fetch values drifted"
        return None

    def native_appointment_modified(self, native_appointment_id):
        """Current authoritative version under native write authority."""

        try:
            frappe = self.frappe
            user = frappe.session.user
            if not frappe.has_permission(
                APPOINTMENT_DOCTYPE,
                ptype="write",
                doc=native_appointment_id,
                user=user,
            ):
                return None
            return self._text_value(
                frappe.db.get_value(
                    APPOINTMENT_DOCTYPE,
                    native_appointment_id,
                    "modified",
                    cache=False,
                )
            )
        except Exception:
            return None

    @staticmethod
    def _row_value(row, field):
        if hasattr(row, "get"):
            return row.get(field)
        return getattr(row, field, None)

    def _require_row_links_readable(self, row):
        """Require read authority for every populated reviewed link value."""

        frappe = self.frappe
        user = frappe.session.user
        meta = frappe.get_meta(APPOINTMENT_DOCTYPE)
        for field in APPOINTMENT_CONTRACT_FIELDS:
            value = self._row_value(row, field)
            if not value:
                continue
            definition = meta.get_field(field)
            if definition is None:
                raise frappe.PermissionError(DENIAL_MESSAGE)
            if definition.fieldtype == "Dynamic Link":
                raise frappe.PermissionError(DENIAL_MESSAGE)
            if definition.fieldtype != "Link":
                continue
            if not frappe.has_permission(
                definition.options, ptype="read", doc=value, user=user
            ):
                raise frappe.PermissionError(DENIAL_MESSAGE)
        patient = self._row_value(row, "patient")
        if not self.native_patient_can_read(patient):
            raise frappe.PermissionError(DENIAL_MESSAGE)

    def _require_appointment_links_readable(self, doc):
        self._require_row_links_readable(doc)

    def lock_appointment_target(
        self, native_appointment_id, *, base_modified=None, expected=None
    ):
        """Lock and freshly re-verify one writable target before any save.

        Order: the SQLite fence is already held, then this method restarts the
        native transaction snapshot, locks the appointment row with
        ``FOR UPDATE``, checks the pinned boundary, closed-world fields, links
        and settings, then locks the Patient and Appointment Type rows in that
        deterministic order and verifies the exact fetched values. Every value
        used after the lock is the currently committed value.

        ``base_modified`` is the client's optimistic-concurrency token for the
        reschedule and check-in paths. Cancel and manual no-show have no client
        version input (their body names a target and a reason only), so they
        pass ``None``: every decision they make is re-read under this lock and
        the ``notes`` preimage is taken from the locked row, so there is no
        stale value to overwrite.
        """

        frappe = self.frappe
        user = frappe.session.user
        if self.native_appointment_boundary_problem() is not None:
            raise patient_write.WriteUncertain()
        # No native write has happened yet; restarting the transaction removes
        # any stale consistent-read snapshot taken by earlier request checks.
        frappe.db.rollback()

        doc = frappe.get_doc(APPOINTMENT_DOCTYPE, native_appointment_id, for_update=True)
        if doc is None:
            raise patient_write.WriteUncertain()
        if not frappe.has_permission(
            APPOINTMENT_DOCTYPE, ptype="write", doc=native_appointment_id, user=user
        ):
            raise frappe.PermissionError(DENIAL_MESSAGE)

        meta = frappe.get_meta(APPOINTMENT_DOCTYPE)
        if not self._fields_readable(meta, APPOINTMENT_CONTRACT_FIELDS):
            raise frappe.PermissionError(DENIAL_MESSAGE)
        problem = appointment_contract.target_problem(doc)
        if problem is not None:
            raise patient_write.UnsafeSideEffect(problem)
        problem = appointment_contract.identity_config_problem(doc, expected)
        if problem is not None:
            raise patient_write.UnsafeSideEffect(problem)
        self._require_row_links_readable(doc)
        if self.healthcare_appointment_side_effects_unsafe() is not False:
            raise patient_write.UnsafeSideEffect("appointment settings are unsafe")

        sources = self.native_appointment_sources(
            self._text_value(getattr(doc, "patient", None)),
            self._text_value(getattr(doc, "appointment_type", None)),
            lock=True,
        )
        for field, source_field in (
            ("patient_name", "patient_name"),
            ("patient_sex", "patient_sex"),
        ):
            if self._text_value(getattr(doc, field, None)) != sources[source_field]:
                raise patient_write.UnsafeSideEffect(f"{field} fetch mismatch")
        if getattr(doc, "duration", None) != sources["duration"]:
            raise patient_write.UnsafeSideEffect("duration fetch mismatch")
        if self._text_value(getattr(doc, "appointment_for", None)) != sources[
            "allow_booking_for"
        ]:
            raise patient_write.UnsafeSideEffect("appointment_for fetch mismatch")

        if (
            base_modified is not None
            and not patient_write.modified_matches(
                self._text_value(getattr(doc, "modified", None)), base_modified
            )
        ):
            raise patient_write.StaleVersion()

        return AppointmentLockedState(
            doc=doc,
            patient=self._text_value(getattr(doc, "patient", None)),
            company=self._text_value(getattr(doc, "company", None)),
            department=self._text_value(getattr(doc, "department", None)),
            appointment_type=self._text_value(
                getattr(doc, "appointment_type", None)
            ),
            appointment_for=self._text_value(
                getattr(doc, "appointment_for", None)
            ),
            duration=getattr(doc, "duration", None),
            status=self._text_value(getattr(doc, "status", None)),
            appointment_date=self._text_value(
                getattr(doc, "appointment_date", None)
            ),
            appointment_time=self._time_value(
                getattr(doc, "appointment_time", None)
            ),
            modified=self._text_value(getattr(doc, "modified", None)),
            patient_name=self._text_value(
                getattr(doc, "patient_name", None)
            ),
            patient_sex=self._text_value(getattr(doc, "patient_sex", None)),
            notes=self._text_value(getattr(doc, "notes", None)),
            practitioner=self._text_value(getattr(doc, "practitioner", None)),
            event=self._text_value(getattr(doc, "event", None)),
            invoiced=getattr(doc, "invoiced", None),
            ref_sales_invoice=self._text_value(
                getattr(doc, "ref_sales_invoice", None)
            ),
            paid_amount=getattr(doc, "paid_amount", None),
            insurance_coverage=self._text_value(
                getattr(doc, "insurance_coverage", None)
            ),
            service_request=self._text_value(
                getattr(doc, "service_request", None)
            ),
            mode_of_payment=self._text_value(
                getattr(doc, "mode_of_payment", None)
            ),
        )

    def save_appointment_reschedule(self, state, fields, today=None):
        """Apply date/time to the locked document and verify the controller result.

        ``today`` is read after the appointment row lock by the caller so a
        midnight boundary cannot be crossed between preflight and save. The
        controller derives status/datetimes/title; only those reviewed deltas
        are accepted.
        """

        doc = state.doc
        if state.status not in APPOINTMENT_RESCHEDULE_STATUSES:
            raise appointment_write.AppointmentTargetNotEligible()

        doc.appointment_date = fields["appointment_date"]
        doc.appointment_time = fields["appointment_time"]
        doc.save()

        if today is None:
            today = self.site_today()
        if today is None:
            raise patient_write.WriteUncertain()
        saved_date = self._text_value(getattr(doc, "appointment_date", None))
        saved_time = self._time_value(getattr(doc, "appointment_time", None))
        saved_status = self._text_value(getattr(doc, "status", None))
        if saved_date != fields["appointment_date"] or saved_time != fields[
            "appointment_time"
        ]:
            raise patient_write.WriteUncertain()
        if saved_status not in APPOINTMENT_RESCHEDULE_STATUSES:
            raise patient_write.WriteUncertain()
        if saved_date > today and saved_status not in ("Scheduled", "Confirmed"):
            raise patient_write.WriteUncertain()
        if saved_date == today and saved_status not in ("Open", "Confirmed"):
            raise patient_write.WriteUncertain()
        problem = appointment_contract.target_problem(doc)
        if problem is not None:
            raise patient_write.WriteUncertain()
        derived = appointment_contract.expected_derived(
            {
                "patient": state.patient,
                "department": state.department,
                "patient_name": state.patient_name,
                "duration": state.duration,
                "appointment_date": fields["appointment_date"],
                "appointment_time": fields["appointment_time"],
            },
            today,
        )
        if derived is None:
            raise patient_write.WriteUncertain()
        for field in (
            "appointment_datetime",
            "appointment_end_datetime",
            "title",
        ):
            # The controller may leave a Datetime as a typed value in memory;
            # compare it in the same site format the expectation builder emits.
            value = appointment_contract.canonical_value(
                field, getattr(doc, field, None)
            )
            if value != derived[field]:
                raise patient_write.WriteUncertain()
        for field, expected in (
            ("patient_name", state.patient_name),
            ("patient_sex", state.patient_sex),
        ):
            if self._text_value(getattr(doc, field, None)) != expected:
                raise patient_write.WriteUncertain()
        for field, expected in (
            ("patient", state.patient),
            ("company", state.company),
            ("department", state.department),
            ("appointment_type", state.appointment_type),
            ("appointment_for", state.appointment_for),
        ):
            if self._text_value(getattr(doc, field, None)) != expected:
                raise patient_write.WriteUncertain()
        if getattr(doc, "duration", None) != state.duration:
            raise patient_write.WriteUncertain()

    @staticmethod
    def _native_check_in_function():
        """Import the pinned module-level check-in entry point or fail closed."""

        try:
            module = __import__(
                NATIVE_CHECKIN_MODULE, fromlist=[NATIVE_CHECKIN_NAME]
            )
        except Exception:
            raise patient_write.WriteUncertain() from None
        function = getattr(module, NATIVE_CHECKIN_NAME, None)
        if not callable(function):
            raise patient_write.WriteUncertain()
        return function

    def native_appointment_checkin(self, state, today):
        """Invoke the pinned native check-in inside the locked transaction.

        The real module-level ``check_in_appointment`` is called by name; no
        document method is assumed. Immediately before the call the locked
        status and the site's current date are revalidated. The resulting saved
        status is read back with a locking read.
        """

        if today is None:
            raise patient_write.WriteUncertain()
        if state.status not in APPOINTMENT_CHECKIN_STATUSES:
            raise appointment_write.AppointmentTargetNotEligible()
        if state.appointment_date != today:
            raise appointment_write.AppointmentTargetNotEligible()

        try:
            profile = appointment_contract.checkin_profile(self._checkin_profile_snapshot())
            if profile == "stock":
                check_in = self._native_check_in_function()
            elif profile == "photo":
                from clinic_photos.visit.checkin import check_in_appointment

                check_in = check_in_appointment
            else:
                raise patient_write.WriteUncertain()
            check_in(state.doc.name)
        except Exception:
            raise patient_write.WriteUncertain() from None

        try:
            doc = self.frappe.get_doc(
                APPOINTMENT_DOCTYPE, state.doc.name, for_update=True
            )
        except Exception:
            raise patient_write.WriteUncertain() from None
        if doc is None:
            raise patient_write.WriteUncertain()
        if self._text_value(getattr(doc, "status", None)) != (
            APPOINTMENT_CHECKED_IN_STATUS
        ):
            raise patient_write.WriteUncertain()
        if appointment_contract.target_problem(doc) is not None:
            raise patient_write.WriteUncertain()
        for field, expected in (
            ("patient", state.patient),
            ("company", state.company),
            ("department", state.department),
            ("appointment_type", state.appointment_type),
            ("appointment_for", state.appointment_for),
            ("appointment_date", today),
            ("appointment_time", state.appointment_time),
            ("patient_name", state.patient_name),
            ("patient_sex", state.patient_sex),
        ):
            value = self._time_value(getattr(doc, field, None)) if (
                field == "appointment_time"
            ) else self._text_value(getattr(doc, field, None))
            if value != expected:
                raise patient_write.WriteUncertain()
        if getattr(doc, "duration", None) != state.duration:
            raise patient_write.WriteUncertain()
        position = getattr(doc, "position_in_queue", None)
        if isinstance(position, bool) or not isinstance(position, int) or position < 1:
            raise patient_write.WriteUncertain()

    def native_appointment_action_detail(self, native_appointment_id):
        """Read the cancel/no-show decision fields under the same read checks.

        The list fields come from :meth:`native_appointment_view` (document
        read, permlevel and masking checks). The remaining decision fields are
        reviewed permlevel-0 DocFields, checked with the same helper before any
        value is fetched. ``None`` fails the caller closed.
        """

        detail = self.native_appointment_view(native_appointment_id)
        if detail is None:
            return None
        try:
            frappe = self.frappe
            meta = frappe.get_meta(APPOINTMENT_DOCTYPE)
            if not self._fields_readable(meta, APPOINTMENT_ACTION_FIELDS):
                return None
            for field in APPOINTMENT_ACTION_TEXT_FIELDS:
                detail[field] = self._text_value(
                    frappe.db.get_value(
                        APPOINTMENT_DOCTYPE, native_appointment_id, field
                    )
                )
            for field in APPOINTMENT_ACTION_RAW_FIELDS:
                detail[field] = frappe.db.get_value(
                    APPOINTMENT_DOCTYPE, native_appointment_id, field
                )
        except Exception:
            return None
        return detail

    @staticmethod
    def _native_cancel_function():
        """Import the pinned module-level ``cancel_appointment`` or fail closed."""

        try:
            module = __import__(
                appointment_contract.CANCEL_MODULE,
                fromlist=[appointment_contract.CANCEL_NAME],
            )
        except Exception:
            raise patient_write.WriteUncertain() from None
        function = getattr(module, appointment_contract.CANCEL_NAME, None)
        if not callable(function):
            raise patient_write.WriteUncertain()
        return function

    def _site_now(self):
        """Return the site timestamp used verbatim in the appended note line."""

        try:
            value = self.frappe.utils.now()
        except Exception:
            raise patient_write.WriteUncertain() from None
        if not isinstance(value, str) or NOTE_TIMESTAMP.fullmatch(value) is None:
            raise patient_write.WriteUncertain()
        for shape in NOTE_TIMESTAMP_FORMATS:
            try:
                _datetime.strptime(value, shape)
            except ValueError:
                continue
            return value
        raise patient_write.WriteUncertain()

    def _append_note(self, state, kind, reason, actor):
        """Return the contract-pinned ``notes`` postimage for one transition."""

        line = appointment_contract.note_line(
            kind, actor=actor, reason=reason, recorded_at=self._site_now()
        )
        return appointment_contract.note_postimage(state.notes, line)

    def _verify_transition(self, state, postimage, postcondition):
        """Re-read the saved row and assert the closed-world post-conditions."""

        try:
            doc = self.frappe.get_doc(
                APPOINTMENT_DOCTYPE, state.doc.name, for_update=True
            )
        except Exception:
            raise patient_write.WriteUncertain() from None
        if doc is None:
            raise patient_write.WriteUncertain()
        if postcondition(doc, postimage) is not None:
            raise patient_write.WriteUncertain()
        if appointment_contract.transition_problem(doc) is not None:
            raise patient_write.WriteUncertain()
        for field, expected in (
            ("patient", state.patient),
            ("company", state.company),
            ("department", state.department),
            ("appointment_type", state.appointment_type),
            ("appointment_for", state.appointment_for),
            ("appointment_date", state.appointment_date),
            ("appointment_time", state.appointment_time),
            ("patient_name", state.patient_name),
            ("patient_sex", state.patient_sex),
        ):
            value = (
                self._time_value(getattr(doc, field, None))
                if field == "appointment_time"
                else self._text_value(getattr(doc, field, None))
            )
            if value != expected:
                raise patient_write.WriteUncertain()
        if getattr(doc, "duration", None) != state.duration:
            raise patient_write.WriteUncertain()
        return doc

    def cancel_native_appointment(self, state, reason, actor):
        """Drive the pinned cancel transition inside the locked transaction.

        The reviewed rule (design ruling 4) is: call the installed
        ``cancel_appointment(appointment_id)`` handler, then write the terminal
        ``Cancelled`` status and the reason line through the controller's own
        ``save()``, whose ``set_status`` preserves terminal values. The returned
        state is read back: status, verbatim note and every reviewed identity
        field unchanged. The fee-validity and calendar branches are attested
        from that state, not deep-verified; the linked-record branches are
        refused pre-fence by the contract.
        """

        problem = appointment_contract.cancel_target_problem(state)
        if problem is not None or appointment_contract.transition_problem(state.doc) is not None:
            raise appointment_write.AppointmentTargetNotEligible()

        postimage = self._append_note(
            state, appointment_contract.CANCEL_KIND, reason, actor
        )
        cancel = self._native_cancel_function()
        try:
            cancel(state.doc.name)
        except Exception:
            raise patient_write.WriteUncertain() from None

        state.doc.status = appointment_contract.CANCELLED_STATUS
        state.doc.notes = postimage
        try:
            state.doc.save()
        except Exception:
            raise patient_write.WriteUncertain() from None

        doc = self._verify_transition(
            state, postimage, appointment_contract.cancel_postcondition_problem
        )

        # The pinned handler cancels the linked calendar Event only on the
        # practitioner branch; on that branch the Event status is verified.
        if appointment_contract.cancel_event_expected(state) and state.event:
            try:
                event_status = self.frappe.db.get_value(
                    NOTE_EVENT_DOCTYPE, state.event, "status"
                )
            except Exception:
                raise patient_write.WriteUncertain() from None
            if event_status != appointment_contract.CANCELLED_STATUS:
                raise patient_write.WriteUncertain()
        return doc

    def no_show_native_appointment(self, state, reason, actor):
        """Write the installed terminal ``No Show`` status and the reason line.

        The installed ``set_status`` treats ``No Show`` as terminal and tolerates
        it on save (patient_appointment.py:133-150), so this is the designed
        transition rather than a bare status write: the controller's own
        validate/on_update path runs, and the returned state is checked for the
        exact status, the verbatim note and every reviewed identity field.
        """

        problem = appointment_contract.no_show_target_problem(state)
        if problem is not None or appointment_contract.transition_problem(state.doc) is not None:
            raise appointment_write.AppointmentTargetNotEligible()

        postimage = self._append_note(
            state, appointment_contract.NO_SHOW_KIND, reason, actor
        )
        state.doc.status = appointment_contract.NO_SHOW_STATUS
        state.doc.notes = postimage
        try:
            state.doc.save()
        except Exception:
            raise patient_write.WriteUncertain() from None

        return self._verify_transition(
            state, postimage, appointment_contract.no_show_postcondition_problem
        )

    def native_patient_view(self, native_patient_id):
        """Allowlisted detail fields under document and field-level read rights.

        Both checks are verified Frappe v16 APIs:

        - ``frappe.has_permission(doctype, "read", doc=name, user=user)`` for the
          document (``frappe/permissions.py:81``).
        - ``frappe.get_meta(doctype).get_permlevel_access("read", user=user)``
          for the readable permlevels (``frappe/model/meta.py:745-753``), then
          each field's ``permlevel``.
        - ``frappe.get_meta(doctype).get_masked_fields()`` for the current
          user's masked fields (``frappe/model/meta.py:195-214``). Masking is a
          separate permission axis from permlevel: a masked field is refused
          even when its permlevel is readable.

        A field above the accessible level, a masked allowed field, an
        unresolvable mask list or a missing record keeps the whole read closed,
        and no field is fetched before every check passes.
        """

        try:
            frappe = self.frappe
            user = frappe.session.user
            if not frappe.has_permission(
                PATIENT_DOCTYPE, ptype="read", doc=native_patient_id, user=user
            ):
                return None
            meta = frappe.get_meta(PATIENT_DOCTYPE)
            accessible_permlevels = meta.get_permlevel_access("read", user=user)
            for field in PATIENT_DOCFIELD_FIELDS:
                field_definition = meta.get_field(field)
                if (
                    field_definition is None
                    or field_definition.permlevel not in accessible_permlevels
                ):
                    return None
            masked_fields = meta.get_masked_fields() or ()
            masked_names = {
                masked.fieldname
                for masked in masked_fields
                if getattr(masked, "fieldname", None)
            }
            if any(field in masked_names for field in PATIENT_DOCFIELD_FIELDS):
                return None
            # Standard columns have no DocField metadata. Use ``name`` only
            # to confirm identity, never in the returned detail.
            fields = ["name", *PATIENT_VIEW_FIELDS]
            row = frappe.db.get_value(
                PATIENT_DOCTYPE, {"name": native_patient_id}, fields,
                as_dict=True, cache=False, order_by=None,
            )
            if (
                not isinstance(row, dict)
                or set(row) != set(fields)
                or row["name"] != native_patient_id
                or not is_valid_text(row["patient_name"])
            ):
                return None
            detail = {field: self._text_value(row[field]) for field in PATIENT_VIEW_FIELDS}
        except Exception:
            return None
        return detail

    # -- local synthetic write path -------------------------------------

    def write_deployment_approved(self):
        """Enforceable write gate: exact approved site plus private marker.

        The marker must be private, sit outside ``site_config.json`` and be
        bound to the initialized fence store's ``deployment_id``. A copied
        config, matching hostname or a second site on the same bench cannot
        satisfy it. Any read or parse failure denies.
        """

        try:
            if self.site != config.APPROVED_WRITE_SITE:
                return False
            private = self.frappe.get_site_path("private")
            anchor_path = os.path.join(private, fence_store.ANCHOR_FILENAME)
            anchor = fence_store.read_anchor(anchor_path)
            return deployment_marker.read_marker(
                private, self.site, anchor.deployment_id
            )
        except Exception:
            return False

    def write_fence_ready(self):
        """True only when the fence store opens, verifies and is ready.

        This is the bootstrap capability check, not a write. It opens the
        anchored store and then runs the ledger's synchronized readiness check:
        no manual-investigation latch and no unresolved key or barrier. A
        missing, uninitialized, replaced or corrupt store, a held lock, a latch,
        a dispatched key, a committed-but-unacknowledged barrier, an unknown
        terminal or any read error returns ``False``.
        """

        try:
            return self._ledger().ready() is True
        except Exception:
            return False

    def healthcare_settings_side_effects_unsafe(self):
        """True when installed Healthcare Settings would cause unwanted effects.

        Frappe healthcare v16 ``Patient.after_insert`` disables the patient when
        ``collect_registration_fee`` is set and otherwise calls
        ``send_registration_sms``; that helper sends only when
        ``send_registration_msg`` is set. ``Patient.on_update`` creates or
        updates a Customer when ``link_customer_to_patient`` is set. All three
        are unsafe for this synthetic local path, so any truthy value fails
        closed. A read failure is also unsafe.
        """

        try:
            for field in (
                "collect_registration_fee",
                "send_registration_msg",
                "link_customer_to_patient",
            ):
                if self.frappe.db.get_single_value("Healthcare Settings", field):
                    return True
            return False
        except Exception:
            return True

    def native_patient_target_unsafe(self, native_patient_id):
        """True when the target record carries a contact/customer/user value.

        ``Patient.on_update`` can update a Customer, a Contact, or create a
        Website User from these fields. This path must never trigger those, so
        any populated value fails closed, as does a missing row or read error.
        """

        try:
            row = self.frappe.db.get_value(
                PATIENT_DOCTYPE,
                native_patient_id,
                ["invite_user", "email", "mobile", "phone", "customer", "user_id"],
                as_dict=True,
            )
            if row is None:
                return True
            for field in (
                "invite_user",
                "email",
                "mobile",
                "phone",
                "customer",
                "user_id",
            ):
                value = row.get(field) if hasattr(row, "get") else getattr(
                    row, field, None
                )
                if value:
                    return True
            return False
        except Exception:
            return True

    def respond_write(self, status, payload):
        """Return a write payload with an explicit non-200 status when needed.

        The error sanitizer replaces every clinic error body with a fixed code.
        For a server-set 409, record the safe write code in a request-local
        flag so the sanitizer can preserve ``WRITE_LOCKED`` /
        ``OPERATION_CONFLICT`` / ``STALE_VERSION`` without trusting the body.
        """

        if status != 200:
            try:
                self.frappe.local.response["http_status_code"] = status
            except Exception:
                pass
        if (
            status == 409
            and isinstance(payload, dict)
            and payload.get("code") in WRITE_ERROR_CODES
        ):
            try:
                self.frappe.local.flags.clinic_ui_write_error_code = payload["code"]
            except Exception:
                pass
        return payload

    def strip_message_channels(self):
        """Remove Frappe message channels from an otherwise successful write.

        The native controller or a helper can queue ``frappe.msgprint`` /
        message-log entries even when the write succeeds. Those channels are
        serialized independently of traceback settings, so clear them before
        returning success. Failure to clear is swallowed: the read surfaces
        already suppress on error, and this must not become a new failure path.
        """

        try:
            local = self.frappe.local
            if hasattr(local, "message_log"):
                local.message_log = []
            response = getattr(local, "response", None)
            if isinstance(response, dict):
                for key in UNSAFE_V1_KEYS:
                    response.pop(key, None)
                response.pop("messages", None)
                response.pop("errors", None)
            flags = getattr(local, "flags", None)
            if flags is not None:
                flags.error_message = None
        except Exception:
            return

    def native_patient_can_create(self):
        """Role-level native create authority, checked before any fence access."""

        try:
            return bool(
                self.frappe.has_permission(
                    PATIENT_DOCTYPE,
                    ptype="create",
                    user=self.frappe.session.user,
                )
            )
        except Exception:
            return False

    def native_patient_can_write(self, native_patient_id=None):
        """Role-level or exact-document native write authority."""

        try:
            return bool(
                self.frappe.has_permission(
                    PATIENT_DOCTYPE,
                    ptype="write",
                    doc=native_patient_id,
                    user=self.frappe.session.user,
                )
            )
        except Exception:
            return False

    def native_gender_exists(self, sex):
        """True only for a live Gender readable by the current user."""

        try:
            frappe = self.frappe
            user = frappe.session.user
            if not frappe.has_permission("Gender", ptype="read", user=user):
                return False
            return bool(frappe.db.exists("Gender", sex))
        except Exception:
            return False

    def native_gender_options(self, limit):
        """Bounded, permission-aware Gender master names for the current user.

        ``frappe.get_list`` applies the framework's own permission filtering and
        permission-query conditions for the session user; ``get_all`` and raw
        SQL are deliberately never used. A caller without role-level Gender read
        authority, an invalid limit, a failed query or an unexpected shape
        returns ``None`` so the endpoint refuses instead of inventing options.
        """

        if (
            not isinstance(limit, int)
            or isinstance(limit, bool)
            or limit < 1
            or limit > 1000
        ):
            return None
        try:
            frappe = self.frappe
            user = frappe.session.user
            if not frappe.has_permission("Gender", ptype="read", user=user):
                return None
            rows = frappe.get_list(
                "Gender",
                fields=["name"],
                order_by="name asc",
                limit_page_length=limit,
            )
        except Exception:
            return None
        if not isinstance(rows, (list, tuple)):
            return None
        names = []
        for row in rows:
            name = (
                row.get("name")
                if hasattr(row, "get")
                else getattr(row, "name", None)
            )
            if isinstance(name, str) and is_valid_text(name):
                names.append(normalize_identifier(name))
        return names

    def native_patient_modified(self, native_patient_id):
        """Current authoritative modified value under native write authority."""

        try:
            frappe = self.frappe
            user = frappe.session.user
            if not frappe.has_permission(
                PATIENT_DOCTYPE, ptype="write", doc=native_patient_id, user=user
            ):
                return None
            return self._text_value(
                frappe.db.get_value(PATIENT_DOCTYPE, native_patient_id, "modified")
            )
        except Exception:
            return None

    def native_patient_create(self, fields):
        """Prepare, inspect and insert one Patient through the native controller."""

        doc = self.prepare_native_patient_create(fields)
        return self.insert_native_patient(doc)

    def prepare_native_patient_create(self, fields):
        """Build and vet a Patient before any insert or fence dispatch.

        Frappe applies field defaults when the document is constructed and the
        controller's ``before_insert`` adds selling/customer defaults. This
        method applies ``before_insert``, then rejects any populated
        Customer/Contact/Address/email/phone/user/invite trigger field. The
        returned document is only inserted after the endpoint's authorization,
        settings and target checks and the operation fence are in place;
        ``insert_native_patient`` re-applies defaults and re-checks immediately
        before the insert.

        No ``ignore_permissions`` is used anywhere. Only the strict fields plus
        server-owned ``invite_user = 0`` are set by this path.
        """

        frappe = self.frappe
        doc = frappe.new_doc(PATIENT_DOCTYPE)
        doc.first_name = fields["first_name"]
        if fields.get("last_name") is not None:
            doc.last_name = fields["last_name"]
        doc.sex = fields["sex"]
        if fields.get("dob") is not None:
            doc.dob = fields["dob"]
        doc.invite_user = 0

        before_insert = getattr(doc, "before_insert", None)
        if callable(before_insert):
            before_insert()
        self._require_clean_new_patient(doc)
        return doc

    def native_registration_contact_defaults_safe(self) -> bool:
        """Check Google sync flags on an unsaved native Contact."""

        doc = self.frappe.new_doc("Contact")
        pulled = getattr(doc, "pulled_from_google_contacts", None)
        sync = getattr(doc, "sync_with_google_contacts", None)
        return type(pulled) is int and pulled == 0 and type(sync) is int and sync == 0

    def prepare_native_patient_registration(self, fields, *, ordinary=False):
        """Vet construction defaults without running native insert hooks."""

        if type(ordinary) is not bool:
            raise patient_write.WriteUncertain() from None
        doc = self.frappe.new_doc(PATIENT_DOCTYPE)
        # The installed native form defaults invitations on; Clinic never does.
        doc.invite_user = 0
        if ordinary:
            # The site's native Patient default is not a caller-supplied
            # address. Ordinary registration must not persist it implicitly.
            doc.country = ""
        self._require_clean_new_patient(doc)
        nickname_field = self.frappe.get_meta(PATIENT_DOCTYPE, cached=False).get_field(
            "custom_nickname"
        )
        if (
            getattr(nickname_field, "fieldtype", None) != "Data"
            or getattr(nickname_field, "reqd", None) != 0
            or getattr(nickname_field, "permlevel", None) != 0
            or getattr(nickname_field, "options", None) not in (None, "")
            or getattr(nickname_field, "default", None) not in (None, "")
            or getattr(doc, "custom_nickname", None) not in (None, "")
        ):
            raise patient_write.UnsafeSideEffect("custom_nickname")

        mobile = fields.get("mobile")
        if (
            not isinstance(mobile, str)
            or patient_write.MOBILE_DIGITS_RE.fullmatch(mobile) is None
        ):
            raise patient_write.WriteInputError("mobile is invalid")

        doc.first_name = fields["first_name"]
        if fields.get("last_name") is not None:
            doc.last_name = fields["last_name"]
        doc.sex = fields["sex"]
        if fields.get("dob") is not None:
            doc.dob = fields["dob"]
        doc.mobile = mobile
        if ordinary and fields.get("phone") is not None:
            doc.phone = fields["phone"]
        if fields.get("email") is not None:
            doc.email = fields["email"]
        if fields.get("nickname") is not None:
            doc.custom_nickname = fields["nickname"]
        return doc

    def insert_native_patient_registration(self, doc, *, ordinary=False):
        """Insert once via native hooks; read back exact identity in this transaction.

        Unwired: caller must prove D20/D24 guards before insert and verify the
        persisted Patient, Contact and applicable Customer in the same
        transaction. Identity readback does not prove permissions or side effects.
        """

        if type(ordinary) is not bool:
            raise patient_write.WriteUncertain() from None
        doc.insert()
        native_patient_id = getattr(doc, "name", None)
        if (
            not is_valid_text(native_patient_id, 140)
            or native_patient_id != native_patient_id.strip()
        ):
            raise patient_write.WriteUncertain() from None

        try:
            if ordinary:
                row = self.frappe.db.get_value(
                    PATIENT_DOCTYPE, {"name": native_patient_id}, ("name", "creation"),
                    as_dict=True, cache=False, order_by=None,
                )
            else:
                row = self.frappe.db.get_value(
                    PATIENT_DOCTYPE, native_patient_id, ("name", "creation"),
                    as_dict=True, cache=False,
                )
        except Exception:
            raise patient_write.WriteUncertain() from None
        if (
            not isinstance(row, dict)
            or set(row) != {"name", "creation"}
            or row["name"] != native_patient_id
        ):
            raise patient_write.WriteUncertain() from None
        creation = row["creation"]
        if (
            not isinstance(creation, _datetime)
            or creation.tzinfo is not None
            or creation.year < 1000
        ):
            raise patient_write.WriteUncertain() from None
        return native_patient_id, creation

    @staticmethod
    def _require_clean_new_patient(doc):
        """Reject any default-injected side-effect trigger before insert."""

        for field in PATIENT_CREATE_TRIGGER_FIELDS:
            if getattr(doc, field, None):
                raise patient_write.UnsafeSideEffect(field)
        if getattr(doc, "invite_user", None):
            raise patient_write.UnsafeSideEffect("invite_user")

    def insert_native_patient(self, doc):
        """Re-apply defaults, re-vet, then insert the Patient once."""

        before_insert = getattr(doc, "before_insert", None)
        if callable(before_insert):
            before_insert()
        self._require_clean_new_patient(doc)
        doc.insert()
        native_patient_id = getattr(doc, "name", None)
        if not isinstance(native_patient_id, str) or not native_patient_id.strip():
            raise patient_write.WriteUncertain()
        return native_patient_id

    def native_patient_update(self, native_patient_id, fields, base_modified):
        """Optimistic-concurrency update through the native controller.

        The Patient row is locked and its ``modified`` value is compared to
        ``base_modified`` before any field is applied. ``doc.save()`` is called
        without ``ignore_permissions``.
        """

        frappe = self.frappe
        user = frappe.session.user
        if not frappe.has_permission(
            PATIENT_DOCTYPE, ptype="write", doc=native_patient_id, user=user
        ):
            raise frappe.PermissionError(DENIAL_MESSAGE)

        rows = frappe.db.sql(
            "SELECT modified FROM `tabPatient` WHERE name=%s FOR UPDATE",
            (native_patient_id,),
            as_dict=True,
        )
        if not rows:
            raise patient_write.WriteUncertain()
        row = rows[0]
        current = row.get("modified") if hasattr(row, "get") else row["modified"]
        if not patient_write.modified_matches(current, base_modified):
            raise patient_write.StaleVersion()

        doc = frappe.get_doc(PATIENT_DOCTYPE, native_patient_id)
        if not frappe.has_permission(
            PATIENT_DOCTYPE, ptype="write", doc=native_patient_id, user=user
        ):
            raise frappe.PermissionError(DENIAL_MESSAGE)

        for field, value in fields.items():
            setattr(doc, field, value)
        doc.invite_user = 0
        doc.save()
        return native_patient_id

    def save_enrolled_patient_edit(self, doc, fields, creation):
        """Save a checked Patient through its native controller and latest check."""
        from clinic_ui.runtime.production_patient_edit import is_patient_timestamp_mismatch

        try:
            for field, value in fields.items():
                doc.set(field, value)
            doc.save()
        except Exception as exc:
            if is_patient_timestamp_mismatch(self.frappe, exc, doc):
                raise patient_write.StaleVersion() from exc
            raise patient_write.WriteUncertain() from exc

        if doc.get_doc_before_save().creation != creation:
            raise patient_write.WriteUncertain()

    def commit(self):
        """The one explicit site DB commit for a fenced native write."""

        self.frappe.db.commit()

    def rollback(self):
        """Discard an uncommitted failed native write before the request ends.

        Frappe commits unsafe requests at request end. A caught post-dispatch
        failure must not let that implicit commit persist a partial Patient,
        Customer, Contact or other side effect. The operation key still stays
        locked/uncertain; this only removes the partial transaction.
        """

        self.frappe.db.rollback()

    def _ledger(self):
        if self._write_ledger is not None:
            return self._write_ledger
        try:
            private = self.frappe.get_site_path("private")
            directory = os.path.join(private, fence_store.STORE_DIRNAME)
            anchor_path = os.path.join(private, fence_store.ANCHOR_FILENAME)
            self._write_ledger = fence_store.open_store(directory, anchor_path)
        except write_fence.StoreUnavailable as exc:
            raise patient_write.StoreUnavailable() from exc
        except Exception as exc:
            raise patient_write.StoreUnavailable() from exc
        return self._write_ledger

    def lookup_create_receipt(self, actor, operation_key):
        """Return a committed create receipt, ``None``, or raise a lock state."""

        ledger = self._ledger()
        try:
            record = ledger.lookup(
                actor=actor, kind="create", operation_key=operation_key
            )
        except write_fence.StoreUnavailable as exc:
            raise patient_write.StoreUnavailable() from exc
        except write_fence.FenceError as exc:
            raise patient_write.WriteUncertain() from exc
        if record is None:
            return None
        if record.state == write_fence.COMMITTED:
            return record.receipt
        raise patient_write.WriteLocked()

    def list_committed_create_receipts(self, limit, operation_key=None):
        """Read-only bounded enumeration of committed create receipts.

        The enumeration never claims, appends, acknowledges or latches. A
        missing, replaced or corrupt fence raises ``StoreUnavailable`` so the
        caller can keep the static directory; an inconsistent ledger raises
        ``WriteUncertain`` so a read fails closed instead of guessing.
        """

        ledger = self._ledger()
        try:
            return ledger.committed_create_receipts(
                limit=limit, operation_key=operation_key
            )
        except write_fence.StoreUnavailable as exc:
            raise patient_write.StoreUnavailable() from exc
        except write_fence.FenceError as exc:
            raise patient_write.WriteUncertain() from exc

    def acknowledge_write(self, secret, actor, kind, operation_key, ack_token):
        """Verify a success acknowledgement and resolve the write barrier.

        The token must bind this actor, kind, operation key and the durable
        receipt already stored for the committed operation. A mismatch or a
        non-committed operation returns ``invalid`` without changing anything.
        """

        ledger = self._ledger()
        try:
            record = ledger.lookup(
                actor=actor, kind=kind, operation_key=operation_key
            )
        except write_fence.StoreUnavailable as exc:
            raise patient_write.StoreUnavailable() from exc
        except write_fence.FenceError as exc:
            raise patient_write.WriteUncertain() from exc
        if (
            record is None
            or record.state != write_fence.COMMITTED
            or not record.receipt
        ):
            return "invalid"
        expected = patient_write.ack_token(
            secret,
            self.site,
            actor,
            kind,
            operation_key,
            record.receipt,
        )
        if not hmac.compare_digest(expected, ack_token):
            return "invalid"
        try:
            return ledger.acknowledge_barrier(
                actor=actor,
                kind=kind,
                operation_key=operation_key,
                ack_receipt="ack:" + expected,
            )
        except write_fence.StoreUnavailable as exc:
            raise patient_write.StoreUnavailable() from exc
        except write_fence.FenceError as exc:
            raise patient_write.WriteUncertain() from exc

    def create_unlinked_encounter_draft(self, body):
        """Insert one unlinked draft under Frappe's current user permissions."""
        fields = ("patient", "practitioner", "appointment_type")
        if (
            not isinstance(body, Mapping)
            or set(body) != set(fields)
            or any(not isinstance(body[field], str) or not body[field].strip() for field in fields)
        ):
            self.frappe.throw("Invalid encounter draft", self.frappe.ValidationError)
        doc = self.frappe.new_doc(ENCOUNTER_DOCTYPE)
        for field in fields:
            setattr(doc, field, body[field])
        doc.docstatus = 0
        doc.appointment = ""
        doc.submit_orders_on_save = 0
        for field in _ENCOUNTER_CHILD_FIELDS:
            setattr(doc, field, [])
        doc.insert()
        return {"id": doc.name, "docstatus": doc.docstatus}

    def latch_manual_investigation(self, reason):
        """Durably block the whole deployment pending manual investigation."""

        return self._ledger().latch(reason)

    def latch_operation_uncertain(self, actor, kind, operation_key, reason):
        """Fallback latch: mark the exact operation key ``UNKNOWN`` durably."""

        return self._ledger().latch_operation_uncertain(
            actor=actor,
            kind=kind,
            operation_key=operation_key,
            reason=reason,
        )

    @contextmanager
    def patient_write_fence(self, actor, kind, operation_key, payload_digest):
        """Hold the persistent fence across the native transaction and commit."""

        ledger = self._ledger()
        try:
            with ledger.fence(
                actor=actor,
                kind=kind,
                operation_key=operation_key,
                payload_digest=payload_digest,
            ) as claim:
                yield claim
        except write_fence.OperationLocked as exc:
            raise patient_write.WriteLocked() from exc
        except write_fence.SiteLocked as exc:
            raise patient_write.WriteLocked() from exc
        except write_fence.OperationConflict as exc:
            raise patient_write.WriteConflict() from exc
        except write_fence.StoreUnavailable as exc:
            raise patient_write.StoreUnavailable() from exc
        except write_fence.FenceError as exc:
            raise patient_write.WriteUncertain() from exc

    # -- appointment fence, receipts and acknowledgement -----------------

    def lookup_appointment_receipt(self, actor, kind, operation_key):
        """Return a committed appointment receipt, ``None``, or raise a lock.

        Only the three appointment kinds are accepted; a patient kind is a
        caller error and fails closed as uncertain.
        """

        if kind not in write_fence.APPOINTMENT_OPERATION_KINDS:
            raise patient_write.WriteUncertain()
        ledger = self._ledger()
        try:
            record = ledger.lookup(
                actor=actor, kind=kind, operation_key=operation_key
            )
        except write_fence.StoreUnavailable as exc:
            raise patient_write.StoreUnavailable() from exc
        except write_fence.FenceError as exc:
            raise patient_write.WriteUncertain() from exc
        if record is None:
            return None
        if record.state == write_fence.COMMITTED:
            return record.receipt
        raise patient_write.WriteLocked()

    def list_committed_appointment_receipts(
        self, limit, kind=None, operation_key=None
    ):
        """Read-only bounded enumeration of committed appointment receipts."""

        ledger = self._ledger()
        try:
            return ledger.committed_appointment_receipts(
                limit=limit, kind=kind, operation_key=operation_key
            )
        except write_fence.EnumerationOverflow as exc:
            raise appointment_write.AppointmentBudgetExhausted() from exc
        except write_fence.StoreUnavailable as exc:
            raise patient_write.StoreUnavailable() from exc
        except write_fence.FenceError as exc:
            raise patient_write.WriteUncertain() from exc

    def acknowledge_appointment_write(
        self, secret, actor, kind, operation_key, ack_token
    ):
        """Verify an appointment acknowledgement and resolve the barrier.

        The token must bind this actor, site, appointment kind, operation key and
        the durable receipt already stored for the committed operation. A
        patient kind, a mismatch or a non-committed operation is ``invalid``
        without changing anything.
        """

        if kind not in write_fence.APPOINTMENT_OPERATION_KINDS:
            return "invalid"
        ledger = self._ledger()
        try:
            record = ledger.lookup(
                actor=actor, kind=kind, operation_key=operation_key
            )
        except write_fence.StoreUnavailable as exc:
            raise patient_write.StoreUnavailable() from exc
        except write_fence.FenceError as exc:
            raise patient_write.WriteUncertain() from exc
        if (
            record is None
            or record.state != write_fence.COMMITTED
            or not record.receipt
        ):
            return "invalid"
        expected = appointment_write.ack_token(
            secret,
            self.site,
            actor,
            kind,
            operation_key,
            record.receipt,
        )
        if not hmac.compare_digest(expected, ack_token):
            return "invalid"
        try:
            return ledger.acknowledge_barrier(
                actor=actor,
                kind=kind,
                operation_key=operation_key,
                ack_receipt="ack:" + expected,
            )
        except write_fence.StoreUnavailable as exc:
            raise patient_write.StoreUnavailable() from exc
        except write_fence.FenceError as exc:
            raise patient_write.WriteUncertain() from exc

    @contextmanager
    def appointment_write_fence(
        self, actor, kind, operation_key, payload_digest
    ):
        """Hold the same site-wide fence for one appointment operation."""

        if kind not in write_fence.APPOINTMENT_OPERATION_KINDS:
            raise patient_write.WriteUncertain()
        ledger = self._ledger()
        try:
            with ledger.fence(
                actor=actor,
                kind=kind,
                operation_key=operation_key,
                payload_digest=payload_digest,
            ) as claim:
                yield claim
        except write_fence.OperationLocked as exc:
            raise patient_write.WriteLocked() from exc
        except write_fence.SiteLocked as exc:
            raise patient_write.WriteLocked() from exc
        except write_fence.OperationConflict as exc:
            raise patient_write.WriteConflict() from exc
        except write_fence.StoreUnavailable as exc:
            raise patient_write.StoreUnavailable() from exc
        except write_fence.FenceError as exc:
            raise patient_write.WriteUncertain() from exc

    # -- encounter write path --------------------------------------------

    def native_encounter_boundary_problem(self):
        """Return pinned-boundary drift for the encounter path, or ``None``.

        Tests supply ``frappe.encounter_boundary_snapshot``; production collects
        the pinned versions, the submittable flag, wildcard ``doc_events`` on the
        three written doctypes and the enabled Server Script count. Any failure
        is a non-empty problem so callers fail closed.
        """

        try:
            snapshot = getattr(self.frappe, "encounter_boundary_snapshot", None)
            if snapshot is None:
                snapshot = self._collect_encounter_boundary_snapshot()
            return encounter_contract.boundary_problem(snapshot)
        except Exception:
            return "boundary unreadable"

    def _collect_encounter_boundary_snapshot(self):
        import importlib

        frappe = self.frappe

        def version(module_name, module=None):
            if module is not None:
                return getattr(module, "__version__", None)
            return getattr(importlib.import_module(module_name), "__version__", None)

        meta = frappe.get_meta(ENCOUNTER_DOCTYPE)
        hooks = frappe.get_hooks() or {}
        doc_events = hooks.get("doc_events") or {}
        server_scripts = frappe.get_all(
            "Server Script", filters={"disabled": 0}, limit=1, pluck="name"
        ) or ()
        return {
            "versions": {
                "frappe": version("frappe", frappe),
                "erpnext": version("erpnext"),
                "healthcare": version("healthcare"),
            },
            "encounter_submittable": 1 if meta.get("is_submittable") else 0,
            "enabled_server_scripts": len(server_scripts),
            "doc_events": {
                doctype: tuple(doc_events.get(doctype) or ())
                for doctype in (
                    ENCOUNTER_DOCTYPE,
                    CLINICAL_NOTE_DOCTYPE,
                    VITAL_SIGNS_DOCTYPE,
                )
            },
        }

    def _encounter_meta_fields(self):
        """Resolve the installed field names through the metadata cache.

        Meta fieldnames, not ``get_valid_columns()``: the latter excludes Table
        fields in frappe 16.54.0, and ``Patient Encounter.symptoms``,
        ``diagnosis`` and the three prescription tables are all Table fields.
        The installed ``default_fields`` (``name``, ``owner``, ``creation``,
        ``modified``, ``modified_by``, ``docstatus``, ``idx``) are ordinary
        columns, not ``DocField`` rows, so they are unioned in explicitly with an
        unknown shape; only frappe's own default columns are admitted by name.

        The typed shape ``(fieldtype, options)`` is what the closed-world table
        check needs: a scalar column with a table's name would otherwise pass.
        """

        cached = getattr(self, "_encounter_fields_cache", None)
        if cached is not None:
            return cached
        frappe = self.frappe
        get_meta = getattr(getattr(frappe, "db", None), "get_meta", None)
        if not callable(get_meta):
            get_meta = frappe.get_meta
        fields = {}
        doctypes = set(encounter_contract.REQUIRED_FIELDS) | {VITAL_SIGNS_DOCTYPE}
        for doctype in doctypes:
            meta = get_meta(doctype)
            default_fields = getattr(meta, "default_fields", None) or ()
            installed = {
                field.fieldname: (
                    getattr(field, "fieldtype", None),
                    getattr(field, "options", None),
                )
                for field in meta.fields
            }
            for name in default_fields:
                if isinstance(name, str):
                    installed.setdefault(name, (None, None))
            fields[doctype] = installed
        self._encounter_fields_cache = fields
        return fields

    def _encounter_note_reference_fields(self):
        """The installed Clinical Note reference pair, or ``(None, None)``."""

        return encounter_contract.note_reference_fields(self._encounter_meta_fields())

    def native_encounter_install_problem(self):
        """Preflight the installed DocType/field set; a gap is a refusal."""

        try:
            return encounter_contract.install_problem(self._encounter_meta_fields())
        except Exception:
            return "installed metadata unreadable"

    def _encounter_field(self, doctype, logical, candidates=None):
        return encounter_contract.resolve_field(
            self._encounter_meta_fields(), doctype, logical, candidates
        )

    def native_encounter_can_create(self):
        try:
            return bool(
                self.frappe.has_permission(
                    ENCOUNTER_DOCTYPE,
                    ptype="create",
                    user=self.frappe.session.user,
                )
            )
        except Exception:
            return False

    def native_encounter_can_write(self, native_encounter_id=None):
        try:
            return bool(
                self.frappe.has_permission(
                    ENCOUNTER_DOCTYPE,
                    ptype="write",
                    doc=native_encounter_id,
                    user=self.frappe.session.user,
                )
            )
        except Exception:
            return False

    def native_clinical_note_can_create(self):
        try:
            return bool(
                self.frappe.has_permission(
                    CLINICAL_NOTE_DOCTYPE,
                    ptype="create",
                    user=self.frappe.session.user,
                )
            )
        except Exception:
            return False

    def healthcare_encounter_side_effects_unsafe(self):
        """True when Healthcare Settings would add effects to the cascade.

        The family gate checks exactly the enumerated keys: appointment
        confirmation/reminder messages, the payment popup, free follow-up
        validity (which an encounter submit can trigger) and a default calendar.
        A read failure is unsafe.
        """

        try:
            for field in encounter_contract.ENCOUNTER_UNSAFE_SETTINGS:
                if self.frappe.db.get_single_value("Healthcare Settings", field):
                    return True
            for field in encounter_contract.ENCOUNTER_UNSAFE_SETTING_LINKS:
                if self.frappe.db.get_single_value("Healthcare Settings", field):
                    return True
            return False
        except Exception:
            return True

    def native_submitted_service_request_count(self):
        """Baseline count used to prove the exactly-once cascade delta."""

        try:
            return int(
                self.frappe.db.count(SERVICE_REQUEST_DOCTYPE, {"docstatus": 1})
            )
        except Exception:
            raise patient_write.WriteUncertain() from None

    def native_encounter_cascade_detail(self, native_encounter_id, baseline):
        """Closed-world re-read after submit: statuses plus the SR delta."""

        try:
            doc = self.frappe.get_doc(
                ENCOUNTER_DOCTYPE, native_encounter_id, for_update=True
            )
            appointment_status = None
            appointment = self._text_value(getattr(doc, "appointment", None))
            if appointment:
                appointment_status = self._text_value(
                    self.frappe.db.get_value(
                        APPOINTMENT_DOCTYPE, appointment, "status"
                    )
                )
            submitted = int(
                self.frappe.db.count(SERVICE_REQUEST_DOCTYPE, {"docstatus": 1})
            )
        except Exception:
            raise patient_write.WriteUncertain() from None
        return {
            "docstatus": getattr(doc, "docstatus", None),
            "status": self._text_value(getattr(doc, "status", None)),
            "appointment_status": appointment_status,
            "submitted_service_requests": submitted - baseline,
        }

    def native_encounter_detail(self, native_encounter_id):
        """The success detail fields under the same read authority."""

        if self.native_encounter_can_write(native_encounter_id) is not True:
            return None
        try:
            row = self.frappe.db.get_value(
                ENCOUNTER_DOCTYPE,
                native_encounter_id,
                ["patient", "docstatus", "status", "modified"],
                as_dict=True,
            )
        except Exception:
            return None
        if row is None:
            return None
        get = row.get if hasattr(row, "get") else lambda key, default=None: getattr(
            row, key, default
        )
        return {
            "patient": self._text_value(get("patient")),
            "docstatus": get("docstatus"),
            "status": self._text_value(get("status")) or "Draft",
            "modified": self._text_value(get("modified")),
        }

    def _encounter_note_values(self, native_encounter_id):
        """The newest non-certificate linked note under read authority.

        Deny-only: the role-level ``Clinical Note`` read and the note and type
        fields' permlevels/masks are checked before any note row is queried, and
        the found row's own document read is checked before its content is
        read. The locating query asks for the name only and does not fall back
        if the newest ordinary note fails the document authority check.
        ``note``, ``modified`` and ``clinical_note_type`` are read together
        after that check so type, text and preimage cannot skew;
        a missing, failed or malformed result returns
        ``(None, None, None, None, None)``. No permission is elevated and no
        framework cache is cleared or reimplemented here.
        """

        missing = (None, None, None, None, None)
        reference_doctype_field, reference_name_field = (
            self._encounter_note_reference_fields()
        )
        if not reference_doctype_field or not reference_name_field:
            # An unresolved pair reads no note, so completion stays blocked
            # instead of trusting a note nobody linked.
            return missing
        if self.native_doctype_can_read(CLINICAL_NOTE_DOCTYPE) is not True:
            return missing
        if not _projected_fields_readable(self, CLINICAL_NOTE_DOCTYPE, ("note", "clinical_note_type")):
            return missing
        try:
            notes = self.frappe.get_all(
                CLINICAL_NOTE_DOCTYPE,
                filters={
                    reference_doctype_field: ENCOUNTER_DOCTYPE,
                    reference_name_field: native_encounter_id,
                    "clinical_note_type": ["!=", MEDICAL_CERTIFICATE_NOTE_TYPE],
                },
                fields=["name"],
                order_by="creation desc",
                limit=1,
            ) or ()
        except Exception:
            return missing
        if not notes:
            return missing
        row = notes[0]
        clinical_note = self._text_value(
            row.get("name") if hasattr(row, "get") else None
        )
        if not clinical_note:
            return missing
        if (
            self.native_doctype_can_read(CLINICAL_NOTE_DOCTYPE, clinical_note)
            is not True
        ):
            return missing
        try:
            content = self.frappe.db.get_value(
                CLINICAL_NOTE_DOCTYPE,
                clinical_note,
                ["note", "modified", "clinical_note_type"],
                as_dict=True,
            )
        except Exception:
            return missing
        if not hasattr(content, "get") or not is_ordinary_note_type(content.get("clinical_note_type", ...)):
            return missing
        note = content.get("note")
        persisted_modified = content.get("modified")
        # Keep the persisted ``str()`` representation: the amendment re-reads
        # ``modified`` the same way and compares it byte for byte, so an ISO
        # ``T`` rendering here would refuse a genuine amendment after re-enable.
        clinical_note_modified = self._text_value(
            str(persisted_modified) if persisted_modified else None
        )
        if not clinical_note_modified:
            # The amendment preimage is this ``modified``: a blank one cannot be
            # re-verified, so the note is treated as unreadable.
            return missing
        sections = encounter_contract.parse_note_text(note)
        return (
            clinical_note,
            clinical_note_modified,
            sections["assessment"] or None,
            sections["plan"] or None,
            sections["followup"] or None,
        )

    def _encounter_state_values(self, doc):
        """Build the contract detail from a locked encounter document."""

        native = doc.name
        appointment = self._text_value(getattr(doc, "appointment", None))
        appointment_status = None
        if appointment:
            appointment_status = self._text_value(
                self.frappe.db.get_value(APPOINTMENT_DOCTYPE, appointment, "status")
            )
        complaint_field = self._encounter_field(
            encounter_contract.SYMPTOM_CHILD_DOCTYPE, "complaint"
        )
        complaint = False
        if complaint_field:
            complaint = bool(
                self.frappe.db.count(
                    encounter_contract.SYMPTOM_CHILD_DOCTYPE,
                    {"parent": native, complaint_field: ("!=", "")},
                )
            )
        diagnosis_count = int(
            self.frappe.db.count(
                "Patient Encounter Diagnosis", {"parent": native}
            )
        )
        # The row count, not the codes: a blank drug code is still a medication
        # row the reviewed contract must not rewrite or delete.
        medication_count = int(
            self.frappe.db.count("Drug Prescription", {"parent": native})
        )
        lab_count = int(
            self.frappe.db.count("Lab Prescription", {"parent": native})
        )
        procedure_count = int(
            self.frappe.db.count("Procedure Prescription", {"parent": native})
        )
        drug_code_field = self._encounter_field("Drug Prescription", "drug_code")
        medication_codes = ()
        if drug_code_field:
            medication_codes = tuple(
                self.frappe.get_all(
                    "Drug Prescription",
                    filters={"parent": native},
                    pluck=drug_code_field,
                )
                or ()
            )
        clinical_note, clinical_note_modified, assessment, plan, followup = (
            self._encounter_note_values(native)
        )
        return {
            "patient": self._text_value(getattr(doc, "patient", None)),
            "docstatus": getattr(doc, "docstatus", None),
            "status": self._text_value(getattr(doc, "status", None)),
            "appointment": appointment,
            "appointment_status": appointment_status,
            "modified": self._text_value(getattr(doc, "modified", None)),
            "complaint": complaint,
            "diagnosis_count": diagnosis_count,
            "medication_codes": medication_codes,
            "medication_count": medication_count,
            "lab_count": lab_count,
            "procedure_count": procedure_count,
            "clinical_note": clinical_note,
            "clinical_note_modified": clinical_note_modified,
            "assessment": assessment,
            "plan": plan,
            "followup": followup,
        }

    def lock_encounter_target(self, native_encounter_id, base_modified=None):
        """Lock the encounter row and read the contract decision fields."""

        try:
            doc = self.frappe.get_doc(
                ENCOUNTER_DOCTYPE, native_encounter_id, for_update=True
            )
            values = self._encounter_state_values(doc)
        except Exception:
            raise patient_write.WriteUncertain() from None
        return EncounterLockedState(doc=doc, **values)

    def native_encounter_action_detail(self, native_encounter_id):
        """Read the pre-fence decision fields under native authority."""

        if self.native_encounter_can_write(native_encounter_id) is not True:
            return None
        try:
            doc = self.frappe.get_doc(ENCOUNTER_DOCTYPE, native_encounter_id)
            return self._encounter_state_values(doc)
        except Exception:
            return None

    def _write_encounter_children(self, doc, payload):
        """Replace the reviewed child rows with the normalized payload."""

        fields = payload["fields"]
        complaint_field = self._encounter_field(
            encounter_contract.SYMPTOM_CHILD_DOCTYPE, "complaint"
        )
        if fields.get("complaint") is not None and complaint_field:
            doc.set("symptoms", [])
            doc.append("symptoms", {complaint_field: fields["complaint"]})
        diagnosis_field = self._encounter_field(
            "Patient Encounter Diagnosis", "diagnosis"
        )
        if fields.get("diagnoses") and diagnosis_field:
            doc.set("diagnosis", [])
            for row in fields["diagnoses"]:
                doc.append("diagnosis", {diagnosis_field: row["diagnosis"]})
        drug_code = self._encounter_field("Drug Prescription", "drug_code")
        if fields.get("medications") and drug_code:
            doc.set("drug_prescription", [])
            for row in fields["medications"]:
                values = {drug_code: row["drug_code"]}
                for logical in ("dosage", "period"):
                    installed = self._encounter_field("Drug Prescription", logical)
                    if installed and row.get(logical):
                        values[installed] = row[logical]
                doc.append("drug_prescription", values)
        lab_code = self._encounter_field("Lab Prescription", "lab_test_code")
        if fields.get("lab_tests") and lab_code:
            doc.set("lab_test_prescription", [])
            for row in fields["lab_tests"]:
                doc.append("lab_test_prescription", {lab_code: row["lab_test_code"]})
        procedure = self._encounter_field(
            "Procedure Prescription", "procedure"
        )
        if fields.get("procedures") and procedure:
            doc.set("procedure_prescription", [])
            for row in fields["procedures"]:
                doc.append("procedure_prescription", {procedure: row["procedure"]})

    def _write_encounter_vitals(self, native_encounter_id, patient, vitals):
        if not vitals:
            return
        values = {"patient": patient}
        for logical, raw in vitals.items():
            installed = self._encounter_field(VITAL_SIGNS_DOCTYPE, logical)
            if installed:
                values[installed] = raw
        try:
            doc = self.frappe.new_doc(VITAL_SIGNS_DOCTYPE)
            for key, value in values.items():
                setattr(doc, key, value)
            doc.insert()
        except Exception:
            raise patient_write.WriteUncertain() from None

    def _write_encounter_note(self, native_encounter_id, patient, note):
        text = encounter_contract.build_note_text(note)
        if not text:
            return
        reference_doctype_field, reference_name_field = (
            self._encounter_note_reference_fields()
        )
        if not reference_doctype_field or not reference_name_field:
            raise patient_write.WriteUncertain()
        practitioner = self.setting(config.ENCOUNTER_PRACTITIONER_KEY)
        try:
            doc = self.frappe.new_doc(CLINICAL_NOTE_DOCTYPE)
            doc.patient = patient
            doc.practitioner = practitioner
            doc.note = text
            setattr(doc, reference_doctype_field, ENCOUNTER_DOCTYPE)
            setattr(doc, reference_name_field, native_encounter_id)
            self._insert_ordinary_clinical_note(doc)
        except Exception:
            raise patient_write.WriteUncertain() from None

    def native_appointment_encounter_type(self, native_appointment_id):
        """The linked booking's ``appointment_type``, or ``None``.

        ``Patient Encounter.appointment_type`` is installed required and is never
        a client value, so the create decision needs the booking's own type before
        the fence. The read reuses the cancel path's document and field-level
        checks so an unreadable or masked column fails closed.
        """

        detail = self.native_appointment_view(native_appointment_id)
        if detail is None:
            return None
        try:
            meta = self.frappe.get_meta(APPOINTMENT_DOCTYPE)
            if not self._fields_readable(
                meta, APPOINTMENT_ENCOUNTER_FIELDS
            ):
                return None
            value = self._text_value(
                self.frappe.db.get_value(
                    APPOINTMENT_DOCTYPE, native_appointment_id, "appointment_type"
                )
            )
        except Exception:
            return None
        if not isinstance(value, str) or not value.strip():
            return None
        return value.strip()

    def lock_linked_appointment(self, native_appointment_id):
        """Lock the linked booking and return its decision values, or ``None``.

        The fence serialises this contract's own operations only: another native
        writer can edit the booking at any moment, and a plain ``get_value`` is
        not a stable read. ``FOR UPDATE`` holds the row to the end of the
        transaction, so the patient, status and appointment_type returned here
        are the committed values for every decision after this call.

        No snapshot restart happens here on purpose: the fence body already ran
        ``reset_native_read_snapshot()``, and a second rollback would drop row
        locks taken after it. ``None`` covers a missing, denied, restricted or
        unreadable row, so the caller refuses *before* dispatch — an exception
        after dispatch would leave the operation uncertain and latch the site.
        """

        return self._lock_linked_appointment(native_appointment_id, "write")

    def lock_linked_appointment_for_read(self, native_appointment_id):
        """Lock the linked booking for a caller that holds read authority only.

        The completion cascade reads the booking's committed status and never
        writes the booking, so it must not require ``Patient Appointment``
        ``write``: that right was never part of this contract. The row lock, the
        readable-field check and the refusal on a denied read are the same.
        """

        return self._lock_linked_appointment(native_appointment_id, "read")

    def _lock_linked_appointment(self, native_appointment_id, ptype):
        try:
            frappe = self.frappe
            user = frappe.session.user
            doc = frappe.get_doc(
                APPOINTMENT_DOCTYPE, native_appointment_id, for_update=True
            )
            if doc is None:
                return None
            if not frappe.has_permission(
                APPOINTMENT_DOCTYPE,
                ptype=ptype,
                doc=native_appointment_id,
                user=user,
            ):
                return None
            meta = frappe.get_meta(APPOINTMENT_DOCTYPE)
            if not self._fields_readable(meta, APPOINTMENT_ENCOUNTER_FIELDS):
                return None
            values = {
                field: self._text_value(getattr(doc, field, None))
                for field in APPOINTMENT_ENCOUNTER_FIELDS
            }
        except Exception:
            return None
        return values

    def create_native_encounter_draft(self, payload):
        """Insert the draft encounter (docstatus 0) and its separate documents."""

        patient = payload["_native_patient_id"]
        appointment = payload["_native_appointment_id"]
        appointment_type_field = self._encounter_field(
            ENCOUNTER_DOCTYPE, "appointment_type"
        )
        try:
            doc = self.frappe.new_doc(ENCOUNTER_DOCTYPE)
            doc.patient = patient
            doc.practitioner = self.setting(config.ENCOUNTER_PRACTITIONER_KEY)
            doc.company = self.setting(config.ENCOUNTER_COMPANY_KEY)
            doc.appointment = appointment
            if appointment_type_field:
                # Installed required and derived from the linked booking, which
                # the endpoint already refused to create without.
                setattr(
                    doc,
                    appointment_type_field,
                    payload.get("_appointment_type"),
                )
            doc.encounter_date = self.frappe.utils.nowdate()
            doc.encounter_time = self.frappe.utils.nowtime()
            self._write_encounter_children(doc, payload)
            doc.insert()
        except patient_write.WriteUncertain:
            raise
        except Exception:
            raise patient_write.WriteUncertain() from None
        self._write_encounter_vitals(doc.name, patient, payload["fields"]["vitals"])
        self._write_encounter_note(doc.name, patient, payload["fields"]["note"])
        return doc.name

    def save_native_encounter_draft(self, state, payload):
        """Update the locked draft, its child rows and its separate documents."""

        doc = state.doc
        if getattr(doc, "docstatus", None) != encounter_contract.DRAFT_DOCSTATUS:
            raise encounter_write.EncounterTargetNotEligible()
        try:
            self._write_encounter_children(doc, payload)
            doc.save()
        except encounter_write.EncounterTargetNotEligible:
            raise
        except Exception:
            raise patient_write.WriteUncertain() from None
        self._write_encounter_vitals(
            doc.name, state.patient, payload["fields"]["vitals"]
        )
        self._write_encounter_note(
            doc.name, state.patient, payload["fields"]["note"]
        )
        return doc.name

    def submit_native_encounter(self, state):
        """Submit the locked draft through the native controller."""

        if getattr(state.doc, "docstatus", None) != encounter_contract.DRAFT_DOCSTATUS:
            raise encounter_write.EncounterTargetNotEligible()
        try:
            state.doc.submit()
        except encounter_write.EncounterTargetNotEligible:
            raise
        except Exception:
            raise patient_write.WriteUncertain() from None

    def create_native_clinical_note_addendum(self, state, note_text, actor):
        """Insert a NEW Clinical Note addendum; the original stays untouched."""

        if not isinstance(state.clinical_note, str) or not state.clinical_note:
            raise encounter_write.EncounterTargetNotEligible()
        reference_doctype_field, reference_name_field = (
            self._encounter_note_reference_fields()
        )
        if not reference_doctype_field or not reference_name_field:
            raise patient_write.WriteUncertain()
        try:
            doc = self.frappe.new_doc(CLINICAL_NOTE_DOCTYPE)
            doc.patient = state.patient
            doc.practitioner = self.setting(config.ENCOUNTER_PRACTITIONER_KEY)
            doc.note = note_text
            setattr(doc, reference_doctype_field, ENCOUNTER_DOCTYPE)
            setattr(doc, reference_name_field, state.doc.name)
            self._insert_ordinary_clinical_note(doc)
        except encounter_write.EncounterTargetNotEligible:
            raise
        except Exception:
            raise patient_write.WriteUncertain() from None
        return doc.name

    def native_encounter_amend_facts(
        self,
        native_encounter_id,
        addendum_id,
        expected_note,
        original_note,
        original_note_modified,
    ):
        """Re-read the addendum and the untouched original after the insert."""

        try:
            addendum_note = self.frappe.db.get_value(
                CLINICAL_NOTE_DOCTYPE, addendum_id, "note"
            )
            encounter_modified = self.frappe.db.get_value(
                ENCOUNTER_DOCTYPE, native_encounter_id, "modified"
            )
            clinical_note_modified = self.frappe.db.get_value(
                CLINICAL_NOTE_DOCTYPE, original_note, "modified"
            )
        except Exception:
            raise patient_write.WriteUncertain() from None
        return {
            "addendum_created": addendum_id is not None,
            "addendum_note": self._text_value(addendum_note),
            "encounter_modified": self._text_value(encounter_modified),
            "clinical_note_modified": self._text_value(
                str(clinical_note_modified) if clinical_note_modified else None
            ),
            "original_note_modified": self._text_value(
                str(original_note_modified) if original_note_modified else None
            ),
        }

    # -- encounter fence, receipts and acknowledgement -------------------

    def lookup_encounter_receipt(self, actor, kind, operation_key):
        if kind not in write_fence.ENCOUNTER_OPERATION_KINDS:
            raise patient_write.WriteUncertain()
        ledger = self._ledger()
        try:
            record = ledger.lookup(actor=actor, kind=kind, operation_key=operation_key)
        except write_fence.StoreUnavailable as exc:
            raise patient_write.StoreUnavailable() from exc
        except write_fence.FenceError as exc:
            raise patient_write.WriteUncertain() from exc
        if record is None:
            return None
        if record.state == write_fence.COMMITTED:
            return record.receipt
        raise patient_write.WriteLocked()

    def lookup_encounter_operation(self, actor, kind, operation_key):
        """Read the latest durable record for one encounter operation.

        Strictly read-only: no claim, no dispatch, no latch, no unlock and no
        retry. The raw state is returned so the caller can refuse a non-terminal
        operation itself instead of turning it into a lock response.
        """

        if kind not in write_fence.ENCOUNTER_OPERATION_KINDS:
            raise patient_write.WriteUncertain()
        ledger = self._ledger()
        try:
            return ledger.lookup(
                actor=actor, kind=kind, operation_key=operation_key
            )
        except write_fence.StoreUnavailable as exc:
            raise patient_write.StoreUnavailable() from exc
        except write_fence.FenceError as exc:
            raise patient_write.WriteUncertain() from exc

    def list_committed_encounter_receipts(
        self, limit, kind=None, operation_key=None
    ):
        ledger = self._ledger()
        try:
            return ledger.committed_encounter_receipts(
                limit=limit, kind=kind, operation_key=operation_key
            )
        except write_fence.EnumerationOverflow as exc:
            raise encounter_write.EncounterBudgetExhausted() from exc
        except write_fence.StoreUnavailable as exc:
            raise patient_write.StoreUnavailable() from exc
        except write_fence.FenceError as exc:
            raise patient_write.WriteUncertain() from exc

    def acknowledge_encounter_write(
        self, secret, actor, kind, operation_key, ack_token
    ):
        if kind not in write_fence.ENCOUNTER_OPERATION_KINDS:
            return "invalid"
        ledger = self._ledger()
        try:
            record = ledger.lookup(actor=actor, kind=kind, operation_key=operation_key)
        except write_fence.StoreUnavailable as exc:
            raise patient_write.StoreUnavailable() from exc
        except write_fence.FenceError as exc:
            raise patient_write.WriteUncertain() from exc
        if (
            record is None
            or record.state != write_fence.COMMITTED
            or not record.receipt
        ):
            return "invalid"
        expected = encounter_write.ack_token(
            secret, self.site, actor, kind, operation_key, record.receipt
        )
        if not hmac.compare_digest(expected, ack_token):
            return "invalid"
        try:
            return ledger.acknowledge_barrier(
                actor=actor,
                kind=kind,
                operation_key=operation_key,
                ack_receipt="ack:" + expected,
            )
        except write_fence.StoreUnavailable as exc:
            raise patient_write.StoreUnavailable() from exc
        except write_fence.FenceError as exc:
            raise patient_write.WriteUncertain() from exc

    @contextmanager
    def encounter_write_lease(self, actor, kind, operation_key, payload_digest):
        """Hold the encounter fence lock; the caller decides when to dispatch.

        Nothing is appended until ``dispatch`` is called, so authorization,
        configuration and target eligibility can be refreshed under the held
        lock and refused without burning the key or latching the site.
        """

        if kind not in write_fence.ENCOUNTER_OPERATION_KINDS:
            raise patient_write.WriteUncertain()
        ledger = self._ledger()
        try:
            with ledger.lease(
                actor=actor,
                kind=kind,
                operation_key=operation_key,
                payload_digest=payload_digest,
            ) as lease:
                yield EncounterWriteLease(lease)
        except write_fence.OperationLocked as exc:
            raise patient_write.WriteLocked() from exc
        except write_fence.SiteLocked as exc:
            raise patient_write.WriteLocked() from exc
        except write_fence.OperationConflict as exc:
            raise patient_write.WriteConflict() from exc
        except write_fence.StoreUnavailable as exc:
            raise patient_write.StoreUnavailable() from exc
        except write_fence.FenceError as exc:
            raise patient_write.WriteUncertain() from exc

    def receipt_native_encounter_id(self, receipt):
        """Decode the just-committed receipt back to the native encounter id."""

        return encounter_write.decode_receipt(receipt).native_encounter_id

    # -- procedure write path --------------------------------------------

    def native_procedure_boundary_problem(self):
        """Return pinned-boundary drift for the procedure path, or ``None``.

        Tests supply ``frappe.procedure_boundary_snapshot``; production collects
        the pinned versions, the sha256 of the installed file that defines the
        driven method, the method name and callability, both submittable flags,
        the wildcard/class overrides on the path and the enabled Server Script
        count. Any failure is a non-empty problem so callers fail closed.
        """

        try:
            snapshot = getattr(self.frappe, "procedure_boundary_snapshot", None)
            if snapshot is None:
                snapshot = self._collect_procedure_boundary_snapshot()
            return procedure_contract.boundary_problem(snapshot)
        except Exception:
            return "boundary unreadable"

    def _collect_procedure_boundary_snapshot(self):
        import hashlib
        import importlib

        frappe = self.frappe

        def version(module_name, module=None):
            if module is not None:
                return getattr(module, "__version__", None)
            return getattr(importlib.import_module(module_name), "__version__", None)

        path = frappe.get_app_path(
            "healthcare", *procedure_contract.PROCEDURE_SOURCE_PATH
        )
        with open(path, "rb") as handle:
            source_sha = hashlib.sha256(handle.read()).hexdigest()
        request_path = frappe.get_app_path(
            "healthcare", *procedure_contract.SERVICE_REQUEST_SOURCE_PATH
        )
        with open(request_path, "rb") as handle:
            request_sha = hashlib.sha256(handle.read()).hexdigest()

        controller = frappe.get_doc(
            {"doctype": procedure_contract.PROCEDURE_DOCTYPE}
        )
        method = getattr(controller, procedure_contract.COMPLETE_METHOD, None)

        hooks = frappe.get_hooks() or {}
        doc_events = hooks.get("doc_events") or {}
        wildcard = doc_events.get("*") or {}
        overrides = hooks.get("override_doctype_class") or {}
        extends = hooks.get("extend_doctype_class") or {}
        server_scripts = frappe.get_all(
            "Server Script", filters={"disabled": 0}, limit=1, pluck="name"
        ) or ()
        return {
            "versions": {
                "frappe": version("frappe", frappe),
                "erpnext": version("erpnext"),
                "healthcare": version("healthcare"),
            },
            "source_sha256": {
                "clinical_procedure": source_sha,
                "service_request": request_sha,
            },
            "complete_method": procedure_contract.COMPLETE_METHOD,
            "complete_callable": 1 if callable(method) else 0,
            "procedure_submittable": (
                1
                if frappe.get_meta(procedure_contract.PROCEDURE_DOCTYPE).get(
                    "is_submittable"
                )
                else 0
            ),
            "stock_entry_submittable": (
                1
                if frappe.get_meta(procedure_contract.STOCK_ENTRY_DOCTYPE).get(
                    "is_submittable"
                )
                else 0
            ),
            "enabled_server_scripts": len(server_scripts),
            "doc_events": {
                doctype: {
                    event: tuple(handlers or ())
                    for event, handlers in (
                        doc_events.get(doctype) or {}
                    ).items()
                }
                for doctype in (
                    procedure_contract.PROCEDURE_DOCTYPE,
                    procedure_contract.STOCK_ENTRY_DOCTYPE,
                )
            },
            "wildcard_doc_events": {
                event: tuple(wildcard.get(event) or ())
                for event in procedure_contract.REVIEWED_WILDCARD_EVENTS
            },
            "scheduler_procedure_jobs": tuple(
                path
                for handlers in (hooks.get("scheduler_events") or {}).values()
                for path in (handlers or ())
                if procedure_contract.SCHEDULER_PROCEDURE_TOKEN in str(path)
            ),
            "class_overrides": {
                procedure_contract.PROCEDURE_DOCTYPE: tuple(
                    overrides.get(procedure_contract.PROCEDURE_DOCTYPE) or ()
                )
                + tuple(extends.get(procedure_contract.PROCEDURE_DOCTYPE) or ())
            },
        }

    def _procedure_meta_fields(self):
        """Resolve the installed field names through the metadata cache.

        Meta fieldnames, not ``get_valid_columns()``: the latter excludes Table
        fields in frappe 16.54.0, and ``Clinical Procedure.items`` is one.

        The installed ``default_fields`` (``name``, ``owner``, ``creation``,
        ``modified``, ``modified_by``, ``docstatus``, ``idx``) are ordinary
        columns, not ``DocField`` rows, so they are unioned in explicitly:
        ``Stock Entry.docstatus`` lives only there and the submittability check
        requires it. The closed-world check stays strict for every other field —
        only frappe's own default columns are admitted by name.
        """

        cached = getattr(self, "_procedure_fields_cache", None)
        if cached is not None:
            return cached
        frappe = self.frappe
        get_meta = getattr(getattr(frappe, "db", None), "get_meta", None)
        if not callable(get_meta):
            get_meta = frappe.get_meta
        fields = {}
        for doctype in procedure_contract.REQUIRED_FIELDS:
            meta = get_meta(doctype)
            default_fields = getattr(meta, "default_fields", None) or ()
            fields[doctype] = {
                field.fieldname for field in meta.fields
            } | {
                name for name in default_fields if isinstance(name, str)
            }
        self._procedure_fields_cache = fields
        return fields

    def native_procedure_install_problem(self):
        """Preflight the installed DocType/field set; a gap is a refusal."""

        try:
            return procedure_contract.install_problem(
                self._procedure_meta_fields()
            )
        except Exception:
            return "installed metadata unreadable"

    def _procedure_field(self, doctype, logical, candidates=None):
        return procedure_contract.resolve_field(
            self._procedure_meta_fields(), doctype, logical, candidates
        )

    def native_procedure_can_write(self, native_procedure_id=None):
        try:
            return bool(
                self.frappe.has_permission(
                    procedure_contract.PROCEDURE_DOCTYPE,
                    ptype="write",
                    doc=native_procedure_id,
                    user=self.frappe.session.user,
                )
            )
        except Exception:
            return False

    def native_procedure_can_read(self, native_procedure_id):
        """The current user's own document-level Clinical Procedure read authority."""

        try:
            return bool(
                self.frappe.has_permission(
                    procedure_contract.PROCEDURE_DOCTYPE,
                    ptype="read",
                    doc=native_procedure_id,
                    user=self.frappe.session.user,
                )
            )
        except Exception:
            return False

    def native_procedure_read_detail(self, native_procedure_id):
        """The committed procedure status under the current user's read authority.

        The converted lane reads its own result back after the one commit. This
        is the same three-field, field-level-checked read as
        :meth:`native_procedure_view`: a denied document, a restricted or masked
        ``status`` and a malformed row all return ``None``, so the caller
        reports an uncertain outcome rather than publishing an unmasked status.
        """

        return self.native_procedure_view(native_procedure_id)

    def _procedure_field_readable(self, fieldname):
        """True when one Clinical Procedure DocField is readable and unmasked.

        ``status`` and the ``service_request`` filter are DocFields that carry a
        permlevel and can be masked. A missing, restricted or masked field is
        refused before any value is fetched or any query is built.
        """

        meta = self.frappe.get_meta(procedure_contract.PROCEDURE_DOCTYPE)
        accessible_permlevels = meta.get_permlevel_access(
            "read", user=self.frappe.session.user
        )
        field_definition = meta.get_field(fieldname)
        if (
            field_definition is None
            or field_definition.permlevel not in accessible_permlevels
        ):
            return False
        masked_fields = meta.get_masked_fields() or ()
        return not any(
            getattr(masked, "fieldname", None) == fieldname
            for masked in masked_fields
        )

    def native_procedure_view(self, native_procedure_id):
        """Three-field procedure read under document and field-level rights.

        The document read permission is checked first. ``status`` must then
        exist at a readable permlevel and must not be masked for the current
        user; ``name`` and ``docstatus`` are standard columns without a
        permlevel or mask entry and are read only after that check. No linked
        identifier (patient, practitioner, template, Service Request) is read
        here. ``None`` covers a denied document, a restricted or masked status,
        a malformed row and any adapter failure.
        """

        if (
            not isinstance(native_procedure_id, str)
            or not native_procedure_id.strip()
        ):
            return None
        try:
            frappe = self.frappe
            user = frappe.session.user
            if not frappe.has_permission(
                procedure_contract.PROCEDURE_DOCTYPE,
                ptype="read",
                doc=native_procedure_id,
                user=user,
            ):
                return None
            if not self._procedure_field_readable(PROCEDURE_STATUS_FIELD):
                return None
            row = frappe.db.get_value(
                procedure_contract.PROCEDURE_DOCTYPE,
                native_procedure_id,
                [PROCEDURE_STANDARD_NAME_FIELD, PROCEDURE_STATUS_FIELD, "docstatus"],
                as_dict=True,
            )
        except Exception:
            return None
        if row is None:
            return None
        get = (
            row.get
            if hasattr(row, "get")
            else (lambda key, default=None: default)
        )
        name = self._text_value(get(PROCEDURE_STANDARD_NAME_FIELD))
        status = self._text_value(get(PROCEDURE_STATUS_FIELD))
        docstatus = get("docstatus")
        if not name or not status:
            return None
        if (
            not isinstance(docstatus, int)
            or isinstance(docstatus, bool)
            or docstatus not in PROCEDURE_DOCSTATUS_VALUES
        ):
            return None
        return {
            "procedure_id": name,
            "status": status,
            "docstatus": docstatus,
        }

    def native_procedures_for_service_request(self, service_request, limit):
        """Bounded, permission-aware procedure names linked to one request.

        ``frappe.get_list`` applies the framework's own permission filtering and
        permission-query conditions for the session user; ``get_all`` and raw
        SQL are deliberately never used on this discovery path. The installed
        filter column must exist and pass the current user's own field-level read
        and mask check before the query is built. One row beyond the bound is
        requested, so an over-full page is reported as ``None`` rather than
        silently truncated. The caller still applies the document and field-level
        checks per record.
        """

        if (
            not isinstance(limit, int)
            or isinstance(limit, bool)
            or limit < 1
            or limit > 1000
        ):
            return None
        try:
            filter_field = self._procedure_field(
                procedure_contract.PROCEDURE_DOCTYPE, "service_request"
            )
            if not filter_field:
                return None
            # The filter column is itself a DocField that can carry a permlevel
            # or a mask, so the same field-level read check runs before the
            # query is built. A restricted filter is refused, never dropped.
            if not self._procedure_field_readable(filter_field):
                return None
            rows = self.frappe.get_list(
                procedure_contract.PROCEDURE_DOCTYPE,
                filters={filter_field: service_request},
                fields=[PROCEDURE_STANDARD_NAME_FIELD],
                order_by="modified desc, name asc",
                limit_page_length=limit + 1,
            )
        except Exception:
            return None
        if not isinstance(rows, (list, tuple)):
            return None
        if len(rows) > limit:
            return None
        names = []
        for row in rows:
            name = (
                row.get(PROCEDURE_STANDARD_NAME_FIELD)
                if hasattr(row, "get")
                else getattr(row, PROCEDURE_STANDARD_NAME_FIELD, None)
            )
            if not isinstance(name, str) or not name.strip():
                return None
            names.append(name.strip())
        return names

    def native_procedure_can_create(self):
        """The acting user's native Clinical Procedure create + submit authority."""

        for ptype in ("create", "submit"):
            try:
                if not self.frappe.has_permission(
                    procedure_contract.PROCEDURE_DOCTYPE,
                    ptype=ptype,
                    user=self.frappe.session.user,
                ):
                    return False
            except Exception:
                return False
        return True

    # -- procedure creation from a submitted Service Request ---------------

    def _service_request_state(self, doc):
        """Build the creation decisions from one Service Request document."""

        native = self._text_value(doc.name)
        template_dn = self._text_value(getattr(doc, "template_dn", None))
        consume_stock = False
        if template_dn:
            try:
                consume_stock = bool(
                    self.frappe.db.get_value(
                        procedure_contract.PROCEDURE_TEMPLATE_DOCTYPE,
                        template_dn,
                        "consume_stock",
                    )
                )
            except Exception:
                raise patient_write.WriteUncertain() from None
        try:
            procedure_exists = bool(
                self.frappe.db.exists(
                    procedure_contract.PROCEDURE_DOCTYPE,
                    {"service_request": native},
                )
            )
        except Exception:
            raise patient_write.WriteUncertain() from None
        return ServiceRequestLockedState(
            doc=doc,
            exists=True,
            docstatus=getattr(doc, "docstatus", None),
            template_dt=self._text_value(getattr(doc, "template_dt", None)),
            template_dn=template_dn,
            patient=self._text_value(getattr(doc, "patient", None)),
            procedure_template=(
                template_dn
                if self._text_value(getattr(doc, "template_dt", None))
                == procedure_contract.PROCEDURE_TEMPLATE_DOCTYPE
                else None
            ),
            procedure_exists=procedure_exists,
            consume_stock=consume_stock,
        )

    def native_service_request_target(self, service_request):
        """Read the pre-fence creation decisions under native read authority.

        ``None`` means the request is unreadable or the caller may not read it;
        the endpoint denies. An absent row is reported as absent so the refusal
        can be a designed one.
        """

        try:
            if not self.frappe.db.exists(
                procedure_contract.SERVICE_REQUEST_DOCTYPE, service_request
            ):
                return {
                    "exists": False,
                    "docstatus": None,
                    "template_dt": None,
                    "template_dn": None,
                    "patient": None,
                    "procedure_template": None,
                    "procedure_exists": False,
                    "consume_stock": False,
                }
        except Exception:
            return None
        try:
            allowed = self.frappe.has_permission(
                procedure_contract.SERVICE_REQUEST_DOCTYPE,
                ptype="read",
                doc=service_request,
                user=self.frappe.session.user,
            )
        except Exception:
            return None
        if allowed is not True:
            return None
        try:
            doc = self.frappe.get_doc(
                procedure_contract.SERVICE_REQUEST_DOCTYPE, service_request
            )
            return self._service_request_state(doc).as_dict()
        except patient_write.WriteUncertain:
            return None
        except Exception:
            return None

    def lock_service_request_target(self, service_request):
        """Lock the Service Request row and re-read the creation decisions."""

        try:
            doc = self.frappe.get_doc(
                procedure_contract.SERVICE_REQUEST_DOCTYPE,
                service_request,
                for_update=True,
            )
            return self._service_request_state(doc)
        except patient_write.WriteUncertain:
            raise
        except Exception:
            raise patient_write.WriteUncertain() from None

    def create_native_procedure(self, state):
        """Insert and submit the Clinical Procedure for the locked request.

        The field mapping is the pinned ``make_clinical_procedure`` mapping; the
        body carries no client value. Submitting here is what gives completion
        its legal target (``docstatus`` 1, status ``Pending``), and the row is
        linked back to the Service Request it came from.
        """

        values = {}
        for source, target in procedure_contract.CREATE_FIELD_MAP:
            value = getattr(state.doc, source, None)
            if value not in (None, ""):
                values[target] = value
        try:
            doc = self.frappe.get_doc(
                {
                    "doctype": procedure_contract.PROCEDURE_DOCTYPE,
                    "patient": state.patient,
                    "procedure_template": state.template_dn,
                    "service_request": self._text_value(state.doc.name),
                    "company": self._text_value(
                        getattr(state.doc, "company", None)
                    ),
                    "invoiced": (
                        1
                        if self._text_value(
                            getattr(state.doc, "billing_status", None)
                        )
                        == "Invoiced"
                        else 0
                    ),
                    "consume_stock": 1 if state.consume_stock else 0,
                    **values,
                }
            )
            doc.insert()
            doc.submit()
            return self._text_value(doc.name)
        except Exception:
            raise patient_write.WriteUncertain() from None

    def native_procedure_create_facts(self, native_procedure_id):
        """Closed-world re-read after one Clinical Procedure creation."""

        try:
            row = self.frappe.db.get_value(
                procedure_contract.PROCEDURE_DOCTYPE,
                native_procedure_id,
                [
                    "name",
                    "patient",
                    "procedure_template",
                    "service_request",
                    "docstatus",
                    "status",
                ],
                as_dict=True,
            )
        except Exception:
            raise patient_write.WriteUncertain() from None
        if row is None:
            raise patient_write.WriteUncertain()
        get = (
            row.get
            if hasattr(row, "get")
            else (lambda key, default=None: default)
        )
        return {
            "name": self._text_value(get("name")),
            "patient": self._text_value(get("patient")),
            "procedure_template": self._text_value(
                get("procedure_template")
            ),
            "service_request": self._text_value(get("service_request")),
            "docstatus": get("docstatus"),
            "status": self._text_value(get("status")),
        }

    def native_procedure_from_create_receipt(self, actor, operation_key):
        """Resolve the procedure a committed creation receipt names, or ``None``."""

        receipt = self.lookup_procedure_receipt(
            actor,
            procedure_contract.PROCEDURE_CREATE_KIND,
            operation_key,
        )
        if receipt is None:
            return None
        created = procedure_write.decode_receipt(receipt)
        if created.kind != procedure_contract.PROCEDURE_CREATE_KIND:
            return None
        return self._text_value(created.native_procedure_id) or None

    def native_procedure_action_detail(self, native_procedure_id):
        """Read the pre-fence decision fields under native authority."""

        if self.native_procedure_can_write(native_procedure_id) is not True:
            return None
        try:
            doc = self.frappe.get_doc(
                procedure_contract.PROCEDURE_DOCTYPE, native_procedure_id
            )
            return self._procedure_state_values(doc)
        except Exception:
            return None

    def _procedure_rows(self, native_procedure_id, warehouse):
        """Per-row batch and stock facts read from the site's own masters."""

        item_doctype = procedure_contract.ITEM_DOCTYPE
        batch_field = self._procedure_field(item_doctype, "batch_no")
        fields = ["item_code", "qty", "uom"]
        if batch_field and batch_field not in fields:
            fields.append(batch_field)
        rows = self.frappe.get_all(
            item_doctype,
            filters={
                "parent": native_procedure_id,
                "parenttype": procedure_contract.PROCEDURE_DOCTYPE,
            },
            fields=fields,
            order_by="idx asc",
            limit=procedure_contract.MAX_ROWS + 1,
        ) or ()
        details = []
        for row in rows:
            get = (
                row.get
                if hasattr(row, "get")
                else (lambda key, default=None: default)
            )
            batch_no = self._text_value(get(batch_field)) if batch_field else None
            batch_item = batch_qty = batch_expiry = None
            if batch_no:
                batch = self.frappe.db.get_value(
                    "Batch",
                    batch_no,
                    ["item", "batch_qty", "expiry_date"],
                    as_dict=True,
                )
                if batch is not None:
                    batch_get = (
                        batch.get
                        if hasattr(batch, "get")
                        else (lambda key, default=None: default)
                    )
                    batch_item = self._text_value(batch_get("item"))
                    batch_qty = batch_get("batch_qty")
                    batch_expiry = self._text_value(batch_get("expiry_date"))
            available = None
            if warehouse:
                available = self.frappe.db.get_value(
                    "Bin",
                    {"item_code": get("item_code"), "warehouse": warehouse},
                    "actual_qty",
                )
            details.append(
                {
                    "item_code": self._text_value(get("item_code")),
                    "qty": get("qty"),
                    "uom": self._text_value(get("uom")),
                    "batch_no": batch_no,
                    "batch_item": batch_item,
                    "batch_qty": batch_qty,
                    "batch_expiry": batch_expiry,
                    "available_qty": available,
                }
            )
        return details

    def _procedure_state_values(self, doc):
        """Build the contract detail from a locked procedure document."""

        native = doc.name
        warehouse = self._text_value(getattr(doc, "warehouse", None))
        try:
            allow_negative = bool(
                self.frappe.db.get_single_value(
                    "Stock Settings", "allow_negative_stock"
                )
            )
        except Exception:
            allow_negative = False
        rows = self._procedure_rows(native, warehouse)
        patient = self._text_value(getattr(doc, "patient", None))
        customer = None
        if patient:
            customer = self._text_value(
                self.frappe.db.get_value("Patient", patient, "customer")
            )
        template = self._text_value(getattr(doc, "procedure_template", None))
        post_op_checklist = None
        if template:
            post_op_checklist = self._text_value(
                self.frappe.db.get_value(
                    procedure_contract.PROCEDURE_TEMPLATE_DOCTYPE,
                    template,
                    "post_op_nursing_checklist_template",
                )
            )
        return {
            "patient": patient,
            "docstatus": getattr(doc, "docstatus", None),
            "status": self._text_value(getattr(doc, "status", None)),
            "consume_stock": bool(getattr(doc, "consume_stock", 0)),
            "warehouse": warehouse,
            "company": self._text_value(getattr(doc, "company", None)),
            "price_list": self._text_value(getattr(doc, "price_list", None)),
            "customer": customer,
            "procedure_template": template,
            "post_op_checklist": post_op_checklist,
            "service_request": self._text_value(
                getattr(doc, "service_request", None)
            ),
            "appointment": self._text_value(getattr(doc, "appointment", None)),
            "modified": self._text_value(getattr(doc, "modified", None)),
            "items": tuple(rows),
            "allow_negative_stock": allow_negative,
            "today": self.site_today(),
        }

    def lock_procedure_target(self, native_procedure_id):
        """Lock the procedure row and read the contract decision fields.

        The native transaction snapshot is restarted first (no native write has
        happened yet) and the current user's own native write authority is
        re-checked under the lock, so a permission change between the request
        checks and the lock is a definite refusal rather than a write.
        """

        try:
            frappe = self.frappe
            permission_error = frappe.PermissionError
        except Exception:
            raise patient_write.WriteUncertain() from None
        try:
            frappe.db.rollback()
            doc = frappe.get_doc(
                procedure_contract.PROCEDURE_DOCTYPE,
                native_procedure_id,
                for_update=True,
            )
            if not frappe.has_permission(
                procedure_contract.PROCEDURE_DOCTYPE,
                ptype="write",
                doc=native_procedure_id,
                user=frappe.session.user,
            ):
                raise permission_error(DENIAL_MESSAGE)
            values = self._procedure_state_values(doc)
        except permission_error:
            raise
        except Exception:
            raise patient_write.WriteUncertain() from None
        return ProcedureLockedState(doc=doc, **values)

    def native_stock_ledger_baseline(self, items, warehouse):
        """Pre-fence Stock Ledger Entry and Bin baselines for the delta re-read."""

        try:
            bins = {}
            for item in items or ():
                code = item.get("item_code") if hasattr(item, "get") else None
                if not code:
                    continue
                bins[code] = self.frappe.db.get_value(
                    "Bin",
                    {"item_code": code, "warehouse": warehouse},
                    "actual_qty",
                )
            return {
                "stock_ledger_rows": int(
                    self.frappe.db.count(
                        "Stock Ledger Entry",
                        {"voucher_type": procedure_contract.STOCK_ENTRY_DOCTYPE},
                    )
                ),
                "gl_rows": int(
                    self.frappe.db.count(
                        "GL Entry",
                        {"voucher_type": procedure_contract.STOCK_ENTRY_DOCTYPE},
                    )
                ),
                "bins": bins,
            }
        except Exception:
            raise patient_write.WriteUncertain() from None

    def complete_native_procedure(self, state):
        """Drive the pinned installed ``complete_procedure`` document method.

        The method is called on the locked document; it creates and submits the
        Material-Issue Stock Entry itself and sets the completion fields. Its
        return value (the Stock Entry name) is returned verbatim, and a raised
        error is an uncertain outcome: the stock may already have moved.
        """

        method = getattr(state.doc, procedure_contract.COMPLETE_METHOD, None)
        if not callable(method):
            raise patient_write.WriteUncertain()
        try:
            return self._text_value(method())
        except Exception:
            raise patient_write.WriteUncertain() from None

    def native_procedure_complete_facts(
        self, native_procedure_id, stock_entry, baseline
    ):
        """Closed-world re-read after the driven method returns.

        EXPECTED side effects only: the returned Stock Entry (submitted material
        issue for the same company), the procedure status/actual end pair, the
        Stock Ledger Entry row delta, the summed Bin delta at the procedure
        warehouse, the GL row delta and the nursing task row count.
        """

        if not isinstance(baseline, dict):
            raise patient_write.WriteUncertain()
        try:
            row = self.frappe.db.get_value(
                procedure_contract.PROCEDURE_DOCTYPE,
                native_procedure_id,
                ["status", "actual_end_datetime", "company", "warehouse"],
                as_dict=True,
            )
        except Exception:
            raise patient_write.WriteUncertain() from None
        if row is None:
            raise patient_write.WriteUncertain()
        get = (
            row.get
            if hasattr(row, "get")
            else (lambda key, default=None: default)
        )
        warehouse = self._text_value(get("warehouse"))

        entry_docstatus = entry_type = entry_company = None
        sle_delta = 0
        gl_delta = 0
        bin_delta = 0.0
        try:
            if stock_entry:
                entry = self.frappe.db.get_value(
                    procedure_contract.STOCK_ENTRY_DOCTYPE,
                    stock_entry,
                    ["docstatus", "stock_entry_type", "company"],
                    as_dict=True,
                )
                if entry is None:
                    raise patient_write.WriteUncertain()
                entry_get = (
                    entry.get
                    if hasattr(entry, "get")
                    else (lambda key, default=None: default)
                )
                entry_docstatus = entry_get("docstatus")
                entry_type = self._text_value(entry_get("stock_entry_type"))
                entry_company = self._text_value(entry_get("company"))
                sle_delta = int(
                    self.frappe.db.count(
                        "Stock Ledger Entry",
                        {"voucher_type": procedure_contract.STOCK_ENTRY_DOCTYPE},
                    )
                ) - int(baseline.get("stock_ledger_rows") or 0)
                gl_delta = int(
                    self.frappe.db.count(
                        "GL Entry",
                        {"voucher_type": procedure_contract.STOCK_ENTRY_DOCTYPE},
                    )
                ) - int(baseline.get("gl_rows") or 0)
                bins = baseline.get("bins") or {}
                for code, before in bins.items():
                    after = self.frappe.db.get_value(
                        "Bin",
                        {"item_code": code, "warehouse": warehouse},
                        "actual_qty",
                    )
                    if isinstance(after, (int, float)):
                        bin_delta += float(after) - float(before or 0)
            nursing = int(
                self.frappe.db.count(
                    "Nursing Task",
                    {
                        "reference_doctype": procedure_contract.PROCEDURE_DOCTYPE,
                        "reference_name": native_procedure_id,
                    },
                )
            )
        except patient_write.WriteUncertain:
            raise
        except Exception:
            raise patient_write.WriteUncertain() from None
        return {
            "stock_entry": stock_entry,
            "stock_entry_docstatus": entry_docstatus,
            "stock_entry_type": entry_type,
            "stock_entry_company": entry_company,
            "procedure_company": self._text_value(get("company")),
            "status": self._text_value(get("status")),
            "actual_end_datetime": self._text_value(get("actual_end_datetime")),
            "stock_ledger_rows": sle_delta,
            "gl_rows": gl_delta,
            "bin_delta": bin_delta,
            "bin_warehouse": warehouse,
            "nursing_task_rows": nursing,
        }

    # -- procedure fence, receipts and acknowledgement -------------------

    def lookup_procedure_receipt(self, actor, kind, operation_key):
        if kind not in write_fence.PROCEDURE_OPERATION_KINDS:
            raise patient_write.WriteUncertain()
        ledger = self._ledger()
        try:
            record = ledger.lookup(
                actor=actor, kind=kind, operation_key=operation_key
            )
        except write_fence.StoreUnavailable as exc:
            raise patient_write.StoreUnavailable() from exc
        except write_fence.FenceError as exc:
            raise patient_write.WriteUncertain() from exc
        if record is None:
            return None
        if record.state == write_fence.COMMITTED:
            return record.receipt
        raise patient_write.WriteLocked()

    def list_committed_procedure_receipts(
        self, limit, kind=None, operation_key=None
    ):
        ledger = self._ledger()
        try:
            return ledger.committed_procedure_receipts(
                limit=limit, kind=kind, operation_key=operation_key
            )
        except write_fence.EnumerationOverflow as exc:
            raise procedure_write.ProcedureBudgetExhausted() from exc
        except write_fence.StoreUnavailable as exc:
            raise patient_write.StoreUnavailable() from exc
        except write_fence.FenceError as exc:
            raise patient_write.WriteUncertain() from exc

    def acknowledge_procedure_write(
        self, secret, actor, kind, operation_key, ack_token
    ):
        if kind not in write_fence.PROCEDURE_OPERATION_KINDS:
            return "invalid"
        ledger = self._ledger()
        try:
            record = ledger.lookup(
                actor=actor, kind=kind, operation_key=operation_key
            )
        except write_fence.StoreUnavailable as exc:
            raise patient_write.StoreUnavailable() from exc
        except write_fence.FenceError as exc:
            raise patient_write.WriteUncertain() from exc
        if (
            record is None
            or record.state != write_fence.COMMITTED
            or not record.receipt
        ):
            return "invalid"
        expected = procedure_write.ack_token(
            secret, self.site, actor, kind, operation_key, record.receipt
        )
        if not hmac.compare_digest(expected, ack_token):
            return "invalid"
        try:
            return ledger.acknowledge_barrier(
                actor=actor,
                kind=kind,
                operation_key=operation_key,
                ack_receipt="ack:" + expected,
            )
        except write_fence.StoreUnavailable as exc:
            raise patient_write.StoreUnavailable() from exc
        except write_fence.FenceError as exc:
            raise patient_write.WriteUncertain() from exc

    @contextmanager
    def procedure_write_fence(self, actor, kind, operation_key, payload_digest):
        if kind not in write_fence.PROCEDURE_OPERATION_KINDS:
            raise patient_write.WriteUncertain()
        ledger = self._ledger()
        try:
            with ledger.fence(
                actor=actor,
                kind=kind,
                operation_key=operation_key,
                payload_digest=payload_digest,
            ) as claim:
                yield claim
        except write_fence.OperationLocked as exc:
            raise patient_write.WriteLocked() from exc
        except write_fence.SiteLocked as exc:
            raise patient_write.WriteLocked() from exc
        except write_fence.OperationConflict as exc:
            raise patient_write.WriteConflict() from exc
        except write_fence.StoreUnavailable as exc:
            raise patient_write.StoreUnavailable() from exc
        except write_fence.FenceError as exc:
            raise patient_write.WriteUncertain() from exc

    def receipt_stock_entry(self, receipt):
        """Decode the just-committed receipt back to the created Stock Entry."""

        return procedure_write.decode_receipt(receipt).stock_entry

    # -- admin user/master surface --------------------------------------

    def _admin_meta_fields(self):
        """Resolve the installed field names through the metadata cache.

        ``get_valid_columns()`` returns only the database columns, which excludes
        every Table field: ``User.roles`` is one, so it can never satisfy the
        closed-world preflight (frappe 16.54.0). The installed field set is the
        meta fieldnames, which include Table fields and nothing that is not a
        field.
        """

        cached = getattr(self, "_admin_fields_cache", None)
        if cached is not None:
            return cached
        frappe = self.frappe
        get_meta = getattr(getattr(frappe, "db", None), "get_meta", None)
        if not callable(get_meta):
            get_meta = frappe.get_meta
        fields = {}
        for doctype in admin_contract.REQUIRED_FIELDS:
            fields[doctype] = {
                field.fieldname for field in get_meta(doctype).fields
            }
        self._admin_fields_cache = fields
        return fields

    def native_admin_install_problem(self):
        """Preflight the installed DocType/field set; a gap is a refusal."""

        try:
            return admin_contract.install_problem(self._admin_meta_fields())
        except Exception:
            return "installed metadata unreadable"

    def native_admin_can_write(self):
        """The acting user's native User-create authority."""

        try:
            return bool(
                self.frappe.has_permission(
                    admin_contract.USER_DOCTYPE,
                    ptype="create",
                    user=self.frappe.session.user,
                )
            )
        except Exception:
            return False

    def native_admin_can_create(self, doctype):
        """The acting user's native create authority for one target DocType."""

        try:
            return bool(
                self.frappe.has_permission(
                    doctype,
                    ptype="create",
                    user=self.frappe.session.user,
                )
            )
        except Exception:
            return False

    def native_admin_missing_roles(self, roles):
        """Return the assignable roles that are not installed on the site."""

        missing = []
        for role in roles or ():
            try:
                if not self.frappe.db.exists(admin_contract.ROLE_DOCTYPE, role):
                    missing.append(role)
            except Exception:
                missing.append(role)
        return missing

    def native_admin_pharmacy_batch_creator_valid(self):
        try:
            import frappe.permissions

            return admin_contract.pharmacy_batch_creator_ready(self.frappe)
        except Exception:
            return False

    def native_admin_user_exists(self, identifier):
        try:
            return bool(
                self.frappe.db.exists(admin_contract.USER_DOCTYPE, identifier)
            )
        except Exception:
            return True

    def native_admin_username_exists(self, username):
        """Accurate duplicate check against the installed ``username`` field.

        ``User`` is named by email, so the docname lookup above cannot answer
        this. An unreadable check fails closed: a duplicate is refused rather
        than left to fail after the insert.
        """

        if not username:
            return False
        try:
            found = self.frappe.db.get_value(
                admin_contract.USER_DOCTYPE, {"username": username}, "name"
            )
        except Exception:
            return True
        return bool(self._text_value(found))

    def native_admin_email_problem(self, email):
        """Return a deterministic installed email-policy problem, or ``None``.

        Only an installed validator is used, so the refusal is provable before
        the insert. When the install exposes no validator the outcome stays
        unproven and the native controller decides; this method never invents
        a policy of its own.
        """

        try:
            validate = self.frappe.utils.validate_email_address
        except Exception:
            return None
        try:
            accepted = validate(email)
        except Exception:
            return "email is invalid"
        # Installed Frappe: ``validate_email_address(email, throw=False)``
        # returns the email when it is valid and an empty string when it is
        # not. Treat any falsy return as the deterministic refusal.
        return None if accepted else "email is invalid"

    def native_admin_practitioner_is_linked(self, name):
        """Whether a practitioner already points at any user.

        The linked user is never returned or exposed: the caller only needs the
        refusal, so an operator cannot read another user's link through it.
        """

        try:
            linked = self.frappe.db.get_value(
                admin_contract.PRACTITIONER_DOCTYPE, name, "user_id"
            )
        except Exception:
            return True
        return bool(self._text_value(linked))

    def native_admin_can_write_practitioner(self, name):
        """The acting user's native write authority for one practitioner.

        The document is loaded and asked for its own ``write`` permission, so
        the answer is the installed one even if ``has_permission`` with a
        docname is not supported by this Frappe version.
        """

        try:
            doc = self.frappe.get_doc(
                admin_contract.PRACTITIONER_DOCTYPE, name
            )
            doc.check_permission("write")
            return True
        except Exception:
            return False

    def native_admin_can_create_user_permission(self):
        """The acting user's native ``User Permission`` create authority.

        Linking a practitioner runs the installed ``Healthcare Practitioner``
        update hook, which creates a User Permission row for the linked user.
        Without create authority that save fails after the User insert, so the
        endpoint decides this before any mutation.
        """

        try:
            return bool(
                self.frappe.has_permission(
                    admin_contract.USER_PERMISSION_DOCTYPE,
                    ptype="create",
                    user=self.frappe.session.user,
                )
            )
        except Exception:
            return False

    def link_native_admin_practitioner(self, practitioner, user):
        """Link one practitioner through its native load/save lifecycle.

        The acting user's write permission on the row is required, the row is
        loaded and saved so the installed controller validates the link, and an
        existing link is never overwritten. ``db.set_value`` is not used: it
        would bypass both permission and controller hooks.
        """

        try:
            doc = self.frappe.get_doc(
                admin_contract.PRACTITIONER_DOCTYPE, practitioner
            )
            doc.check_permission("write")
            if self._text_value(getattr(doc, "user_id", None)):
                raise patient_write.WriteUncertain()
            doc.user_id = user
            doc.save()
        except patient_write.WriteUncertain:
            raise
        except Exception:
            raise patient_write.WriteUncertain() from None
        return practitioner

    def native_admin_practitioner_exists(self, name):
        try:
            return bool(
                self.frappe.db.exists(admin_contract.PRACTITIONER_DOCTYPE, name)
            )
        except Exception:
            return False

    def native_admin_practitioner_for_user(self, user):
        """Return the practitioner row already linked to one user, or ``None``.

        Amendment A1.1: one practitioner per user link, decided before the fence.
        """

        try:
            name = self.frappe.db.get_value(
                admin_contract.PRACTITIONER_DOCTYPE, {"user_id": user}, "name"
            )
        except Exception:
            return None
        return self._text_value(name) or None

    def native_admin_user_enabled(self, user):
        """Return whether the link target user is enabled, read before the fence.

        The installed ``validate_user_id`` refuses a disabled user inside the
        mutation, so an enabled check belongs here instead. Anything unreadable
        fails closed as "not enabled".
        """

        try:
            return bool(
                self.frappe.db.get_value(
                    admin_contract.USER_DOCTYPE, user, "enabled"
                )
            )
        except Exception:
            return False

    def native_admin_mandatory_link_rows(self, doctype):
        """Row counts of every mandatory Link field on one DocType, or ``None``.

        Amendment A1.1: a mandatory Link target with zero rows on site is a
        designed pre-fence refusal, so the counts are read from the installed
        meta (never hardcoded) and returned as ``{fieldname: rows}``.
        """

        try:
            meta = self.frappe.get_meta(doctype)
            fields = getattr(meta, "fields", None) or ()
            links = {}
            for field in fields:
                if getattr(field, "fieldtype", None) != "Link":
                    continue
                if not getattr(field, "reqd", 0):
                    continue
                options = getattr(field, "options", None)
                if not options:
                    continue
                links[str(field.fieldname)] = int(
                    self.frappe.db.count(options)
                )
            return links
        except Exception:
            return None

    def native_admin_master_exists(self, master_type, identifier):
        doctype = admin_contract.MASTER_DOCTYPES.get(master_type)
        if doctype is None:
            return True
        try:
            return bool(self.frappe.db.exists(doctype, identifier))
        except Exception:
            return True

    def native_admin_item_price_exists(self, item_code, price_list):
        try:
            return bool(
                self.frappe.db.exists(
                    admin_contract.ITEM_PRICE_DOCTYPE,
                    {"item_code": item_code, "price_list": price_list},
                )
            )
        except Exception:
            return True

    def native_admin_company(self):
        """Resolve the site's one working company, or ``None``.

        ``frappe.defaults.get_default`` does not exist in frappe 16.54.0; the
        frappe-16 API is ``frappe.db.get_default``. Global Defaults is read
        first, then the database default, then the deterministic fallback: a site
        with exactly one Company row has exactly one answer. Anything else is
        ``None`` and the caller refuses before the fence claim.
        """

        company = None
        try:
            company = self._text_value(
                self.frappe.db.get_single_value(
                    "Global Defaults", "default_company"
                )
            )
        except Exception:
            company = None
        if not company:
            try:
                company = self._text_value(self.frappe.db.get_default("company"))
            except Exception:
                company = None
        if not company:
            try:
                companies = self.frappe.get_all("Company", pluck="name") or ()
            except Exception:
                companies = ()
            if len(companies) == 1:
                company = self._text_value(companies[0])
            else:
                company = None
        return company

    def native_admin_supplier_group(self):
        """Resolve the supplier group the supplier row links, or ``None``.

        The installed default root is preferred; a site with exactly one group
        has exactly one answer. Ambiguity is never resolved by precedence, and no
        group means the supplier op refuses before the fence claim.
        """

        try:
            if self.frappe.db.exists(
                admin_contract.SUPPLIER_GROUP_DOCTYPE,
                admin_contract.DEFAULT_SUPPLIER_GROUP,
            ):
                return admin_contract.DEFAULT_SUPPLIER_GROUP
            groups = (
                self.frappe.get_all(
                    admin_contract.SUPPLIER_GROUP_DOCTYPE, pluck="name"
                )
                or ()
            )
        except Exception:
            return None
        if len(groups) == 1:
            return self._text_value(groups[0]) or None
        return None

    def native_admin_master_rows(self, master_type):
        """Return the installed row count for one master DocType, or ``None``."""

        doctype = admin_contract.MASTER_DOCTYPES.get(master_type)
        if doctype is None:
            return None
        try:
            return int(self.frappe.db.count(doctype))
        except Exception:
            return None

    def native_admin_prerequisites(self):
        """Read the pre-fence admin prerequisites from the site's own records."""

        return {
            "company": self.native_admin_company(),
            "uom_rows": self.native_admin_master_rows("uom"),
            "supplier_group": self.native_admin_supplier_group(),
            "supplier_group_rows": self.native_admin_master_rows(
                "supplier_group"
            ),
            "practitioner_links": self.native_admin_mandatory_link_rows(
                admin_contract.PRACTITIONER_DOCTYPE
            ),
        }

    def _admin_company(self):
        company = self.native_admin_company()
        if not company:
            # Unreachable through the endpoint: the same resolution is a designed
            # pre-fence refusal there. Closing fail-closed keeps the mutation
            # honest if the site changes under a held claim.
            raise patient_write.WriteUncertain()
        return company

    def _admin_currency(self, company):
        currency = None
        try:
            currency = self._text_value(
                self.frappe.db.get_value(
                    "Company", company, "default_currency"
                )
            )
        except Exception:
            currency = None
        if not currency:
            raise patient_write.WriteUncertain()
        return currency

    def create_native_admin_user(self, payload):
        """Create the User, its roles and the optional practitioner link once.

        The password is caller-supplied and the welcome mail is suppressed, as
        on the installed site. The credentials never leave this mutation: the
        caller receives the created user name only.
        """

        try:
            doc = {
                "doctype": admin_contract.USER_DOCTYPE,
                "email": payload["email"],
                "first_name": payload["full_name"],
                "full_name": payload["full_name"],
                "enabled": 1,
                "user_type": "System User",
                "send_welcome_email": 0,
                "new_password": payload["password"],
                "roles": [
                    {"role": role} for role in payload.get("roles") or ()
                ],
            }
            if payload.get("username"):
                doc["username"] = payload["username"]
            user = self.frappe.get_doc(doc)
            user.flags.no_welcome_mail = True
            user.insert()
            name = self._text_value(user.name)
            if not name:
                raise patient_write.WriteUncertain()
            practitioner = payload.get("practitioner")
            if practitioner:
                self.link_native_admin_practitioner(practitioner, name)
            return name
        except patient_write.WriteUncertain:
            raise
        except Exception:
            raise patient_write.WriteUncertain() from None

    def create_native_admin_master(self, master_type, payload):
        """Create one master row (with its bundled price/account child).

        Company, currency and the supplier group are read from the site's own
        records; none is accepted from the client. The prerequisite existence
        checks are decided pre-fence by the endpoint, so a missing company, UOM
        or Supplier Group never fails after the claim.
        """

        try:
            company = self._admin_company()
            if master_type == "uom":
                doc = self.frappe.get_doc(
                    {
                        "doctype": admin_contract.UOM_DOCTYPE,
                        "uom_name": payload["uom_name"],
                    }
                )
                doc.insert()
                return self._text_value(doc.name)
            if master_type == "practitioner":
                # Amendment A1.1. The installed required ``first_name`` carries
                # the supplied practitioner name (the installed
                # ``set_full_name`` derives ``practitioner_name`` from it and the
                # installed ``status`` default is Active). The user link is
                # validated and its uniqueness decided before the fence.
                fields = {
                    "doctype": admin_contract.PRACTITIONER_DOCTYPE,
                    "first_name": payload["practitioner_name"],
                }
                if payload.get("user"):
                    fields["user_id"] = payload["user"]
                doc = self.frappe.get_doc(fields)
                doc.insert()
                return self._text_value(doc.name)
            if master_type == "supplier_group":
                doc = self.frappe.get_doc(
                    {
                        "doctype": admin_contract.SUPPLIER_GROUP_DOCTYPE,
                        "supplier_group_name": payload["supplier_group_name"],
                    }
                )
                doc.insert()
                return self._text_value(doc.name)
            if master_type == "warehouse":
                doc = self.frappe.get_doc(
                    {
                        "doctype": admin_contract.WAREHOUSE_DOCTYPE,
                        "warehouse_name": payload["warehouse_name"],
                        "company": company,
                    }
                )
                doc.insert()
                return self._text_value(doc.name)
            if master_type == "supplier":
                supplier_group = self.native_admin_supplier_group()
                if not supplier_group:
                    raise patient_write.WriteUncertain()
                doc = self.frappe.get_doc(
                    {
                        "doctype": admin_contract.SUPPLIER_DOCTYPE,
                        "supplier_name": payload["supplier_name"],
                        "supplier_group": supplier_group,
                    }
                )
                doc.insert()
                return self._text_value(doc.name)
            if master_type == "item":
                currency = self._admin_currency(company)
                doc = self.frappe.get_doc(
                    {
                        "doctype": admin_contract.ITEM_DOCTYPE,
                        "item_code": payload["item_code"],
                        "item_name": payload["item_name"],
                        "item_group": payload["item_group"],
                        "stock_uom": payload["stock_uom"],
                        "is_stock_item": 1,
                    }
                )
                doc.insert()
                price = self.frappe.get_doc(
                    {
                        "doctype": admin_contract.ITEM_PRICE_DOCTYPE,
                        "item_code": doc.name,
                        "price_list": payload["price_list"],
                        # Review round 2: installed Item Price has no ``rate``;
                        # it has ``price_list_rate`` and requires ``uom``.
                        "price_list_rate": payload["price_list_rate"],
                        "uom": payload["stock_uom"],
                        "currency": currency,
                        "selling": 1,
                    }
                )
                price.insert()
                return self._text_value(doc.name)
            if master_type == "price_list":
                currency = self._admin_currency(company)
                doc = self.frappe.get_doc(
                    {
                        "doctype": admin_contract.PRICE_LIST_DOCTYPE,
                        "price_list_name": payload["price_list_name"],
                        "currency": currency,
                        "selling": 1,
                        "enabled": 1,
                    }
                )
                doc.insert()
                return self._text_value(doc.name)
            if master_type == "mode_of_payment":
                doc = self.frappe.get_doc(
                    {
                        "doctype": admin_contract.MODE_OF_PAYMENT_DOCTYPE,
                        "mode_of_payment": payload["mode_of_payment"],
                        "enabled": 1,
                        "accounts": [
                            {
                                "company": company,
                                "default_account": payload["account"],
                            }
                        ],
                    }
                )
                doc.insert()
                return self._text_value(doc.name)
            if master_type == "procedure_template":
                item = self.frappe.db.get_value(
                    admin_contract.ITEM_DOCTYPE,
                    payload["item_code"],
                    ["item_group", "stock_uom"],
                    as_dict=True,
                )
                if item is None:
                    raise patient_write.WriteUncertain()
                item_get = (
                    item.get
                    if hasattr(item, "get")
                    else (lambda key, default=None: default)
                )
                doc = self.frappe.get_doc(
                    {
                        "doctype": admin_contract.PROCEDURE_TEMPLATE_DOCTYPE,
                        "template": payload["template_name"],
                        # Review round 2: the installed template has no
                        # ``company`` and no ``uom``; it requires ``description``
                        # and ``item_group``. The description is server-derived
                        # from the supplied template name. The template links the
                        # existing item (``link_existing_item``), otherwise the
                        # installed after-insert would create a second Item and
                        # its price inside the fence.
                        "description": payload["template_name"],
                        "item_code": payload["item_code"],
                        "item": payload["item_code"],
                        "link_existing_item": 1,
                        "item_group": self._text_value(item_get("item_group")),
                        "rate": payload["rate"],
                    }
                )
                doc.insert()
                return self._text_value(doc.name)
            raise patient_write.WriteUncertain()
        except patient_write.WriteUncertain:
            raise
        except Exception:
            raise patient_write.WriteUncertain() from None

    def native_admin_user_facts(self, user):
        """Closed-world re-read after one user mutation."""

        try:
            row = self.frappe.db.get_value(
                admin_contract.USER_DOCTYPE,
                user,
                ["name", "enabled"],
                as_dict=True,
            )
            if row is None:
                raise patient_write.WriteUncertain()
            get = (
                row.get
                if hasattr(row, "get")
                else (lambda key, default=None: default)
            )
            roles = self.frappe.get_all(
                admin_contract.USER_ROLES_DOCTYPE,
                filters={
                    "parent": user,
                    "parenttype": admin_contract.USER_ROLES_PARENTTYPE,
                    "parentfield": admin_contract.USER_ROLES_PARENTFIELD,
                },
                pluck="role",
            ) or ()
            practitioner = self.frappe.db.get_value(
                admin_contract.PRACTITIONER_DOCTYPE,
                {"user_id": user},
                "name",
            )
            return {
                "user": self._text_value(get("name")),
                "enabled": get("enabled"),
                "roles": list(roles),
                "practitioner": (
                    self._text_value(practitioner) or None
                ),
            }
        except patient_write.WriteUncertain:
            raise
        except Exception:
            raise patient_write.WriteUncertain() from None

    def native_admin_master_facts(self, master_type, name):
        """Closed-world re-read after one master mutation."""

        try:
            if master_type == "warehouse":
                row = self.frappe.db.get_value(
                    admin_contract.WAREHOUSE_DOCTYPE,
                    name,
                    ["name", "company"],
                    as_dict=True,
                )
                return self._admin_facts_row(row, ("company",))
            if master_type == "supplier":
                row = self.frappe.db.get_value(
                    admin_contract.SUPPLIER_DOCTYPE,
                    name,
                    ["name", "supplier_name"],
                    as_dict=True,
                )
                return self._admin_facts_row(row, ("supplier_name",))
            if master_type == "item":
                row = self.frappe.db.get_value(
                    admin_contract.ITEM_DOCTYPE,
                    name,
                    ["name", "item_code"],
                    as_dict=True,
                )
                facts = self._admin_facts_row(row, ("item_code",))
                prices = self.frappe.get_all(
                    admin_contract.ITEM_PRICE_DOCTYPE,
                    filters={"item_code": name},
                    # Review round 2: the installed rate field is
                    # ``price_list_rate``; ``rate`` does not exist.
                    fields=["price_list", "price_list_rate"],
                    order_by="creation desc",
                    limit=1,
                ) or ()
                price = prices[0] if prices else None
                price_get = (
                    price.get
                    if hasattr(price, "get")
                    else (lambda key, default=None: default)
                )
                facts["price_list"] = self._text_value(
                    price_get("price_list")
                )
                facts["price_list_rate"] = price_get("price_list_rate")
                return facts
            if master_type == "price_list":
                row = self.frappe.db.get_value(
                    admin_contract.PRICE_LIST_DOCTYPE,
                    name,
                    ["name", "currency", "selling"],
                    as_dict=True,
                )
                return self._admin_facts_row(row, ("currency", "selling"))
            if master_type == "mode_of_payment":
                row = self.frappe.db.get_value(
                    admin_contract.MODE_OF_PAYMENT_DOCTYPE,
                    name,
                    ["name"],
                    as_dict=True,
                )
                facts = self._admin_facts_row(row, ())
                accounts = self.frappe.get_all(
                    "Mode of Payment Account",
                    filters={"parent": name},
                    fields=["default_account"],
                    order_by="idx asc",
                    limit=1,
                ) or ()
                account = accounts[0] if accounts else None
                account_get = (
                    account.get
                    if hasattr(account, "get")
                    else (lambda key, default=None: default)
                )
                facts["account"] = self._text_value(
                    account_get("default_account")
                )
                return facts
            if master_type == "procedure_template":
                row = self.frappe.db.get_value(
                    admin_contract.PROCEDURE_TEMPLATE_DOCTYPE,
                    name,
                    ["name", "template", "item_code", "item", "description"],
                    as_dict=True,
                )
                return self._admin_facts_row(
                    row, ("template", "item_code", "item", "description")
                )
            if master_type == "supplier_group":
                row = self.frappe.db.get_value(
                    admin_contract.SUPPLIER_GROUP_DOCTYPE,
                    name,
                    ["name"],
                    as_dict=True,
                )
                return self._admin_facts_row(row, ())
            if master_type == "uom":
                row = self.frappe.db.get_value(
                    admin_contract.UOM_DOCTYPE,
                    name,
                    ["name"],
                    as_dict=True,
                )
                return self._admin_facts_row(row, ())
            if master_type == "practitioner":
                row = self.frappe.db.get_value(
                    admin_contract.PRACTITIONER_DOCTYPE,
                    name,
                    ["name", "practitioner_name", "user_id"],
                    as_dict=True,
                )
                return self._admin_facts_row(
                    row, ("practitioner_name", "user_id")
                )
            raise patient_write.WriteUncertain()
        except patient_write.WriteUncertain:
            raise
        except Exception:
            raise patient_write.WriteUncertain() from None

    def _admin_facts_row(self, row, fields):
        """Type-preserving fact row: only ``name`` is normalised as text.

        Review round 3: routing every fact through ``_text_value`` returned
        ``None`` for non-strings, so a Check (``selling`` on a Price List, stored
        as 0/1) read back as ``None`` and the closed-world compare refused
        *after* the fence claim, latching the site. Non-text installed values are
        therefore returned exactly as the database gives them: ``Check``/``Int``
        as ``0``/``1`` ints, ``Float``/``Currency`` as numbers, ``Data``/``Link``/
        ``Select`` as strings, and ``None`` when the column is null. The contract
        accepts both ``1`` and ``True`` for boolean facts.
        """

        if row is None:
            raise patient_write.WriteUncertain()
        get = (
            row.get
            if hasattr(row, "get")
            else (lambda key, default=None: default)
        )
        facts = {"name": self._text_value(get("name"))}
        for field in fields:
            facts[field] = get(field)
        return facts

    # -- admin fence, receipts and acknowledgement -----------------------

    def lookup_admin_receipt(self, actor, kind, operation_key):
        if kind not in write_fence.ADMIN_OPERATION_KINDS:
            raise patient_write.WriteUncertain()
        ledger = self._ledger()
        try:
            record = ledger.lookup(
                actor=actor, kind=kind, operation_key=operation_key
            )
        except write_fence.StoreUnavailable as exc:
            raise patient_write.StoreUnavailable() from exc
        except write_fence.FenceError as exc:
            raise patient_write.WriteUncertain() from exc
        if record is None:
            return None
        if record.state == write_fence.COMMITTED:
            return record.receipt
        raise patient_write.WriteLocked()

    def list_committed_admin_receipts(self, limit, kind=None, operation_key=None):
        ledger = self._ledger()
        try:
            return ledger.committed_admin_receipts(
                limit=limit, kind=kind, operation_key=operation_key
            )
        except write_fence.EnumerationOverflow as exc:
            raise admin_contract.AdminBudgetExhausted() from exc
        except write_fence.StoreUnavailable as exc:
            raise patient_write.StoreUnavailable() from exc
        except write_fence.FenceError as exc:
            raise patient_write.WriteUncertain() from exc

    def acknowledge_admin_write(
        self, secret, actor, kind, operation_key, ack_token
    ):
        if kind not in write_fence.ADMIN_OPERATION_KINDS:
            return "invalid"
        ledger = self._ledger()
        try:
            record = ledger.lookup(
                actor=actor, kind=kind, operation_key=operation_key
            )
        except write_fence.StoreUnavailable as exc:
            raise patient_write.StoreUnavailable() from exc
        except write_fence.FenceError as exc:
            raise patient_write.WriteUncertain() from exc
        if (
            record is None
            or record.state != write_fence.COMMITTED
            or not record.receipt
        ):
            return "invalid"
        expected = admin_contract.ack_token(
            secret, self.site, actor, kind, operation_key, record.receipt
        )
        if not hmac.compare_digest(expected, ack_token):
            return "invalid"
        try:
            return ledger.acknowledge_barrier(
                actor=actor,
                kind=kind,
                operation_key=operation_key,
                ack_receipt="ack:" + expected,
            )
        except write_fence.StoreUnavailable as exc:
            raise patient_write.StoreUnavailable() from exc
        except write_fence.FenceError as exc:
            raise patient_write.WriteUncertain() from exc

    @contextmanager
    def admin_write_fence(self, actor, kind, operation_key, payload_digest):
        if kind not in write_fence.ADMIN_OPERATION_KINDS:
            raise patient_write.WriteUncertain()
        ledger = self._ledger()
        try:
            with ledger.fence(
                actor=actor,
                kind=kind,
                operation_key=operation_key,
                payload_digest=payload_digest,
            ) as claim:
                yield claim
        except write_fence.OperationLocked as exc:
            raise patient_write.WriteLocked() from exc
        except write_fence.SiteLocked as exc:
            raise patient_write.WriteLocked() from exc
        except write_fence.OperationConflict as exc:
            raise patient_write.WriteConflict() from exc
        except write_fence.StoreUnavailable as exc:
            raise patient_write.StoreUnavailable() from exc
        except write_fence.FenceError as exc:
            raise patient_write.WriteUncertain() from exc

    # -- stock receive/transfer/adjust surface ---------------------------

    def _stock_meta_fields(self):
        """Resolve the installed field names through the metadata cache."""

        cached = getattr(self, "_stock_fields_cache", None)
        if cached is not None:
            return cached
        frappe = self.frappe
        get_meta = getattr(getattr(frappe, "db", None), "get_meta", None)
        if not callable(get_meta):
            get_meta = frappe.get_meta
        fields = {}
        for doctype in stock_contract.INSTALLED_CANDIDATES:
            fields[doctype] = set(get_meta(doctype).get_valid_columns())
        self._stock_fields_cache = fields
        return fields

    def native_stock_install_problem(self):
        """Preflight the installed DocType/field set; a gap is a refusal."""

        try:
            return stock_contract.install_problem(self._stock_meta_fields())
        except Exception:
            return "installed metadata unreadable"

    def native_stock_boundary_problem(self):
        """Return pinned-boundary drift for the stock family, or ``None``.

        Tests supply ``frappe.stock_boundary_snapshot``; production collects the
        pinned versions, the sha256 of the controllers this family drives or
        creates, their MRO, the submittable flags, the wildcard/class overrides
        on the path, the enabled Server Script count and our fence kinds. Any
        failure is a non-empty problem so callers fail closed.
        """

        try:
            snapshot = getattr(self.frappe, "stock_boundary_snapshot", None)
            if snapshot is None:
                snapshot = self._collect_stock_boundary_snapshot()
            return stock_contract.boundary_problem(snapshot)
        except Exception:
            return "boundary unreadable"

    def _collect_stock_boundary_snapshot(self):
        import hashlib
        import importlib

        frappe = self.frappe

        def version(module_name, module=None):
            if module is not None:
                return getattr(module, "__version__", None)
            try:
                return getattr(
                    importlib.import_module(module_name), "__version__", None
                )
            except Exception:
                return None

        sources = {
            "purchase_receipt": (
                "stock",
                "doctype",
                "purchase_receipt",
                "purchase_receipt.py",
            ),
            "stock_entry": (
                "stock",
                "doctype",
                "stock_entry",
                "stock_entry.py",
            ),
            "stock_reconciliation": (
                "stock",
                "doctype",
                "stock_reconciliation",
                "stock_reconciliation.py",
            ),
            "batch": ("stock", "doctype", "batch", "batch.py"),
        }
        source_sha256 = {}
        for key, parts in sources.items():
            path = frappe.get_app_path("erpnext", *parts)
            with open(path, "rb") as handle:
                source_sha256[key] = hashlib.sha256(handle.read()).hexdigest()

        mro = {}
        for doctype in stock_contract.GUARDED_DOCTYPES:
            controller = type(frappe.get_doc({"doctype": doctype}))
            mro[doctype] = tuple(
                f"{base.__module__}.{base.__name__}" for base in controller.__mro__
            )

        hooks = frappe.get_hooks() or {}
        doc_events = hooks.get("doc_events") or {}
        wildcard = doc_events.get("*") or {}
        overrides = hooks.get("override_doctype_class") or {}
        extends = hooks.get("extend_doctype_class") or {}
        server_scripts = frappe.get_all(
            "Server Script", filters={"disabled": 0}, limit=1, pluck="name"
        ) or ()
        return {
            "versions": {
                "frappe": version("frappe", frappe),
                "erpnext": version("erpnext"),
                "healthcare": version("healthcare"),
            },
            "source_sha256": source_sha256,
            "controller_mro": mro,
            "submittable": {
                doctype: (
                    1 if frappe.get_meta(doctype).get("is_submittable") else 0
                )
                for doctype in (
                    stock_contract.PURCHASE_RECEIPT_DOCTYPE,
                    stock_contract.STOCK_ENTRY_DOCTYPE,
                    stock_contract.STOCK_RECONCILIATION_DOCTYPE,
                )
            },
            "enabled_server_scripts": len(server_scripts),
            "doc_events": {
                doctype: {
                    event: tuple(handlers or ())
                    for event, handlers in (
                        doc_events.get(doctype) or {}
                    ).items()
                }
                for doctype in stock_contract.GUARDED_DOCTYPES
            },
            "wildcard_doc_events": {
                event: tuple(wildcard.get(event) or ())
                for event in stock_contract.REVIEWED_WILDCARD_EVENTS
            },
            "scheduler_stock_jobs": tuple(
                path
                for handlers in (hooks.get("scheduler_events") or {}).values()
                for path in (handlers or ())
                if any(
                    token in str(path)
                    for token in stock_contract.SCHEDULER_STOCK_TOKENS
                )
            ),
            "class_overrides": {
                doctype: tuple(overrides.get(doctype) or ())
                + tuple(extends.get(doctype) or ())
                for doctype in stock_contract.GUARDED_DOCTYPES
            },
            "fence_kinds": tuple(stock_contract.STOCK_KINDS),
        }

    def native_stock_can_create(self, doctype):
        """The acting user's native create authority on one stock document."""

        try:
            return bool(
                self.frappe.has_permission(
                    doctype,
                    ptype="create",
                    user=self.frappe.session.user,
                )
            )
        except Exception:
            return False

    def native_stock_can_submit(self, doctype):
        """The acting user's native submit authority on one stock document."""

        try:
            return bool(
                self.frappe.has_permission(
                    doctype,
                    ptype="submit",
                    user=self.frappe.session.user,
                )
            )
        except Exception:
            return False

    def _stock_item(self, item_code):
        row = self.frappe.db.get_value(
            stock_contract.ITEM_DOCTYPE,
            item_code,
            ["has_batch_no", "has_expiry_date", "is_stock_item", "stock_uom"],
            as_dict=True,
        )
        if row is None:
            return {"exists": False}
        get = getattr(row, "get", lambda key, default=None: default)
        return {
            "exists": True,
            "item_code": item_code,
            "has_batch_no": bool(get("has_batch_no")),
            "has_expiry_date": bool(get("has_expiry_date")),
            "is_stock_item": bool(get("is_stock_item")),
            "stock_uom": self._text_value(get("stock_uom")),
        }

    def _stock_warehouse(self, warehouse):
        company = self.frappe.db.get_value("Warehouse", warehouse, "company")
        return {
            "exists": bool(company),
            "company": self._text_value(company),
        }

    def _stock_batch(self, batch_id):
        if not batch_id:
            return None
        row = self.frappe.db.get_value(
            stock_contract.BATCH_DOCTYPE,
            batch_id,
            ["item", "expiry_date", "batch_qty"],
            as_dict=True,
        )
        if row is None:
            return {"batch_id": batch_id, "exists": False}
        get = getattr(row, "get", lambda key, default=None: default)
        return {
            "batch_id": batch_id,
            "exists": True,
            "item": self._text_value(get("item")),
            "expiry_date": self._text_value(get("expiry_date")),
            "batch_qty": get("batch_qty"),
        }

    def _stock_bin_qty(self, item_code, warehouse):
        if not warehouse:
            return None
        return self.frappe.db.get_value(
            stock_contract.BIN_DOCTYPE,
            {"item_code": item_code, "warehouse": warehouse},
            "actual_qty",
        )

    def _stock_purchase_order(self, purchase_order, item_code):
        if not purchase_order:
            return {"po_pending_qty": None, "po_item": None}
        docstatus = self.frappe.db.get_value(
            "Purchase Order", purchase_order, "docstatus"
        )
        if docstatus != 1:
            return {"po_pending_qty": None, "po_item": None}
        row = self.frappe.db.get_value(
            "Purchase Order Item",
            {"parent": purchase_order, "item_code": item_code},
            ["name", "qty", "received_qty"],
            as_dict=True,
        )
        if row is None:
            return {"po_pending_qty": None, "po_item": None}
        get = getattr(row, "get", lambda key, default=None: default)
        ordered = get("qty")
        received = get("received_qty") or 0
        if not isinstance(ordered, (int, float)):
            return {"po_pending_qty": None, "po_item": None}
        return {
            "po_pending_qty": float(ordered) - float(received),
            "po_item": self._text_value(get("name")),
        }

    def native_stock_receive_detail(self, payload):
        """Read the pre-fence receive decision fields under native authority."""

        try:
            item = self._stock_item(payload["item_code"])
            warehouse = self._stock_warehouse(payload["warehouse"])
            order = self._stock_purchase_order(
                payload.get("purchase_order"), payload["item_code"]
            )
            return {
                "today": self.site_today(),
                "company": warehouse.get("company"),
                "item": item,
                "warehouse": warehouse,
                "supplier_exists": bool(
                    self.frappe.db.exists("Supplier", payload["supplier"])
                ),
                "batch": self._stock_batch(payload.get("batch_id")),
                "po_item": order["po_item"],
                "po_pending_qty": order["po_pending_qty"],
            }
        except Exception:
            raise patient_write.StoreUnavailable() from None

    def _stock_document_counts(self):
        vouchers = (
            stock_contract.PURCHASE_RECEIPT_DOCTYPE,
            stock_contract.STOCK_ENTRY_DOCTYPE,
            stock_contract.STOCK_RECONCILIATION_DOCTYPE,
        )
        return {
            "stock_ledger_rows": int(
                self.frappe.db.count(
                    "Stock Ledger Entry",
                    filters={"voucher_type": ("in", list(vouchers))},
                )
            ),
            "gl_rows": int(
                self.frappe.db.count(
                    "GL Entry",
                    filters={"voucher_type": ("in", list(vouchers))},
                )
            ),
        }

    def native_stock_baseline(self, kind, warehouses, item_code):
        """Pre-fence Stock Ledger Entry, GL and Bin baselines."""

        if kind not in stock_contract.STOCK_KINDS:
            raise patient_write.WriteUncertain()
        try:
            counts = self._stock_document_counts()
            bins = {
                warehouse: self._stock_bin_qty(item_code, warehouse)
                for warehouse in warehouses
            }
            return {**counts, "bins": bins}
        except Exception:
            raise patient_write.WriteUncertain() from None

    def _stock_now_time(self):
        try:
            from frappe.utils import nowtime

            return nowtime()
        except Exception:
            return None

    def _stock_create_batch(self, prepared):
        """Create the batch master that must exist before the receipt posts."""

        document = {
            "doctype": stock_contract.BATCH_DOCTYPE,
            "item": prepared["item_code"],
            "batch_id": prepared["batch_no"],
        }
        if prepared.get("batch_expiry"):
            document["expiry_date"] = prepared["batch_expiry"]
        self.frappe.get_doc(document).insert()

    def create_native_stock_receipt(self, prepared):
        """One receive unit: batch master (where required), then the receipt."""

        try:
            if prepared.get("create_batch"):
                self._stock_create_batch(prepared)
            row = {
                "item_code": prepared["item_code"],
                "qty": prepared["qty"],
                "uom": prepared["uom"],
                "warehouse": prepared["warehouse"],
            }
            if prepared.get("batch_no"):
                row["batch_no"] = prepared["batch_no"]
                row["use_serial_batch_fields"] = 1
            if prepared.get("purchase_order"):
                item_row = {"purchase_order": prepared["purchase_order"]}
                if prepared.get("po_item"):
                    item_row["purchase_order_item"] = prepared["po_item"]
                row.update(item_row)
            document = {
                "doctype": stock_contract.PURCHASE_RECEIPT_DOCTYPE,
                "supplier": prepared["supplier"],
                "company": prepared["company"],
                "posting_date": prepared["posting_date"],
                "posting_time": self._stock_now_time(),
                "set_posting_time": 1,
                "items": [row],
            }
            receipt = self.frappe.get_doc(document)
            receipt.insert()
            receipt.submit()
            return self._text_value(receipt.name)
        except Exception:
            raise patient_write.WriteUncertain() from None

    def create_native_stock_transfer(self, prepared):
        """One Material Transfer Stock Entry between the two warehouses."""

        try:
            row = {
                "item_code": prepared["item_code"],
                "qty": prepared["qty"],
                "uom": prepared["uom"],
                "s_warehouse": prepared["source_warehouse"],
                "t_warehouse": prepared["target_warehouse"],
            }
            if prepared.get("batch_no"):
                row["batch_no"] = prepared["batch_no"]
                row["use_serial_batch_fields"] = 1
            document = {
                "doctype": stock_contract.STOCK_ENTRY_DOCTYPE,
                "stock_entry_type": stock_contract.MATERIAL_TRANSFER_TYPE,
                "company": prepared["company"],
                "posting_date": prepared["posting_date"],
                "posting_time": self._stock_now_time(),
                "set_posting_time": 1,
                "items": [row],
            }
            entry = self.frappe.get_doc(document)
            entry.insert()
            entry.submit()
            return self._text_value(entry.name)
        except Exception:
            raise patient_write.WriteUncertain() from None

    def create_native_stock_reconciliation(self, prepared):
        """One restricted Stock Reconciliation with the counted quantity."""

        try:
            row = {
                "item_code": prepared["item_code"],
                "qty": prepared["qty"],
                "warehouse": prepared["warehouse"],
            }
            if prepared.get("batch_no"):
                row["batch_no"] = prepared["batch_no"]
                row["use_serial_batch_fields"] = 1
            document = {
                "doctype": stock_contract.STOCK_RECONCILIATION_DOCTYPE,
                "company": prepared["company"],
                "posting_date": prepared["posting_date"],
                "posting_time": self._stock_now_time(),
                "set_posting_time": 1,
                "expense_account": prepared["expense_account"],
                "items": [row],
            }
            reconciliation = self.frappe.get_doc(document)
            reconciliation.insert()
            reconciliation.submit()
            return self._text_value(reconciliation.name)
        except Exception:
            raise patient_write.WriteUncertain() from None

    def create_and_submit_native_stock_reconciliation(self, payload):
        """One reconciliation from the native document fields: insert, submit.

        The body already carries the document's own fields. This adapter adds
        nothing and validates nothing; the installed controller decides. Native
        exceptions are deliberately propagated unchanged so the endpoint can
        tell a refusal from a lost outcome after it rolls the transaction back:
        Frappe's ``ValidationError`` family (including ``MandatoryError`` and
        ``LinkValidationError``) and its own ``PermissionError`` keep their type.
        A rolled-back request may safely answer with a definite refusal because
        ``frappe.db.rollback()`` ends the write transaction and the later
        request-end commit only commits the fresh, empty one.
        """

        row = {
            "item_code": payload["item_code"],
            "warehouse": payload["warehouse"],
        }
        if payload.get("qty") is not None:
            row["qty"] = payload["qty"]
        if payload.get("valuation_rate") is not None:
            row["valuation_rate"] = payload["valuation_rate"]
        if payload.get("batch_id"):
            row["batch_no"] = payload["batch_id"]
            row["use_serial_batch_fields"] = 1
        document = {
            "doctype": stock_contract.STOCK_RECONCILIATION_DOCTYPE,
            "company": payload["company"],
            "purpose": payload["purpose"],
            "items": [row],
        }
        if payload.get("expense_account"):
            document["expense_account"] = payload["expense_account"]
        reconciliation = self.frappe.get_doc(document)
        reconciliation.insert()
        reconciliation.submit()
        return {
            "name": self._text_value(reconciliation.name),
            "docstatus": getattr(reconciliation, "docstatus", None),
        }

    def create_and_submit_native_stock_transfer(self, payload):
        """One Material Transfer from the native document fields: insert, submit.

        The body already carries the document's own fields, so this adapter adds
        only the document type and the native child-row names: ``s_warehouse`` /
        ``t_warehouse`` and ``batch_no``. Frappe fills the unit, description,
        expense account and conversion factor on insert, and its controller
        decides the warehouses, the batch, available stock, the quantity and the
        submit lifecycle. Native exceptions are deliberately propagated
        unchanged so the endpoint can tell a refusal from a lost outcome after
        it rolls the transaction back: Frappe's ``ValidationError`` family and
        its own ``PermissionError`` keep their type.
        """

        row = {
            "item_code": payload["item_code"],
            "qty": payload["qty"],
            "s_warehouse": payload["source_warehouse"],
            "t_warehouse": payload["target_warehouse"],
        }
        if payload.get("batch_id"):
            row["batch_no"] = payload["batch_id"]
            row["use_serial_batch_fields"] = 1
        document = {
            "doctype": stock_contract.STOCK_ENTRY_DOCTYPE,
            "company": payload["company"],
            "stock_entry_type": stock_contract.MATERIAL_TRANSFER_TYPE,
            "items": [row],
        }
        entry = self.frappe.get_doc(document)
        entry.insert()
        entry.submit()
        return {
            "name": self._text_value(entry.name),
            "docstatus": getattr(entry, "docstatus", None),
        }

    def _stock_docstatus(self, reference, expected):
        doctype = expected.get("doctype")
        if not isinstance(doctype, str) or not reference:
            raise patient_write.WriteUncertain()
        docstatus = self.frappe.db.get_value(doctype, reference, "docstatus")
        if docstatus is None:
            raise patient_write.WriteUncertain()
        return docstatus

    def _stock_side_effect_facts(self, reference, expected, baseline):
        """Closed-world re-read: document state, SLE/GL deltas and Bin movement."""

        if not isinstance(baseline, dict) or not isinstance(expected, dict):
            raise patient_write.WriteUncertain()
        try:
            counts = self._stock_document_counts()
            bins = {}
            for warehouse in expected["bins"]:
                before = (baseline.get("bins") or {}).get(warehouse)
                after = self._stock_bin_qty(
                    expected.get("item_code"), warehouse
                )
                after_value = (
                    float(after) if isinstance(after, (int, float)) else 0.0
                )
                if expected.get("bin_mode") == "set":
                    bins[warehouse] = after_value
                else:
                    before_value = (
                        float(before)
                        if isinstance(before, (int, float))
                        else 0.0
                    )
                    bins[warehouse] = after_value - before_value
            return {
                "docstatus": self._stock_docstatus(reference, expected),
                "doctype": expected["doctype"],
                "sle_rows": counts["stock_ledger_rows"]
                - int(baseline.get("stock_ledger_rows") or 0),
                "gl_rows": counts["gl_rows"]
                - int(baseline.get("gl_rows") or 0),
                "bins": bins,
            }
        except patient_write.WriteUncertain:
            raise
        except Exception:
            raise patient_write.WriteUncertain() from None

    def native_stock_receipt_facts(self, reference, expected, baseline):
        return self._stock_side_effect_facts(reference, expected, baseline)

    def native_stock_transfer_facts(self, reference, expected, baseline):
        return self._stock_side_effect_facts(reference, expected, baseline)

    def native_stock_adjust_facts(self, reference, expected, baseline):
        return self._stock_side_effect_facts(reference, expected, baseline)

    # -- stock fence, receipts and acknowledgement -----------------------

    def list_committed_stock_receipts(
        self, limit, kind=None, operation_key=None
    ):
        ledger = self._ledger()
        try:
            return ledger.committed_stock_receipts(
                limit=limit, kind=kind, operation_key=operation_key
            )
        except write_fence.EnumerationOverflow as exc:
            raise stock_contract.StockBudgetExhausted() from exc
        except write_fence.StoreUnavailable as exc:
            raise patient_write.StoreUnavailable() from exc
        except write_fence.FenceError as exc:
            raise patient_write.WriteUncertain() from exc

    def acknowledge_stock_write(
        self, secret, actor, kind, operation_key, ack_token
    ):
        if kind not in write_fence.STOCK_OPERATION_KINDS:
            return "invalid"
        ledger = self._ledger()
        try:
            record = ledger.lookup(
                actor=actor, kind=kind, operation_key=operation_key
            )
        except write_fence.StoreUnavailable as exc:
            raise patient_write.StoreUnavailable() from exc
        except write_fence.FenceError as exc:
            raise patient_write.WriteUncertain() from exc
        if (
            record is None
            or record.state != write_fence.COMMITTED
            or not record.receipt
        ):
            return "invalid"
        expected = stock_contract.ack_token(
            secret, self.site, actor, kind, operation_key, record.receipt
        )
        if not hmac.compare_digest(expected, ack_token):
            return "invalid"
        try:
            return ledger.acknowledge_barrier(
                actor=actor,
                kind=kind,
                operation_key=operation_key,
                ack_receipt="ack:" + expected,
            )
        except write_fence.StoreUnavailable as exc:
            raise patient_write.StoreUnavailable() from exc
        except write_fence.FenceError as exc:
            raise patient_write.WriteUncertain() from exc

    @contextmanager
    def stock_write_fence(self, actor, kind, operation_key, payload_digest):
        if kind not in write_fence.STOCK_OPERATION_KINDS:
            raise patient_write.WriteUncertain()
        ledger = self._ledger()
        try:
            with ledger.fence(
                actor=actor,
                kind=kind,
                operation_key=operation_key,
                payload_digest=payload_digest,
            ) as claim:
                yield claim
        except write_fence.OperationLocked as exc:
            raise patient_write.WriteLocked() from exc
        except write_fence.SiteLocked as exc:
            raise patient_write.WriteLocked() from exc
        except write_fence.OperationConflict as exc:
            raise patient_write.WriteConflict() from exc
        except write_fence.StoreUnavailable as exc:
            raise patient_write.StoreUnavailable() from exc
        except write_fence.FenceError as exc:
            raise patient_write.WriteUncertain() from exc

    # -- purchasing (PO draft/submit + receipt) surface -------------------

    def _purchase_meta_fields(self):
        """Resolve the installed field names through the metadata cache.

        Meta fieldnames, not ``get_valid_columns()``: the latter excludes Table
        fields in frappe 16.54.0, and ``Purchase Order.items`` is one. The
        installed ``default_fields`` (``name``, ``owner``, ``creation``,
        ``modified``, ``modified_by``, ``docstatus``, ``idx``) are ordinary
        columns, not ``DocField`` rows, so they are unioned in explicitly. The
        closed-world check stays strict for every other field: only frappe's own
        default columns are admitted by name.
        """

        cached = getattr(self, "_purchase_fields_cache", None)
        if cached is not None:
            return cached
        frappe = self.frappe
        get_meta = getattr(getattr(frappe, "db", None), "get_meta", None)
        if not callable(get_meta):
            get_meta = frappe.get_meta
        fields = {}
        for doctype in dict.fromkeys(
            (
                *purchase_contract.INSTALLED_CANDIDATES,
                *purchase_contract.DRAFT_INSTALLED_CANDIDATES,
            )
        ):
            meta = get_meta(doctype)
            default_fields = getattr(meta, "default_fields", None) or ()
            fields[doctype] = {
                field.fieldname for field in meta.fields
            } | {
                name for name in default_fields if isinstance(name, str)
            }
        self._purchase_fields_cache = fields
        return fields

    def native_purchase_install_problem(self):
        """Preflight the installed DocType/field set; a gap is a refusal."""

        try:
            return purchase_contract.install_problem(self._purchase_meta_fields())
        except Exception:
            return "installed metadata unreadable"

    def native_purchase_draft_install_problem(self):
        """Preflight only the fields the converted draft lane reads or writes.

        The fenced submit/receipt preflight stays unchanged and remains the
        gate for that lane; this narrower check exists because a healthy
        ERPNext 16.52.1 install has no ``Purchase Order Item.purchase_order``
        column, which would otherwise disable the draft for no reason.
        """

        try:
            return purchase_contract.draft_install_problem(
                self._purchase_meta_fields()
            )
        except Exception:
            return "installed metadata unreadable"

    def native_purchase_boundary_problem(self):
        """Return pinned-boundary drift for the purchasing family, or ``None``.

        Tests supply ``frappe.purchase_boundary_snapshot``; production collects
        the pinned versions, the sha256 of the two buying controllers this
        family drives or creates, their MRO, the submittable flags, the
        wildcard/class overrides on the path, the enabled Server Script count and
        our fence kinds. Any failure is a non-empty problem so callers fail
        closed.
        """

        try:
            snapshot = getattr(self.frappe, "purchase_boundary_snapshot", None)
            if snapshot is None:
                snapshot = self._collect_purchase_boundary_snapshot()
            return purchase_contract.boundary_problem(snapshot)
        except Exception:
            return "boundary unreadable"

    def _collect_purchase_boundary_snapshot(self):
        import hashlib
        import importlib

        frappe = self.frappe

        def version(module_name, module=None):
            if module is not None:
                return getattr(module, "__version__", None)
            try:
                return getattr(
                    importlib.import_module(module_name), "__version__", None
                )
            except Exception:
                return None

        sources = {
            "purchase_order": (
                "buying",
                "doctype",
                "purchase_order",
                "purchase_order.py",
            ),
            "purchase_receipt": (
                "stock",
                "doctype",
                "purchase_receipt",
                "purchase_receipt.py",
            ),
            "batch": ("stock", "doctype", "batch", "batch.py"),
        }
        source_sha256 = {}
        for key, parts in sources.items():
            path = frappe.get_app_path("erpnext", *parts)
            with open(path, "rb") as handle:
                source_sha256[key] = hashlib.sha256(handle.read()).hexdigest()

        mro = {}
        for doctype in purchase_contract.GUARDED_DOCTYPES:
            controller = type(frappe.get_doc({"doctype": doctype}))
            mro[doctype] = tuple(
                f"{base.__module__}.{base.__name__}" for base in controller.__mro__
            )

        hooks = frappe.get_hooks() or {}
        doc_events = hooks.get("doc_events") or {}
        wildcard = doc_events.get("*") or {}
        overrides = hooks.get("override_doctype_class") or {}
        extends = hooks.get("extend_doctype_class") or {}
        server_scripts = frappe.get_all(
            "Server Script", filters={"disabled": 0}, limit=1, pluck="name"
        ) or ()
        return {
            "versions": {
                "frappe": version("frappe", frappe),
                "erpnext": version("erpnext"),
                "healthcare": version("healthcare"),
            },
            "source_sha256": source_sha256,
            "controller_mro": mro,
            "submittable": {
                doctype: (
                    1 if frappe.get_meta(doctype).get("is_submittable") else 0
                )
                for doctype in (
                    purchase_contract.PURCHASE_ORDER_DOCTYPE,
                    purchase_contract.PURCHASE_RECEIPT_DOCTYPE,
                )
            },
            "enabled_server_scripts": len(server_scripts),
            "doc_events": {
                doctype: tuple(doc_events.get(doctype) or ())
                for doctype in purchase_contract.GUARDED_DOCTYPES
            },
            "wildcard_doc_events": {
                event: tuple(wildcard.get(event) or ())
                for event in purchase_contract.REVIEWED_WILDCARD_EVENTS
            },
            "scheduler_purchase_jobs": tuple(
                path
                for handlers in (hooks.get("scheduler_events") or {}).values()
                for path in (handlers or ())
                if any(
                    token in str(path)
                    for token in purchase_contract.SCHEDULER_PURCHASE_TOKENS
                )
            ),
            "class_overrides": {
                doctype: tuple(overrides.get(doctype) or ())
                + tuple(extends.get(doctype) or ())
                for doctype in purchase_contract.GUARDED_DOCTYPES
            },
            "fence_kinds": tuple(purchase_contract.PURCHASE_KINDS),
        }

    def native_purchase_can_create(self, doctype):
        """The acting user's native create authority on one buying document."""

        try:
            return bool(
                self.frappe.has_permission(
                    doctype,
                    ptype="create",
                    user=self.frappe.session.user,
                )
            )
        except Exception:
            return False

    def _purchase_company_currency(self):
        """The installed company and its own currency (never client input)."""

        company = None
        try:
            get_default = getattr(self.frappe.defaults, "get_user_default", None)
            if callable(get_default):
                company = get_default("Company")
            if not company:
                company = self.frappe.db.get_single_value(
                    "Global Defaults", "default_company"
                )
        except Exception:
            company = None
        company = self._text_value(company)
        currency = ""
        if company:
            try:
                currency = self._text_value(
                    self.frappe.db.get_value("Company", company, "default_currency")
                )
            except Exception:
                currency = ""
        return company, currency

    def _purchase_currency(self, company):
        if not company:
            return ""
        try:
            return self._text_value(
                self.frappe.db.get_value("Company", company, "default_currency")
            )
        except Exception:
            return ""

    def _purchase_draft_company_currency(self):
        """The company Frappe's own default resolution returns; no extra guess.

        ``frappe.defaults.get_user_default("Company")`` is the framework's
        documented resolution: it merges the user's defaults with the
        ``__default`` site/global values Frappe itself stores, so it is not a
        purely per-user lookup. This lane accepts exactly that resolved value and
        adds no fallback of its own — in particular it never reads a
        ``Global Defaults`` single value directly. When the framework resolves
        nothing, the empty company is reported and the draft is refused rather
        than guessed.
        """

        company = None
        try:
            get_default = getattr(self.frappe.defaults, "get_user_default", None)
            if callable(get_default):
                company = get_default("Company")
        except Exception:
            company = None
        company = self._text_value(company)
        if not company:
            return "", ""
        return company, self._purchase_currency(company)

    def _purchase_order_line(self, purchase_order, item_code):
        """Read the order state and its matching line (pending quantity)."""

        if not purchase_order:
            return {
                "exists": False,
                "docstatus": None,
                "status": None,
                "supplier": "",
                "po_item": None,
                "pending": None,
                "received": 0.0,
            }
        docstatus = self.frappe.db.get_value(
            purchase_contract.PURCHASE_ORDER_DOCTYPE,
            purchase_order,
            "docstatus",
        )
        if docstatus is None:
            return {
                "exists": False,
                "docstatus": None,
                "status": None,
                "supplier": "",
                "po_item": None,
                "pending": None,
                "received": 0.0,
            }
        status = self.frappe.db.get_value(
            purchase_contract.PURCHASE_ORDER_DOCTYPE, purchase_order, "status"
        )
        supplier = self.frappe.db.get_value(
            purchase_contract.PURCHASE_ORDER_DOCTYPE, purchase_order, "supplier"
        )
        rows = self.frappe.db.get_all(
            purchase_contract.PURCHASE_ORDER_ITEM_DOCTYPE,
            filters={"parent": purchase_order, "item_code": item_code},
            fields=["name", "qty", "received_qty"],
            order_by="idx asc",
            limit=1,
        ) or ()
        if not rows:
            return {
                "exists": True,
                "docstatus": docstatus,
                "status": self._text_value(status),
                "supplier": self._text_value(supplier),
                "po_item": None,
                "pending": None,
                "received": 0.0,
            }
        row = rows[0]
        get = getattr(row, "get", lambda key, default=None: default)
        ordered = get("qty")
        received = get("received_qty") or 0
        pending = None
        if isinstance(ordered, (int, float)) and not isinstance(ordered, bool):
            pending = float(ordered) - float(received or 0)
        return {
            "exists": True,
            "docstatus": docstatus,
            "status": self._text_value(status),
            "supplier": self._text_value(supplier),
            "po_item": self._text_value(get("name")),
            "pending": pending,
            "received": float(received or 0),
        }

    def _purchase_received(self, purchase_order, item_code):
        return self._purchase_order_line(purchase_order, item_code)["received"]

    def _purchase_readable_item(self, item_code):
        """Item fields only under the caller's own native Item read authority.

        A denied Item reports ``denied`` and loads no field, so an unauthorized
        caller cannot infer stock/batch flags from the preflight. A missing Item
        still reaches the designed "does not exist" refusal.
        """

        readable = (
            self.native_doctype_can_read(
                purchase_contract.ITEM_DOCTYPE, item_code
            )
            is True
        )
        if not readable:
            exists = False
            try:
                exists = bool(
                    self.frappe.db.exists(
                        purchase_contract.ITEM_DOCTYPE, item_code
                    )
                )
            except Exception:
                exists = False
            return {"exists": False, "readable": False, "denied": exists}
        return {**self._stock_item(item_code), "readable": True, "denied": False}

    def save_locked_purchase_order_draft(self, doc):
        """Run the native save lifecycle on an already locked, authorized PO."""
        doc.save()

    def submit_locked_purchase_order(self, doc):
        """Run the native submit lifecycle on an already locked, authorized PO."""
        doc.submit()

    def submit_supplier_invoice(self, doc):
        doc.submit()

    def post_supplier_payment(self, doc):
        """Leave insert and submission in the same Frappe request transaction."""
        doc.insert()
        doc.submit()

    def native_purchase_order_draft_detail(self, payload):
        """Read the converted draft decision fields under native authority.

        The company and its currency come from Frappe's own
        ``get_user_default("Company")`` resolution (which already includes the
        framework's ``__default`` values); this lane adds no fallback of its own
        and never reads a single default value directly. The supplier, every
        item and every target warehouse are read only through the current
        user's own native read permission; a denied master is reported as
        denied without loading its fields. A warehouse also reports its own
        company and disabled flag so a cross-company or disabled target is
        refused before any mutation. The converted lane never reads the fence or
        a committed receipt.
        """

        try:
            company, currency = self._purchase_draft_company_currency()
            supplier = payload["supplier"]
            supplier_not_readable = (
                self.native_doctype_can_read(
                    purchase_contract.SUPPLIER_DOCTYPE, supplier
                )
                is not True
            )
            supplier_exists = False
            try:
                supplier_exists = bool(
                    self.frappe.db.exists(
                        purchase_contract.SUPPLIER_DOCTYPE, supplier
                    )
                )
            except Exception:
                supplier_exists = False
            items = {}
            for line in payload["items"]:
                code = line["item_code"]
                if code not in items:
                    items[code] = self._purchase_readable_item(code)
            return {
                "today": self.site_today(),
                "company": company,
                "currency": currency,
                "supplier_readable": not supplier_not_readable,
                "supplier_denied": supplier_exists and supplier_not_readable,
                "supplier_exists": supplier_exists
                and not supplier_not_readable,
                "items": items,
            }
        except Exception:
            raise patient_write.StoreUnavailable() from None

    def _purchase_field_readable(self, fieldname):
        """True when one Purchase Order DocField is readable and unmasked."""

        meta = self.frappe.get_meta(purchase_contract.PURCHASE_ORDER_DOCTYPE)
        accessible_permlevels = meta.get_permlevel_access(
            "read", user=self.frappe.session.user
        )
        field_definition = meta.get_field(fieldname)
        if (
            field_definition is None
            or field_definition.permlevel not in accessible_permlevels
        ):
            return False
        masked_fields = meta.get_masked_fields() or ()
        return not any(
            getattr(masked, "fieldname", None) == fieldname
            for masked in masked_fields
        )

    def native_purchase_order_view(self, native_purchase_order_id):
        """Three-field purchase order read under document and field rights.

        The document read permission is checked first. ``status`` must then
        exist at a readable permlevel and must not be masked for the current
        user; ``name`` and ``docstatus`` are standard columns read only after
        that check. No supplier, item, quantity or amount is fetched here.
        ``None`` covers a denied document, a restricted or masked status, a
        malformed row and any adapter failure.
        """

        if (
            not isinstance(native_purchase_order_id, str)
            or not native_purchase_order_id.strip()
        ):
            return None
        try:
            frappe = self.frappe
            user = frappe.session.user
            if not frappe.has_permission(
                purchase_contract.PURCHASE_ORDER_DOCTYPE,
                ptype="read",
                doc=native_purchase_order_id,
                user=user,
            ):
                return None
            if not self._purchase_field_readable(PURCHASE_ORDER_STATUS_FIELD):
                return None
            row = frappe.db.get_value(
                purchase_contract.PURCHASE_ORDER_DOCTYPE,
                native_purchase_order_id,
                [
                    PURCHASE_STANDARD_NAME_FIELD,
                    PURCHASE_ORDER_STATUS_FIELD,
                    "docstatus",
                ],
                as_dict=True,
            )
        except Exception:
            return None
        if row is None:
            return None
        get = (
            row.get
            if hasattr(row, "get")
            else (lambda key, default=None: default)
        )
        name = self._text_value(get(PURCHASE_STANDARD_NAME_FIELD))
        status = self._text_value(get(PURCHASE_ORDER_STATUS_FIELD))
        docstatus = get("docstatus")
        if not name or not status:
            return None
        if (
            not isinstance(docstatus, int)
            or isinstance(docstatus, bool)
            or docstatus not in PURCHASE_DOCSTATUS_VALUES
        ):
            return None
        return {
            "purchase_order_id": name,
            "status": status,
            "docstatus": docstatus,
        }

    def native_purchase_order_drafts(self, supplier, limit):
        """Bounded, permission-aware draft names for one readable supplier.

        ``frappe.get_list`` applies the framework's own permission filtering and
        permission-query conditions for the session user; ``get_all`` and raw
        SQL are deliberately never used on this discovery path. The supplier
        filter and ``status`` are DocFields that can carry a permlevel or a
        mask, so both pass the current user's own field-level read check before
        the query is built. One row beyond the bound is requested, so an
        over-full page is reported as ``None`` rather than silently truncated.
        The caller still applies the document and field-level checks per record.
        """

        if (
            not isinstance(limit, int)
            or isinstance(limit, bool)
            or limit < 1
            or limit > 1000
        ):
            return None
        if not isinstance(supplier, str) or not supplier.strip():
            return None
        try:
            if not self._purchase_field_readable(PURCHASE_ORDER_STATUS_FIELD):
                return None
            if not self._purchase_field_readable(
                PURCHASE_ORDER_SUPPLIER_FIELD
            ):
                return None
            rows = self.frappe.get_list(
                purchase_contract.PURCHASE_ORDER_DOCTYPE,
                filters={
                    PURCHASE_ORDER_SUPPLIER_FIELD: supplier,
                    "docstatus": purchase_contract.DRAFT_DOCSTATUS,
                },
                fields=[PURCHASE_STANDARD_NAME_FIELD],
                order_by="modified desc, name asc",
                limit_page_length=limit + 1,
            )
        except Exception:
            return None
        if not isinstance(rows, (list, tuple)):
            return None
        if len(rows) > limit:
            return None
        names = []
        for row in rows:
            name = (
                row.get(PURCHASE_STANDARD_NAME_FIELD)
                if hasattr(row, "get")
                else getattr(row, PURCHASE_STANDARD_NAME_FIELD, None)
            )
            name = self._text_value(name)
            if not name:
                return None
            names.append(name)
        return names

    def native_purchase_order_submit_detail(self, payload):
        """Read the pre-fence submit decision fields."""

        try:
            company, currency = self._purchase_company_currency()
            order = self._purchase_order_line(payload["purchase_order"], None)
            lines = []
            if order["exists"]:
                rows = self.frappe.db.get_all(
                    purchase_contract.PURCHASE_ORDER_ITEM_DOCTYPE,
                    filters={"parent": payload["purchase_order"]},
                    fields=[
                        "name",
                        "item_code",
                        "qty",
                        "rate",
                        "uom",
                        "received_qty",
                    ],
                    order_by="idx asc",
                ) or ()
                for row in rows:
                    get = getattr(row, "get", lambda key, default=None: default)
                    lines.append(
                        {
                            "item_code": self._text_value(get("item_code")),
                            "qty": get("qty"),
                            "rate": get("rate"),
                            "uom": self._text_value(get("uom")),
                            "po_item": self._text_value(get("name")),
                        }
                    )
            return {
                "today": self.site_today(),
                "company": company,
                "currency": currency,
                "supplier_exists": bool(
                    order["supplier"]
                    and self.frappe.db.exists("Supplier", order["supplier"])
                ),
                "purchase_order": {
                    "exists": order["exists"],
                    "docstatus": order["docstatus"],
                    "supplier": order["supplier"],
                    "status": order["status"],
                },
                "lines": lines,
            }
        except Exception:
            raise patient_write.StoreUnavailable() from None

    def native_purchase_receipt_detail(self, payload):
        """Read the pre-fence PO-referenced receipt decision fields."""

        try:
            item = self._stock_item(payload["item_code"])
            warehouse = self._stock_warehouse(payload["warehouse"])
            company = warehouse.get("company")
            order = self._purchase_order_line(
                payload["purchase_order"], payload["item_code"]
            )
            return {
                "today": self.site_today(),
                "company": company,
                "currency": self._purchase_currency(company),
                "supplier": order["supplier"],
                "supplier_exists": bool(
                    order["supplier"]
                    and self.frappe.db.exists("Supplier", order["supplier"])
                ),
                "item": item,
                "warehouse": warehouse,
                "purchase_order": {
                    "exists": order["exists"],
                    "docstatus": order["docstatus"],
                    "status": order["status"],
                },
                "po_pending_qty": order["pending"],
                "po_item": order["po_item"],
                "batch": self._stock_batch(payload.get("batch_id")),
            }
        except Exception:
            raise patient_write.StoreUnavailable() from None

    def native_purchase_baseline(
        self, kind, warehouses, item_code, purchase_order=None
    ):
        """Pre-fence Stock Ledger Entry, GL, Bin and PO received baselines."""

        if kind not in purchase_contract.PURCHASE_KINDS:
            raise patient_write.WriteUncertain()
        try:
            counts = self._stock_document_counts()
            bins = {
                warehouse: self._stock_bin_qty(item_code, warehouse)
                for warehouse in warehouses
            }
            received = (
                self._purchase_received(purchase_order, item_code)
                if purchase_order
                else 0.0
            )
            return {**counts, "bins": bins, "po_received": received}
        except Exception:
            raise patient_write.WriteUncertain() from None

    def create_native_purchase_order_draft(self, prepared):
        """One draft purchase order: inserted, never submitted.

        The installed controller resolves the values the client never sends:
        ``insert`` runs the full controller lifecycle, whose
        ``set_missing_values(for_validate=True)`` fills ``item_name`` from the
        Item master and the target ``warehouse`` from the company's default
        warehouse. This lane therefore sends only the item, quantity, rate and
        the server-resolved unit/date; it does not derive those values itself
        and never guesses a warehouse. Permission and validation remain the
        installed controller's.
        """

        try:
            rows = []
            for line in prepared["items"]:
                rows.append(
                    {
                        "item_code": line["item_code"],
                        "qty": line["qty"],
                        "rate": line["rate"],
                        "uom": line["uom"],
                        "stock_uom": line.get("stock_uom") or line["uom"],
                        "conversion_factor": line.get("conversion_factor") or 1.0,
                        "schedule_date": line["schedule_date"],
                    }
                )
            document = {
                "doctype": purchase_contract.PURCHASE_ORDER_DOCTYPE,
                "supplier": prepared["supplier"],
                "company": prepared["company"],
                "currency": prepared["currency"],
                "conversion_rate": prepared.get("conversion_rate") or 1.0,
                "transaction_date": prepared["transaction_date"],
                "items": rows,
            }
            order = self.frappe.get_doc(document)
            order.insert()
            return self._text_value(order.name)
        except Exception:
            raise patient_write.WriteUncertain() from None

    def submit_native_purchase_order(self, prepared):
        """Submit the existing draft; the body never carries a submit flag."""

        try:
            order = self.frappe.get_doc(
                purchase_contract.PURCHASE_ORDER_DOCTYPE,
                prepared["purchase_order"],
            )
            if order.docstatus != purchase_contract.DRAFT_DOCSTATUS:
                raise patient_write.WriteUncertain()
            order.submit()
            return self._text_value(order.name)
        except patient_write.WriteUncertain:
            raise
        except Exception:
            raise patient_write.WriteUncertain() from None

    def create_native_purchase_receipt(self, prepared):
        """One PO-referenced receipt unit: batch master (where required), then
        the submitted ``Purchase Receipt`` carrying the order reference."""

        try:
            if prepared.get("create_batch"):
                self._stock_create_batch(prepared)
            row = {
                "item_code": prepared["item_code"],
                "qty": prepared["qty"],
                "uom": prepared["uom"],
                "warehouse": prepared["warehouse"],
                "purchase_order": prepared["purchase_order"],
            }
            if prepared.get("po_item"):
                row["purchase_order_item"] = prepared["po_item"]
            if prepared.get("batch_no"):
                row["batch_no"] = prepared["batch_no"]
                row["use_serial_batch_fields"] = 1
            document = {
                "doctype": purchase_contract.PURCHASE_RECEIPT_DOCTYPE,
                "supplier": prepared["supplier"],
                "company": prepared["company"],
                "currency": prepared["currency"],
                "posting_date": prepared["posting_date"],
                "posting_time": self._stock_now_time(),
                "set_posting_time": 1,
                "items": [row],
            }
            receipt = self.frappe.get_doc(document)
            receipt.insert()
            receipt.submit()
            return self._text_value(receipt.name)
        except Exception:
            raise patient_write.WriteUncertain() from None

    def _purchase_side_effect_facts(self, reference, expected, baseline):
        """Closed-world re-read: document state, SLE/GL deltas, Bin movement and
        the purchase order received-quantity/status delta."""

        if not isinstance(baseline, dict) or not isinstance(expected, dict):
            raise patient_write.WriteUncertain()
        doctype = expected.get("doctype")
        if not isinstance(doctype, str) or not reference:
            raise patient_write.WriteUncertain()
        try:
            counts = self._stock_document_counts()
            bins = {}
            for warehouse in expected.get("bins") or {}:
                before = (baseline.get("bins") or {}).get(warehouse)
                after = self._stock_bin_qty(
                    expected.get("item_code"), warehouse
                )
                after_value = (
                    float(after) if isinstance(after, (int, float)) else 0.0
                )
                before_value = (
                    float(before) if isinstance(before, (int, float)) else 0.0
                )
                bins[warehouse] = after_value - before_value
            status = None
            purchase_order = expected.get("purchase_order")
            if doctype == purchase_contract.PURCHASE_ORDER_DOCTYPE:
                status = self.frappe.db.get_value(doctype, reference, "status")
            elif purchase_order:
                status = self.frappe.db.get_value(
                    purchase_contract.PURCHASE_ORDER_DOCTYPE,
                    purchase_order,
                    "status",
                )
            facts = {
                "docstatus": self.frappe.db.get_value(
                    doctype, reference, "docstatus"
                ),
                "doctype": doctype,
                "status": self._text_value(status),
                "sle_rows": counts["stock_ledger_rows"]
                - int(baseline.get("stock_ledger_rows") or 0),
                "gl_rows": counts["gl_rows"]
                - int(baseline.get("gl_rows") or 0),
                "bins": bins,
            }
            if "po_received_delta" in expected:
                before = baseline.get("po_received") or 0.0
                after = self._purchase_received(
                    purchase_order, expected.get("item_code")
                )
                facts["po_received_delta"] = float(after) - float(before)
                facts["po_status"] = self._text_value(status)
            if facts["docstatus"] is None:
                raise patient_write.WriteUncertain()
            return facts
        except patient_write.WriteUncertain:
            raise
        except Exception:
            raise patient_write.WriteUncertain() from None

    def native_purchase_order_facts(self, reference, expected, baseline):
        return self._purchase_side_effect_facts(reference, expected, baseline)

    def native_purchase_receipt_facts(self, reference, expected, baseline):
        return self._purchase_side_effect_facts(reference, expected, baseline)

    # -- purchasing fence, receipts and acknowledgement --------------------

    def list_committed_purchase_receipts(
        self, limit, kind=None, operation_key=None
    ):
        ledger = self._ledger()
        try:
            return ledger.committed_purchase_receipts(
                limit=limit, kind=kind, operation_key=operation_key
            )
        except write_fence.EnumerationOverflow as exc:
            raise purchase_contract.PurchaseBudgetExhausted() from exc
        except write_fence.StoreUnavailable as exc:
            raise patient_write.StoreUnavailable() from exc
        except write_fence.FenceError as exc:
            raise patient_write.WriteUncertain() from exc

    def acknowledge_purchase_write(
        self, secret, actor, kind, operation_key, ack_token
    ):
        if kind not in write_fence.PURCHASE_OPERATION_KINDS:
            return "invalid"
        ledger = self._ledger()
        try:
            record = ledger.lookup(
                actor=actor, kind=kind, operation_key=operation_key
            )
        except write_fence.StoreUnavailable as exc:
            raise patient_write.StoreUnavailable() from exc
        except write_fence.FenceError as exc:
            raise patient_write.WriteUncertain() from exc
        if (
            record is None
            or record.state != write_fence.COMMITTED
            or not record.receipt
        ):
            return "invalid"
        expected = purchase_contract.ack_token(
            secret, self.site, actor, kind, operation_key, record.receipt
        )
        if not hmac.compare_digest(expected, ack_token):
            return "invalid"
        try:
            return ledger.acknowledge_barrier(
                actor=actor,
                kind=kind,
                operation_key=operation_key,
                ack_receipt="ack:" + expected,
            )
        except write_fence.StoreUnavailable as exc:
            raise patient_write.StoreUnavailable() from exc
        except write_fence.FenceError as exc:
            raise patient_write.WriteUncertain() from exc

    @contextmanager
    def purchase_write_fence(self, actor, kind, operation_key, payload_digest):
        if kind not in write_fence.PURCHASE_OPERATION_KINDS:
            raise patient_write.WriteUncertain()
        ledger = self._ledger()
        try:
            with ledger.fence(
                actor=actor,
                kind=kind,
                operation_key=operation_key,
                payload_digest=payload_digest,
            ) as claim:
                yield claim
        except write_fence.OperationLocked as exc:
            raise patient_write.WriteLocked() from exc
        except write_fence.SiteLocked as exc:
            raise patient_write.WriteLocked() from exc
        except write_fence.OperationConflict as exc:
            raise patient_write.WriteConflict() from exc
        except write_fence.StoreUnavailable as exc:
            raise patient_write.StoreUnavailable() from exc
        except write_fence.FenceError as exc:
            raise patient_write.WriteUncertain() from exc

    # -- finance (invoice submit + payment receive) ------------------------

    def _finance_meta_fields(self):
        """Resolve installed fields from real DocField metadata plus defaults.

        ``get_valid_columns()`` excludes Table fields (for example
        ``Sales Invoice.taxes``) in frappe 16.54.0, so the collector reads
        ``meta.fields`` and unions Frappe's ordinary default columns. The
        discount child remains optional; the parent ``deductions`` link is
        resolved separately.
        """

        cached = getattr(self, "_finance_fields_cache", None)
        if cached is not None:
            return cached
        frappe = self.frappe
        get_meta = getattr(getattr(frappe, "db", None), "get_meta", None)
        if not callable(get_meta):
            get_meta = frappe.get_meta
        fields = {}
        for doctype in dict.fromkeys(
            (
                *finance_contract.INSTALLED_CANDIDATES,
                *finance_contract.INVOICE_INSTALLED_CANDIDATES,
            )
        ):
            try:
                meta = get_meta(doctype)
            except Exception:
                if doctype in finance_contract.OPTIONAL_DOCTYPES:
                    fields[doctype] = set()
                    continue
                raise
            fieldnames = set()
            for field in getattr(meta, "fields", ()) or ():
                name = getattr(field, "fieldname", None)
                if name is None and hasattr(field, "get"):
                    name = field.get("fieldname")
                if isinstance(name, str) and name:
                    fieldnames.add(name)
            default_fields = getattr(meta, "default_fields", None) or ()
            fieldnames.update(
                name for name in default_fields if isinstance(name, str)
            )
            fields[doctype] = fieldnames
        fields[finance_contract.DEDUCTION_LINK_KEY] = (
            self._finance_deduction_link_ok(get_meta)
        )
        self._finance_fields_cache = fields
        return fields

    @staticmethod
    def _finance_deduction_link_ok(get_meta):
        """True when the parent carries the linked child table we write."""

        try:
            meta = get_meta(finance_contract.INVOICE_DOCTYPE)
        except Exception:
            return False
        for field in getattr(meta, "fields", ()) or ():
            get = getattr(field, "get", lambda key, default=None: default)
            if get("fieldname") != finance_contract.DEDUCTION_LINK_FIELD:
                continue
            if get("fieldtype") not in finance_contract.DEDUCTION_TABLE_TYPES:
                continue
            if get("options") == finance_contract.DEDUCTION_DOCTYPE:
                return True
        return False

    def native_finance_install_problem(self):
        """Preflight the installed DocType/field set; a gap is a refusal."""

        try:
            return finance_contract.install_problem(self._finance_meta_fields())
        except Exception:
            return "installed metadata unreadable"

    def native_finance_payment_install_problem(self):
        try:
            return finance_contract.payment_install_problem(self._finance_meta_fields())
        except Exception:
            return "installed metadata unreadable"

    def native_finance_invoice_install_problem(self):
        """Preflight only the converted invoice lane's required fields."""

        try:
            return finance_contract.invoice_install_problem(
                self._finance_meta_fields()
            )
        except Exception:
            return "installed metadata unreadable"

    def native_finance_boundary_problem(self):
        """Return pinned-boundary drift for the finance family, or ``None``.

        The two controllers are driven only through their public insert/submit
        lifecycle, so the reviewed boundary is the pinned versions, the
        controller source hashes, the controller MRO, the submittable flags, the
        reviewed class overrides and document events, the wildcard hooks and
        our own fence kinds.
        """

        try:
            snapshot = getattr(self.frappe, "finance_boundary_snapshot", None)
            if snapshot is None:
                snapshot = self._collect_finance_boundary_snapshot()
            return finance_contract.boundary_problem(snapshot)
        except Exception:
            return "boundary unreadable"

    def _collect_finance_boundary_snapshot(self):
        import hashlib
        import importlib

        frappe = self.frappe

        def version(module_name, module=None):
            if module is not None:
                return getattr(module, "__version__", None)
            try:
                return getattr(
                    importlib.import_module(module_name), "__version__", None
                )
            except Exception:
                return None

        mro = {}
        for doctype in finance_contract.GUARDED_DOCTYPES:
            controller = type(frappe.get_doc({"doctype": doctype}))
            mro[doctype] = tuple(
                f"{base.__module__}.{base.__name__}" for base in controller.__mro__
            )

        sources = {
            "sales_invoice": (
                "accounts",
                "doctype",
                "sales_invoice",
                "sales_invoice.py",
            ),
            "payment_entry": (
                "accounts",
                "doctype",
                "payment_entry",
                "payment_entry.py",
            ),
        }
        source_sha256 = {}
        for key, parts in sources.items():
            path = frappe.get_app_path("erpnext", *parts)
            with open(path, "rb") as handle:
                source_sha256[key] = hashlib.sha256(handle.read()).hexdigest()

        hooks = frappe.get_hooks() or {}
        doc_events = hooks.get("doc_events") or {}
        wildcard = doc_events.get("*") or {}
        overrides = hooks.get("override_doctype_class") or {}
        extends = hooks.get("extend_doctype_class") or {}
        server_scripts = frappe.get_all(
            "Server Script", filters={"disabled": 0}, limit=1, pluck="name"
        ) or ()
        return {
            "versions": {
                "frappe": version("frappe", frappe),
                "erpnext": version("erpnext"),
                "healthcare": version("healthcare"),
            },
            "source_sha256": source_sha256,
            "controller_mro": mro,
            "submittable": {
                doctype: (
                    1 if frappe.get_meta(doctype).get("is_submittable") else 0
                )
                for doctype in (
                    finance_contract.INVOICE_DOCTYPE,
                    finance_contract.PAYMENT_DOCTYPE,
                )
            },
            "enabled_server_scripts": len(server_scripts),
            "doc_events": {
                doctype: {
                    event: tuple(handlers or ())
                    for event, handlers in (
                        doc_events.get(doctype) or {}
                    ).items()
                }
                for doctype in finance_contract.GUARDED_DOCTYPES
            },
            "wildcard_doc_events": {
                event: tuple(wildcard.get(event) or ())
                for event in finance_contract.REVIEWED_WILDCARD_EVENTS
            },
            "scheduler_finance_jobs": tuple(
                path
                for handlers in (hooks.get("scheduler_events") or {}).values()
                for path in (handlers or ())
                if any(
                    token in str(path)
                    for token in finance_contract.SCHEDULER_FINANCE_TOKENS
                )
            ),
            "class_overrides": {
                doctype: tuple(overrides.get(doctype) or ())
                + tuple(extends.get(doctype) or ())
                for doctype in finance_contract.GUARDED_DOCTYPES
            },
            "fence_kinds": tuple(finance_contract.FINANCE_KINDS),
        }

    def _finance_money(self, value):
        """Coerce an installed numeric (float or Decimal) or return ``None``."""

        if value is None or isinstance(value, bool):
            return None
        try:
            return float(value)
        except Exception:
            return None

    def native_finance_can_write(self, doctype):
        """The acting user's native create authority on one accounting document."""

        try:
            return bool(
                self.frappe.has_permission(
                    doctype,
                    ptype="create",
                    user=self.frappe.session.user,
                )
            )
        except Exception:
            return False

    def native_finance_can_submit(self, doctype):
        """The acting user's native submit authority on one accounting document."""

        try:
            return bool(
                self.frappe.has_permission(
                    doctype,
                    ptype="submit",
                    user=self.frappe.session.user,
                )
            )
        except Exception:
            return False

    def native_finance_can_read_invoice(self, invoice):
        return self._finance_can_read_document(finance_contract.INVOICE_DOCTYPE, invoice)

    def _finance_field_readable(self, doctype, fieldname):
        """True when one DocField is readable and unmasked for the session user."""

        meta = self.frappe.get_meta(doctype)
        accessible_permlevels = meta.get_permlevel_access(
            "read", user=self.frappe.session.user
        )
        field_definition = meta.get_field(fieldname)
        if (
            field_definition is None
            or field_definition.permlevel not in accessible_permlevels
        ):
            return False
        masked_fields = meta.get_masked_fields() or ()
        return not any(
            getattr(masked, "fieldname", None) == fieldname
            for masked in masked_fields
        )

    def _finance_can_read_document(self, doctype, name):
        """Check native read permission against the loaded document.

        Passing only a docname can skip row-level user-permission conditions;
        loading the document first and passing the object makes Frappe apply
        the current user's own document and user-permission checks.
        """

        if not isinstance(name, str) or not name.strip():
            return False
        try:
            document = self.frappe.get_doc(doctype, name)
            return bool(
                self.frappe.has_permission(
                    doctype,
                    ptype="read",
                    doc=document,
                    user=self.frappe.session.user,
                )
            )
        except Exception:
            return False

    def _finance_price_list_currency(self, price_list, company, transaction_date):
        """Native price-list currency and conversion rate.

        Uses the installed pricing helper, not a local Price List selector. A
        failure is reported as unreadable; the caller refuses rather than
        guessing a currency.
        """

        try:
            from erpnext.stock.get_item_details import (
                get_price_list_currency_and_exchange_rate,
            )

            make_context = getattr(self.frappe, "_dict", None)
            if not callable(make_context):
                return None, None
            details = get_price_list_currency_and_exchange_rate(
                make_context(
                    {
                        "doctype": finance_contract.INVOICE_DOCTYPE,
                        "price_list": price_list,
                        "company": company,
                        "transaction_date": transaction_date,
                    }
                )
            )
        except Exception:
            return None, None
        if not isinstance(details, dict):
            return None, None
        currency = self._text_value(details.get("price_list_currency"))
        rate = details.get("plc_conversion_rate")
        try:
            rate = float(rate) if rate is not None else 1.0
        except Exception:
            return currency, None
        return currency, rate

    def _finance_money_rounder(self, value):
        """Round with the installed Frappe policy, never Python ``round``."""

        try:
            flt = self.frappe.utils.flt
            return float(flt(value, 2))
        except Exception:
            raise patient_write.StoreUnavailable() from None

    def _finance_get_item_details(self, args):
        """Call the installed native pricing method; never a local selector."""

        try:
            from erpnext.stock.get_item_details import get_item_details

            make_context = getattr(self.frappe, "_dict", None)
            if not callable(make_context):
                raise ValueError("frappe._dict is unavailable")
            details = get_item_details(make_context(args))
        except Exception:
            raise patient_write.StoreUnavailable() from None
        if not isinstance(details, dict):
            raise patient_write.StoreUnavailable()
        return details

    def _finance_verified_item_price(self, args, item, line, currency):
        """One native priced line, verified against the requested basis.

        Native pricing may resolve customer, date, UOM and packing-unit prices.
        This lane only accepts a result whose quantity, stock UOM, conversion
        factor, currency and rate equal the requested stock-UOM line and whose
        rate has no unverified discount or margin applied.
        """

        details = self._finance_get_item_details(args)
        raw_rate = self._finance_money(details.get("rate"))
        price_list_rate = self._finance_money(details.get("price_list_rate"))
        qty = self._finance_money(details.get("qty"))
        conversion_factor = self._finance_money(details.get("conversion_factor"))
        discount_amount = self._finance_money(details.get("discount_amount")) or 0.0
        discount_percentage = (
            self._finance_money(details.get("discount_percentage")) or 0.0
        )
        margin_rate = (
            self._finance_money(details.get("margin_rate_or_amount")) or 0.0
        )
        pricing_rules = details.get("pricing_rules")
        has_pricing_rule = bool(
            pricing_rules and pricing_rules not in ("[]", "null", "None")
        )
        uom = self._text_value(details.get("uom"))
        stock_uom = self._text_value(details.get("stock_uom"))
        priced_currency = self._text_value(details.get("currency"))
        expected_uom = item.get("stock_uom")
        tolerance = finance_contract.MONEY_TOLERANCE

        # The installed method leaves ``rate`` at zero when no pricing rule
        # rewrites it; the resolved price-list rate is then the line rate. Any
        # applied rule, discount or margin must still be refused as unverified.
        rate = raw_rate
        if (
            (rate is None or rate <= 0)
            and not has_pricing_rule
            and abs(discount_amount) <= tolerance
            and abs(discount_percentage) <= tolerance
            and abs(margin_rate) <= tolerance
        ):
            rate = price_list_rate
        if rate is not None:
            rate = self._finance_money_rounder(rate)
        if price_list_rate is not None:
            price_list_rate = self._finance_money_rounder(price_list_rate)
        verified = (
            rate is not None
            and rate > 0
            and price_list_rate is not None
            and price_list_rate > 0
            and abs(rate - price_list_rate) <= tolerance
            and abs(discount_amount) <= tolerance
            and abs(discount_percentage) <= tolerance
            and abs(margin_rate) <= tolerance
            and not has_pricing_rule
            and qty is not None
            and abs(qty - line["qty"]) <= tolerance
            and conversion_factor is not None
            and abs(conversion_factor - 1.0) <= tolerance
            and uom == expected_uom
            and stock_uom == expected_uom
            and (priced_currency is None or priced_currency == currency)
        )
        return {
            "rate": rate,
            "income_account": self._text_value(details.get("income_account")),
            "cost_center": self._text_value(details.get("cost_center")),
            "verified": verified,
        }

    def _finance_item(self, item_code):
        exists = False
        try:
            exists = bool(
                self.frappe.db.exists(finance_contract.ITEM_DOCTYPE, item_code)
            )
        except Exception:
            return {"exists": False, "denied": True}
        if not exists:
            return {"exists": False, "denied": False}
        if not self._finance_can_read_document(
            finance_contract.ITEM_DOCTYPE, item_code
        ):
            return {"exists": False, "denied": True}
        if not all(
            self._finance_field_readable(
                finance_contract.ITEM_DOCTYPE, field
            )
            for field in ("is_sales_item", "stock_uom")
        ):
            return {"exists": False, "denied": True}
        try:
            row = self.frappe.db.get_value(
                finance_contract.ITEM_DOCTYPE,
                item_code,
                ["is_sales_item", "stock_uom"],
                as_dict=True,
            )
        except Exception:
            row = None
        if row is None:
            return {"exists": False, "denied": False}
        get = getattr(row, "get", lambda key, default=None: default)
        return {
            "exists": True,
            "denied": False,
            "is_sales_item": bool(get("is_sales_item")),
            "stock_uom": self._text_value(get("stock_uom")),
        }

    def _finance_company_defaults(self, company):
        if not company:
            return {}
        try:
            row = self.frappe.db.get_value(
                finance_contract.COMPANY_DOCTYPE,
                company,
                [
                    "default_currency",
                    "default_receivable_account",
                    "default_income_account",
                    "cost_center",
                ],
                as_dict=True,
            )
        except Exception:
            row = None
        if row is None:
            return {}
        get = getattr(row, "get", lambda key, default=None: default)
        return {
            "default_currency": self._text_value(get("default_currency")),
            "default_receivable_account": self._text_value(
                get("default_receivable_account")
            ),
            "default_income_account": self._text_value(
                get("default_income_account")
            ),
            "cost_center": self._text_value(get("cost_center")),
        }

    def native_finance_invoice_detail(self, payload, discount_enabled=False):
        """Read the invoice decision fields through native pricing authority.

        Customer, Item and Company are read under the acting user's own
        document permission (loaded-document checks apply user-permission
        conditions). Item pricing is resolved by the installed ERPNext
        ``get_item_details`` method, so Cashier roles do not need Item Price or
        Price List DocPerm and no purchase price is exposed. The native result
        is accepted only when its quantity, stock UOM, conversion factor,
        currency and rate match this stock-UOM line and carry no unverified
        discount or margin. The company is exactly the framework's native
        session default; this lane never guesses a single installed company.
        Discounts remain unavailable.
        """

        try:
            company, currency = self._purchase_draft_company_currency()
            company_denied = bool(company) and not self._finance_can_read_document(
                finance_contract.COMPANY_DOCTYPE, company
            )
            defaults = (
                {} if company_denied else self._finance_company_defaults(company)
            )
            today = self.site_today()
            customer = payload["customer"]
            customer_exists = bool(
                self.frappe.db.exists(finance_contract.CUSTOMER_DOCTYPE, customer)
            )
            price_currency = None
            price_conversion = None
            price_conversion_unverified = False
            if company and currency:
                price_currency, price_conversion = (
                    self._finance_price_list_currency(
                        payload["selling_price_list"], company, today
                    )
                )
                price_conversion_unverified = (
                    price_conversion is None
                    or abs(price_conversion - 1.0)
                    > finance_contract.MONEY_TOLERANCE
                )

            prices = {}
            items = {}
            income_accounts = {}
            cost_centers = {}
            price_unverified = set()
            cost_center = ""
            for line in payload["items"]:
                code = line["item_code"]
                if code in items:
                    continue
                item = self._finance_item(code)
                items[code] = item
                if not item.get("exists") or item.get("denied") is True:
                    continue
                if (
                    not company
                    or not currency
                    or not price_currency
                    or price_currency != currency
                    or price_conversion_unverified
                ):
                    price_unverified.add(code)
                    continue
                args = {
                    "doctype": finance_contract.INVOICE_DOCTYPE,
                    "item_code": code,
                    "company": company,
                    "customer": customer,
                    "currency": currency,
                    "conversion_rate": 1.0,
                    "selling_price_list": payload["selling_price_list"],
                    "price_list": payload["selling_price_list"],
                    "transaction_date": today,
                    "posting_date": today,
                    "qty": line["qty"],
                    "uom": item.get("stock_uom"),
                    "stock_uom": item.get("stock_uom"),
                    "conversion_factor": 1.0,
                    "update_stock": finance_contract.PINNED_UPDATE_STOCK,
                    "is_pos": 0,
                }
                try:
                    priced = self._finance_verified_item_price(
                        args, item, line, currency
                    )
                except Exception:
                    price_unverified.add(code)
                    continue
                prices[code] = priced["rate"]
                income_accounts[code] = priced["income_account"] or ""
                if priced["cost_center"]:
                    cost_centers[code] = priced["cost_center"]
                    if not cost_center:
                        cost_center = priced["cost_center"]
                if priced["verified"] is not True:
                    price_unverified.add(code)

            if not cost_center:
                cost_center = defaults.get("cost_center") or ""
            return {
                "today": today,
                "company": company,
                "currency": currency,
                "company_denied": company_denied,
                "customer_exists": customer_exists,
                "customer_denied": customer_exists
                and not self._finance_can_read_document(
                    finance_contract.CUSTOMER_DOCTYPE, customer
                ),
                "price_currency": price_currency or "",
                "price_conversion_unverified": price_conversion_unverified,
                "prices": prices,
                "price_unverified": tuple(sorted(price_unverified)),
                "price_denied": False,
                "items": items,
                "receivable_account": (
                    defaults.get("default_receivable_account") or ""
                ),
                "income_accounts": income_accounts,
                "cost_centers": cost_centers,
                "cost_center": cost_center,
                "money_rounder": self._finance_money_rounder,
                "discount_available": False,
            }
        except Exception:
            raise patient_write.StoreUnavailable() from None

    def _finance_invoice_state(self, invoice):
        if not invoice:
            return {"exists": False}
        try:
            row = self.frappe.db.get_value(
                finance_contract.INVOICE_DOCTYPE,
                invoice,
                [
                    "docstatus",
                    "status",
                    "outstanding_amount",
                    "grand_total",
                    "customer",
                    "debit_to",
                ],
                as_dict=True,
            )
        except Exception:
            row = None
        if row is None:
            return {"exists": False}
        get = getattr(row, "get", lambda key, default=None: default)
        return {
            "exists": True,
            "docstatus": get("docstatus"),
            "status": self._text_value(get("status")),
            "outstanding_amount": self._finance_money(
                get("outstanding_amount")
            ),
            "grand_total": self._finance_money(get("grand_total")),
            "customer": self._text_value(get("customer")),
            "debit_to": self._text_value(get("debit_to")),
        }

    def native_finance_invoice_view(self, native_invoice_id):
        """Three-field invoice read under document and field rights.

        The document read permission is checked first. ``status`` must then
        exist at a readable permlevel and must not be masked for the current
        user; ``name`` and ``docstatus`` are standard columns read only after
        that check. No customer, item, quantity or amount is fetched here.
        ``None`` covers a denied document, a restricted or masked status, a
        malformed row and any adapter failure.
        """

        if (
            not isinstance(native_invoice_id, str)
            or not native_invoice_id.strip()
        ):
            return None
        try:
            frappe = self.frappe
            document = frappe.get_doc(
                finance_contract.INVOICE_DOCTYPE, native_invoice_id
            )
            if not frappe.has_permission(
                finance_contract.INVOICE_DOCTYPE,
                ptype="read",
                doc=document,
                user=frappe.session.user,
            ):
                return None
            if not self._finance_field_readable(
                finance_contract.INVOICE_DOCTYPE, "status"
            ):
                return None
        except Exception:
            return None
        name = self._text_value(getattr(document, "name", None))
        status = self._text_value(getattr(document, "status", None))
        docstatus = getattr(document, "docstatus", None)
        if not name or not status:
            return None
        if (
            not isinstance(docstatus, int)
            or isinstance(docstatus, bool)
            or docstatus not in (0, 1, 2)
        ):
            return None
        return {
            "invoice_id": name,
            "status": status,
            "docstatus": docstatus,
        }

    def native_finance_invoice_names(self, customer, limit):
        """Bounded, permission-aware invoice names for one readable Customer.

        ``frappe.get_list`` applies the framework's own permission filtering and
        permission-query conditions for the session user; ``get_all`` and raw
        SQL are deliberately never used on this discovery path. The customer
        filter and ``status`` are DocFields that can carry a permlevel or a
        mask, so both pass the current user's own field-level read check before
        the query is built. One row beyond the bound is requested, so an
        over-full page is reported as ``None`` rather than silently truncated.
        The caller still applies the document and field-level checks per record.
        """

        if (
            not isinstance(limit, int)
            or isinstance(limit, bool)
            or limit < 1
            or limit > 1000
        ):
            return None
        if not isinstance(customer, str) or not customer.strip():
            return None
        try:
            if not self._finance_field_readable(
                finance_contract.INVOICE_DOCTYPE, "status"
            ):
                return None
            if not self._finance_field_readable(
                finance_contract.INVOICE_DOCTYPE, "customer"
            ):
                return None
            rows = self.frappe.get_list(
                finance_contract.INVOICE_DOCTYPE,
                filters={"customer": customer},
                fields=["name"],
                order_by="modified desc, name asc",
                limit_page_length=limit + 1,
            )
        except Exception:
            return None
        if not isinstance(rows, (list, tuple)):
            return None
        if len(rows) > limit:
            return None
        names = []
        for row in rows:
            name = (
                row.get("name")
                if hasattr(row, "get")
                else getattr(row, "name", None)
            )
            name = self._text_value(name)
            if not name:
                return None
            names.append(name)
        return names

    def _finance_mode_of_payment(self, name, company):
        if not name:
            return {"exists": False, "account": "", "accepted": False}
        try:
            exists = bool(
                self.frappe.db.exists(
                    finance_contract.MODE_OF_PAYMENT_DOCTYPE, name
                )
            )
        except Exception:
            exists = False
        account = ""
        accepted = False
        if exists and company:
            try:
                account = self._text_value(
                    self.frappe.db.get_value(
                        finance_contract.MODE_OF_PAYMENT_ACCOUNT_DOCTYPE,
                        {"parent": name, "company": company},
                        "default_account",
                    )
                )
                mode = self.frappe.db.get_value(
                    finance_contract.MODE_OF_PAYMENT_DOCTYPE, name,
                    ["enabled", "type"], as_dict=True,
                )
                account_detail = self.frappe.db.get_value(
                    finance_contract.ACCOUNT_DOCTYPE, account,
                    ["company", "account_type", "is_group", "disabled"], as_dict=True,
                )
                required_type = {"Cash": "Cash", "Credit Card": "Bank"}.get(name)
                accepted = bool(
                    required_type and mode and account_detail
                    and mode.get("enabled") == 1
                    and mode.get("type") == required_type
                    and account_detail.get("company") == company
                    and account_detail.get("account_type") == required_type
                    and account_detail.get("is_group") == 0
                    and account_detail.get("disabled") == 0
                )
            except Exception:
                account = ""
        return {
            "exists": exists,
            "account": account,
            "accepted": accepted,
        }

    def _finance_payment_recorded(self, invoice):
        """True when a committed payment receipt already names this invoice."""

        try:
            records = self._ledger().committed_finance_receipts(
                limit=write_fence.MAX_RECEIPT_ENUMERATION,
                kind=finance_contract.PAYMENT_KIND,
            )
        except write_fence.EnumerationOverflow as exc:
            raise finance_contract.FinanceBudgetExhausted() from exc
        except write_fence.StoreUnavailable as exc:
            raise patient_write.StoreUnavailable() from exc
        except write_fence.FenceError as exc:
            raise patient_write.WriteUncertain() from exc
        for record in records:
            try:
                receipt = finance_contract.decode_receipt(record.receipt)
            except finance_contract.FinanceContractError:
                raise patient_write.WriteUncertain() from None
            if receipt.invoice == invoice:
                return True
        return False

    def native_finance_payment_detail(self, payload):
        """Read the pre-fence payment decision fields."""
        return self._native_finance_payment_detail(payload, include_legacy=True)

    def shared_sit_finance_payment_detail(self, payload):
        """Read payment fields without consulting the legacy fence."""
        return self._native_finance_payment_detail(payload, include_legacy=False)

    def _finance_caller_invoice_state(self, invoice):
        """Null caller-facing status and outstanding unless both are readable.

        Internal totals and postconditions keep the complete row. A caller who
        cannot read either field unmasked gets ``None`` here, so the existing
        payment refusal path decides rather than a settlement made from
        hidden values. Any probe failure fails closed.
        """

        try:
            readable = all(
                self._finance_field_readable(finance_contract.INVOICE_DOCTYPE, field)
                for field in ("status", "outstanding_amount")
            )
        except Exception:
            readable = False
        if readable:
            return invoice
        return {**invoice, "status": None, "outstanding_amount": None}

    def _native_finance_payment_detail(self, payload, *, include_legacy):
        try:
            company, _currency = self._purchase_company_currency()
            defaults = self._finance_company_defaults(company)
            invoice = self._finance_invoice_state(payload["invoice"])
            if not include_legacy:
                invoice = self._finance_caller_invoice_state(invoice)
            return {
                "today": self.site_today(),
                "company": company,
                "currency": self._text_value(
                    defaults.get("default_currency")
                ),
                "invoice": invoice,
                "mode": self._finance_mode_of_payment(
                    payload["mode_of_payment"], company
                ),
                "payment_exists": (
                    self._finance_payment_recorded(payload["invoice"])
                    if include_legacy else False
                ),
                "receivable_account": (
                    invoice.get("debit_to") or ""
                ),
            }
        except Exception:
            raise patient_write.StoreUnavailable() from None

    def lock_finance_invoice(self, invoice):
        """Lock the invoice as the first table read in the fresh transaction."""
        try:
            rows = self.frappe.db.sql(
                "SELECT name FROM `tabSales Invoice` FORCE INDEX (`PRIMARY`) "
                "WHERE name=%s FOR UPDATE",
                (invoice,),
            )
            if len(rows) != 1:
                raise patient_write.WriteUncertain()
        except Exception:
            raise patient_write.WriteUncertain() from None

    def finance_payment_lock_profile(self):
        """Inspect candidate MariaDB lock prerequisites before snapshot reset."""
        try:
            db = self.frappe.db
            session = db.sql(
                "SELECT @@version AS version, @@session.tx_isolation AS isolation, "
                "@@session.autocommit AS autocommit",
                as_dict=True,
            )
            if len(session) != 1:
                raise ValueError("session unavailable")
            state = session[0]
            if (
                "mariadb" not in str(state.get("version", "")).lower()
                or str(state.get("isolation", "")).upper().replace("_", "-") != "REPEATABLE-READ"
                or state.get("autocommit") != 0
            ):
                raise ValueError("unsupported transaction profile")
            for table in ("tabSales Invoice", "tabPayment Ledger Entry"):
                tables = db.sql(
                    "SELECT ENGINE FROM information_schema.TABLES "
                    "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=%s",
                    (table,), as_dict=True,
                )
                if len(tables) != 1 or str(tables[0].get("ENGINE", "")).lower() != "innodb":
                    raise ValueError("unsupported table engine")
            invoice_indexes = db.sql("SHOW INDEX FROM `tabSales Invoice`", as_dict=True)
            primary = [row for row in invoice_indexes if row.get("Key_name") == "PRIMARY"]
            if (
                len(primary) != 1
                or primary[0].get("Non_unique") != 0
                or primary[0].get("Seq_in_index") != 1
                or primary[0].get("Column_name") != "name"
                or primary[0].get("Sub_part") is not None
                or str(primary[0].get("Index_type", "")).upper() != "BTREE"
            ):
                raise ValueError("invoice primary index unavailable")
            indexes = db.sql("SHOW INDEX FROM `tabPayment Ledger Entry`", as_dict=True)
            grouped = {}
            for row in indexes:
                name = row.get("Key_name")
                if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_]+", name):
                    continue
                grouped.setdefault(name, []).append(row)
            selected = []
            for columns in (
                ("voucher_no", "voucher_type"),
                ("against_voucher_no", "against_voucher_type"),
            ):
                matches = []
                for name, rows in grouped.items():
                    rows = sorted(rows, key=lambda row: int(row.get("Seq_in_index") or 0))
                    if (
                        len(rows) == 2
                        and [row.get("Seq_in_index") for row in rows] == [1, 2]
                        and tuple(row.get("Column_name") for row in rows) == columns
                        and all(
                            row.get("Non_unique") == 1
                            and row.get("Sub_part") is None
                            and str(row.get("Index_type", "")).upper() == "BTREE"
                            and str(row.get("Ignored", "NO")).upper() == "NO"
                            for row in rows
                        )
                    ):
                        matches.append(name)
                if not matches:
                    raise ValueError("required full-width index missing")
                selected.append(sorted(matches)[0])
            return tuple(selected)
        except Exception:
            raise patient_write.WriteUncertain() from None

    def lock_finance_payment_ledger_ranges(self, invoice, profile):
        """Current-lock both complete PLE ranges after the invoice PK lock."""
        try:
            if (
                not isinstance(profile, tuple)
                or len(profile) != 2
                or any(not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_]+", name) for name in profile)
            ):
                raise ValueError("invalid verified index profile")
            for index, number_column, type_column in (
                (profile[0], "voucher_no", "voucher_type"),
                (profile[1], "against_voucher_no", "against_voucher_type"),
            ):
                rows = self.frappe.db.sql(
                    f"SELECT amount FROM `tabPayment Ledger Entry` FORCE INDEX (`{index}`) "
                    f"WHERE `{number_column}`=%s AND `{type_column}`=%s LIMIT 201 FOR UPDATE",
                    (invoice, finance_contract.INVOICE_DOCTYPE),
                )
                if len(rows) > 200:
                    raise ValueError("invoice ledger range exceeds bound")
        except Exception:
            raise patient_write.WriteUncertain() from None

    def native_finance_settlement_verified(self):
        """Release predicate: fail closed until installed acceptance is complete."""
        return False

    def payment_settlement_facts(
        self, invoice_name, mode_account, amount, allocation, mode_of_payment
    ):
        """Read settlement facts after caller locks invoice in fresh transaction.

        No write or lock is performed here. Missing or inconsistent facts refuse.
        This helper is not sufficient to authorize posting.
        """
        try:
            from erpnext.accounts.utils import QueryPaymentLedger

            frappe = self.frappe
            invoice = frappe.get_doc(finance_contract.INVOICE_DOCTYPE, invoice_name)
            if (
                invoice.name != invoice_name
                or invoice.docstatus != 1
                or not invoice.company
                or not invoice.customer
                or not invoice.debit_to
                or not mode_account
                or invoice.debit_to == mode_account
                or mode_of_payment not in finance_contract.ACCEPTED_PAYMENT_MODES
            ):
                return None
            currency = frappe.db.get_value("Company", invoice.company, "default_currency")
            if not currency or invoice.currency != currency or invoice.party_account_currency != currency:
                return None
            if Decimal(str(invoice.conversion_rate)) != Decimal(1):
                return None
            for account in (invoice.debit_to, mode_account):
                if (
                    frappe.db.get_value("Account", account, "company") != invoice.company
                    or frappe.db.get_value("Account", account, "account_currency") != currency
                ):
                    return None
            if (
                frappe.db.get_value("Account", invoice.debit_to, "account_type") != "Receivable"
                or frappe.db.get_value("Account", invoice.debit_to, "is_group") != 0
                or frappe.db.get_value("Account", invoice.debit_to, "disabled") != 0
            ):
                return None

            payment = frappe.get_doc({
                "doctype": finance_contract.PAYMENT_DOCTYPE,
                "company": invoice.company,
                "payment_type": "Receive",
                "party_type": "Customer",
                "party": invoice.customer,
                "paid_from": invoice.debit_to,
                "paid_to": mode_account,
                "paid_from_account_currency": currency,
                "paid_to_account_currency": currency,
            })
            reference = payment.append("references", {
                "reference_doctype": finance_contract.INVOICE_DOCTYPE,
                "reference_name": invoice_name,
            })
            precisions = {
                "invoice_outstanding": invoice.precision("outstanding_amount"),
                "paid_amount": payment.precision("paid_amount"),
                "received_amount": payment.precision("received_amount"),
                "allocated_amount": reference.precision("allocated_amount"),
                "reference_outstanding": reference.precision("outstanding_amount"),
            }
            if any(type(value) is not int or value < 0 or value > 18 for value in precisions.values()):
                return None
            if isinstance(amount, bool) or isinstance(allocation, bool):
                return None
            paid = Decimal(str(amount))
            allocated = Decimal(str(allocation))
            if not paid.is_finite() or not allocated.is_finite() or paid <= 0 or paid != allocated:
                return None
            for precision in precisions.values():
                if paid != paid.quantize(Decimal(1).scaleb(-precision)):
                    return None

            ple = frappe.qb.DocType(finance_contract.PAYMENT_LEDGER_DOCTYPE)
            rows = QueryPaymentLedger().get_voucher_outstandings(
                vouchers=[frappe._dict(voucher_type=finance_contract.INVOICE_DOCTYPE, voucher_no=invoice_name)],
                common_filter=[
                    ple.company == invoice.company,
                    ple.account_currency == currency,
                    ple.account == invoice.debit_to,
                    ple.party_type == "Customer",
                    ple.party == invoice.customer,
                ],
            )
            if not isinstance(rows, (list, tuple)) or len(rows) != 1:
                return None
            row = rows[0]
            if (
                row.get("voucher_type") != finance_contract.INVOICE_DOCTYPE
                or row.get("voucher_no") != invoice_name
                or row.get("account") != invoice.debit_to
                or row.get("party_type") != "Customer"
                or row.get("party") != invoice.customer
                or row.get("currency") != currency
                or row.get("outstanding") is None
                or row.get("outstanding_in_account_currency") is None
                or invoice.outstanding_amount is None
            ):
                return None
            precision = precisions["invoice_outstanding"]
            raw_ledger = Decimal(str(row["outstanding_in_account_currency"]))
            raw_company_ledger = Decimal(str(row["outstanding"]))
            raw_invoice = Decimal(str(invoice.outstanding_amount))
            ledger_balance = Decimal(str(frappe.utils.flt(row["outstanding_in_account_currency"], precision)))
            invoice_balance = Decimal(str(frappe.utils.flt(invoice.outstanding_amount, precision)))
            if not raw_company_ledger.is_finite() or raw_company_ledger != paid or not raw_ledger.is_finite() or raw_ledger != ledger_balance or not raw_invoice.is_finite() or raw_invoice != invoice_balance or not ledger_balance.is_finite() or ledger_balance <= 0 or ledger_balance != invoice_balance or paid != ledger_balance:
                return None
            return {
                "outstanding": ledger_balance,
                "currency": currency,
                "precisions": precisions,
                "receivable_account": invoice.debit_to,
                "mode_account": mode_account,
                "customer": invoice.customer,
                "company": invoice.company,
                "invoice": invoice_name,
                "mode_of_payment": mode_of_payment,
            }
        except Exception:
            return None

    def verify_full_payment_effects(self, payment_name, settlement_facts):
        """Verify scoped effects under caller's retained invoice lock.

        Read-only and fail-closed; does not authorize dispatch or commit.
        Facts must come from ``payment_settlement_facts`` in this transaction.
        Source reviewed: ERPNext 16.52.1. Same-currency, unit-rate Receive only;
        exact stored decimals, with invoice and payment/reference precision
        established by the pre-dispatch facts reader. This assumes native QPL
        returns one row even for zero balance, and native GL/PLE fields and
        signs match the pinned source. Installed behavior requires verification.
        """
        try:
            from erpnext.accounts.utils import QueryPaymentLedger

            frappe = self.frappe
            facts = settlement_facts
            invoice_name = facts["invoice"]
            company = facts["company"]
            currency = facts["currency"]
            customer = facts["customer"]
            receivable = facts["receivable_account"]
            mode_account = facts["mode_account"]
            amount = Decimal(str(facts["outstanding"]))
            if not amount.is_finite() or amount <= 0:
                return False

            def money(value):
                if value is None or isinstance(value, bool):
                    raise ValueError("missing money")
                result = Decimal(str(value))
                if not result.is_finite():
                    raise ValueError("invalid money")
                return result

            payment = frappe.get_doc(finance_contract.PAYMENT_DOCTYPE, payment_name)
            if (
                payment.name != payment_name
                or payment.docstatus != 1
                or payment.payment_type != "Receive"
                or payment.party_type != "Customer"
                or payment.party != customer
                or payment.company != company
                or payment.mode_of_payment != facts["mode_of_payment"]
                or (payment.reference_no or "") != facts["reference_no"]
                or (
                    facts["reference_no"]
                    and str(payment.reference_date) != str(facts["reference_date"])
                )
                or payment.paid_from != receivable
                or payment.paid_to != mode_account
                or payment.paid_from_account_currency != currency
                or payment.paid_to_account_currency != currency
                or any(money(getattr(payment, field)) != amount for field in (
                    "paid_amount", "received_amount", "base_paid_amount", "base_received_amount"
                ))
                or money(payment.unallocated_amount) != 0
                or money(payment.difference_amount) != 0
                or money(payment.source_exchange_rate) != 1
                or money(payment.target_exchange_rate) != 1
                or len(payment.references) != 1
            ):
                return False
            reference = payment.references[0]
            if (
                reference.reference_doctype != finance_contract.INVOICE_DOCTYPE
                or reference.reference_name != invoice_name
                or money(reference.allocated_amount) != amount
            ):
                return False

            filters = {"voucher_type": finance_contract.PAYMENT_DOCTYPE, "voucher_no": payment_name}
            gl_fields = [
                "voucher_type", "voucher_no", "company", "account", "account_currency",
                "debit", "credit", "debit_in_account_currency", "credit_in_account_currency",
                "party_type", "party", "against_voucher_type", "against_voucher", "is_cancelled",
            ]
            ple_fields = [
                "voucher_type", "voucher_no", "company", "account", "account_type",
                "account_currency", "party_type", "party", "against_voucher_type",
                "against_voucher_no", "amount", "amount_in_account_currency", "delinked",
            ]
            gl_rows = frappe.db.get_all(
                finance_contract.GL_ENTRY_DOCTYPE, filters=filters, fields=gl_fields, limit=201
            )
            ple_rows = frappe.db.get_all(
                finance_contract.PAYMENT_LEDGER_DOCTYPE, filters=filters, fields=ple_fields, limit=201
            )
            if not gl_rows or len(gl_rows) > 200 or not ple_rows or len(ple_rows) > 200:
                return False
            debit_total = credit_total = Decimal(0)
            for row in gl_rows:
                if (
                    row.get("voucher_type") != finance_contract.PAYMENT_DOCTYPE
                    or row.get("voucher_no") != payment_name
                    or row.get("company") != company
                    or row.get("account_currency") != currency
                    or row.get("is_cancelled") != 0
                ):
                    return False
                debit, credit = money(row.get("debit")), money(row.get("credit"))
                if debit < 0 or credit < 0:
                    return False
                if (
                    money(row.get("debit_in_account_currency")) != debit
                    or money(row.get("credit_in_account_currency")) != credit
                ):
                    return False
                if row.get("account") == mode_account:
                    if credit != 0:
                        return False
                    debit_total += debit
                elif row.get("account") == receivable:
                    if (
                        debit != 0
                        or row.get("party_type") != "Customer"
                        or row.get("party") != customer
                        or row.get("against_voucher_type") != finance_contract.INVOICE_DOCTYPE
                        or row.get("against_voucher") != invoice_name
                    ):
                        return False
                    credit_total += credit
                else:
                    return False
            if debit_total != amount or credit_total != amount:
                return False
            ple_total = ple_account_total = Decimal(0)
            for row in ple_rows:
                if (
                    row.get("voucher_type") != finance_contract.PAYMENT_DOCTYPE
                    or row.get("voucher_no") != payment_name
                    or row.get("company") != company
                    or row.get("account") != receivable
                    or row.get("account_type") != "Receivable"
                    or row.get("account_currency") != currency
                    or row.get("party_type") != "Customer"
                    or row.get("party") != customer
                    or row.get("against_voucher_type") != finance_contract.INVOICE_DOCTYPE
                    or row.get("against_voucher_no") != invoice_name
                    or row.get("delinked") != 0
                ):
                    return False
                company_amount = money(row.get("amount"))
                account_amount = money(row.get("amount_in_account_currency"))
                if company_amount >= 0 or account_amount >= 0:
                    return False
                ple_total += company_amount
                ple_account_total += account_amount
            if ple_total != -amount or ple_account_total != -amount:
                return False

            invoice = frappe.get_doc(finance_contract.INVOICE_DOCTYPE, invoice_name)
            if (
                invoice.name != invoice_name
                or invoice.docstatus != 1
                or invoice.status != "Paid"
                or invoice.company != company
                or invoice.customer != customer
                or invoice.debit_to != receivable
                or invoice.currency != currency
                or invoice.party_account_currency != currency
                or money(invoice.outstanding_amount) != 0
            ):
                return False
            ple = frappe.qb.DocType(finance_contract.PAYMENT_LEDGER_DOCTYPE)
            rows = QueryPaymentLedger().get_voucher_outstandings(
                vouchers=[frappe._dict(voucher_type=finance_contract.INVOICE_DOCTYPE, voucher_no=invoice_name)],
                common_filter=[
                    ple.company == company, ple.account_currency == currency,
                    ple.account == receivable, ple.party_type == "Customer", ple.party == customer,
                ],
            )
            if not isinstance(rows, (list, tuple)) or len(rows) != 1:
                return False
            row = rows[0]
            return (
                row.get("voucher_type") == finance_contract.INVOICE_DOCTYPE
                and row.get("voucher_no") == invoice_name
                and row.get("account") == receivable
                and row.get("party_type") == "Customer"
                and row.get("party") == customer
                and row.get("currency") == currency
                and money(row.get("outstanding")) == 0
                and money(row.get("outstanding_in_account_currency")) == 0
            )
        except Exception:
            return False

    def _finance_counts(self):
        vouchers = (
            finance_contract.INVOICE_DOCTYPE,
            finance_contract.PAYMENT_DOCTYPE,
        )
        return {
            "gl_rows": int(
                self.frappe.db.count(
                    finance_contract.GL_ENTRY_DOCTYPE,
                    filters={"voucher_type": ("in", list(vouchers))},
                )
            ),
            "ple_rows": int(
                self.frappe.db.count(
                    finance_contract.PAYMENT_LEDGER_DOCTYPE,
                    filters={"voucher_type": ("in", list(vouchers))},
                )
            ),
            "sle_rows": int(
                self.frappe.db.count(
                    finance_contract.STOCK_LEDGER_DOCTYPE,
                    filters={"voucher_type": ("in", list(vouchers))},
                )
            ),
        }

    def native_finance_baseline(self, kind, invoice=None):
        """Pre-fence GL, Payment Ledger, Stock Ledger and invoice baselines."""

        if kind not in finance_contract.FINANCE_KINDS:
            raise patient_write.WriteUncertain()
        try:
            counts = self._finance_counts()
            state = self._finance_invoice_state(invoice) if invoice else {}
            return {
                **counts,
                "invoice_outstanding": state.get("outstanding_amount"),
                "invoice_status": state.get("status"),
            }
        except Exception:
            raise patient_write.WriteUncertain() from None

    def create_and_submit_native_sales_invoice(self, prepared):
        """One invoice unit: insert, then submit the installed document."""

        try:
            rows = []
            for line in prepared["items"]:
                rows.append(
                    {
                        "item_code": line["item_code"],
                        "qty": line["qty"],
                        "rate": line["rate"],
                        "amount": line["amount"],
                        "price_list_rate": line.get("price_list_rate")
                        or line["rate"],
                        "uom": line.get("uom"),
                        "stock_uom": line.get("stock_uom") or line.get("uom"),
                        "income_account": line["income_account"],
                        "cost_center": line["cost_center"],
                    }
                )
            document = {
                "doctype": finance_contract.INVOICE_DOCTYPE,
                "customer": prepared["customer"],
                "company": prepared["company"],
                "currency": prepared["currency"],
                "conversion_rate": prepared.get("conversion_rate") or 1.0,
                "selling_price_list": prepared["selling_price_list"],
                "due_date": prepared["due_date"],
                "posting_date": prepared["posting_date"],
                "update_stock": finance_contract.PINNED_UPDATE_STOCK,
                "debit_to": prepared["debit_to"],
                "cost_center": prepared["cost_center"],
                "taxes": [],
                "items": rows,
            }
            deductions = prepared.get("deductions") or ()
            if deductions:
                document["deductions"] = [
                    dict(row) for row in deductions
                ]
            invoice = self.frappe.get_doc(document)
            invoice.insert()
            invoice.submit()
            return self._text_value(invoice.name)
        except Exception:
            raise patient_write.WriteUncertain() from None

    def create_native_payment_entry(self, prepared):
        """One ``Payment Entry`` Receive with the server-built allocation."""

        stage = "insert"
        try:
            references = []
            for row in prepared["references"]:
                references.append(
                    {
                        "reference_doctype": row["reference_doctype"],
                        "reference_name": row["reference_name"],
                        "allocated_amount": row["allocated_amount"],
                        "outstanding_amount": row.get("outstanding_amount"),
                        "total_amount": row.get("total_amount"),
                    }
                )
            document = {
                "doctype": finance_contract.PAYMENT_DOCTYPE,
                "payment_type": "Receive",
                "party_type": "Customer",
                "party": prepared["party"],
                "company": prepared["company"],
                "paid_from": prepared["paid_from"],
                "paid_to": prepared["paid_to"],
                "paid_amount": prepared["paid_amount"],
                "received_amount": prepared["received_amount"],
                "source_exchange_rate": prepared.get("source_exchange_rate")
                or 1.0,
                "target_exchange_rate": prepared.get("target_exchange_rate")
                or 1.0,
                "posting_date": prepared["posting_date"],
                "reference_no": prepared.get("reference_no") or "",
                "reference_date": prepared["reference_date"],
                "mode_of_payment": prepared["mode_of_payment"],
                "references": references,
            }
            if prepared["mode_of_payment"] == "Wire Transfer":
                document["bank_account"] = prepared["bank_account"]
            payment = self.frappe.get_doc(document)
            payment.insert()
            stage = "submit"
            payment.submit()
            return self._text_value(payment.name)
        except Exception as exc:
            raise NativePaymentUncertain(stage, exc) from None

    def _finance_gl_rows(self, doctype, reference):
        rows = self.frappe.db.get_all(
            finance_contract.GL_ENTRY_DOCTYPE,
            filters={"voucher_type": doctype, "voucher_no": reference},
            fields=["account", "debit", "credit"],
            limit=200,
        ) or ()
        return [
            {
                "account": self._text_value(
                    getattr(row, "get", lambda key, default=None: default)(
                        "account"
                    )
                ),
                "debit": getattr(row, "get", lambda key, default=None: default)(
                    "debit"
                )
                or 0.0,
                "credit": getattr(row, "get", lambda key, default=None: default)(
                    "credit"
                )
                or 0.0,
            }
            for row in rows
        ]

    def _finance_payment_facts(self, reference, expected, baseline):
        """Closed-world re-read: payment state, GL classification, invoice delta."""

        if not isinstance(baseline, dict) or not isinstance(expected, dict):
            raise patient_write.WriteUncertain()
        try:
            row = self.frappe.db.get_value(
                finance_contract.PAYMENT_DOCTYPE,
                reference,
                ["docstatus", "payment_type", "paid_amount"],
                as_dict=True,
            )
            if row is None:
                raise patient_write.WriteUncertain()
            get = getattr(row, "get", lambda key, default=None: default)
            gl_rows = self._finance_gl_rows(
                finance_contract.PAYMENT_DOCTYPE, reference
            )
            unexpected = finance_contract.payment_gl_unexpected(
                gl_rows, expected
            )
            counts = self._finance_counts()
            invoice_after = self._finance_invoice_state(expected.get("invoice"))
            before_value = self._finance_money(
                baseline.get("invoice_outstanding")
            ) or 0.0
            after_value = self._finance_money(
                invoice_after.get("outstanding_amount")
            ) or 0.0
            return {
                "doctype": finance_contract.PAYMENT_DOCTYPE,
                "docstatus": get("docstatus"),
                "gl_rows": counts["gl_rows"]
                - int(baseline.get("gl_rows") or 0),
                "ple_rows": counts["ple_rows"]
                - int(baseline.get("ple_rows") or 0),
                "unexpected_gl_rows": unexpected,
                "allocated": self._finance_money(get("paid_amount")),
                "outstanding_delta": round(after_value - before_value, 2),
                "outstanding_after": round(after_value, 2),
                "invoice_status": invoice_after.get("status"),
            }
        except patient_write.WriteUncertain:
            raise
        except Exception:
            raise patient_write.WriteUncertain() from None

    def _finance_permission_filtered_rows(self, doctype, filters, fields, limit):
        """Read ledger rows through the user's own native read permission."""

        try:
            if self.frappe.has_permission(
                doctype, ptype="read", user=self.frappe.session.user
            ) is not True:
                return None
            rows = self.frappe.get_list(
                doctype,
                filters=filters,
                fields=fields,
                order_by="name asc",
                limit_page_length=limit,
            )
        except Exception:
            return None
        if not isinstance(rows, (list, tuple)):
            return None
        return list(rows)

    def native_finance_invoice_posted_facts(self, reference, expected):
        """Read the actual submitted invoice and its posted effects.

        Runs before the caller's commit. The document is loaded and re-checked
        under the acting user's own read permission (so user-permission row
        conditions apply), and every field this comparison uses must be at a
        readable, unmasked permlevel. GL, Payment Ledger and Stock Ledger rows
        are read through permission-filtered ``get_list``; a denied or unreadable
        ledger refuses the verification instead of claiming success.
        """

        if not isinstance(reference, str) or not reference.strip():
            return None
        if not isinstance(expected, dict):
            return None
        try:
            frappe = self.frappe
            document = frappe.get_doc(
                finance_contract.INVOICE_DOCTYPE, reference
            )
            if not frappe.has_permission(
                finance_contract.INVOICE_DOCTYPE,
                ptype="read",
                doc=document,
                user=frappe.session.user,
            ):
                return None
            for field in (
                "status",
                "currency",
                "grand_total",
                "net_total",
                "outstanding_amount",
                "update_stock",
            ):
                if not self._finance_field_readable(
                    finance_contract.INVOICE_DOCTYPE, field
                ):
                    return None

            gl_rows = self._finance_permission_filtered_rows(
                finance_contract.GL_ENTRY_DOCTYPE,
                {
                    "voucher_type": finance_contract.INVOICE_DOCTYPE,
                    "voucher_no": reference,
                },
                ["account", "debit", "credit"],
                int(expected.get("gl_rows_max", expected["gl_rows"])) + 1,
            )
            if gl_rows is None:
                return None
            debit_by_account, credit_by_account, unexpected = (
                finance_contract.invoice_gl_accounts(gl_rows, expected)
            )
            debit_total = sum(debit_by_account.values())
            credit_total = sum(credit_by_account.values())
            ple_rows = self._finance_permission_filtered_rows(
                finance_contract.PAYMENT_LEDGER_DOCTYPE,
                {
                    "voucher_type": finance_contract.INVOICE_DOCTYPE,
                    "voucher_no": reference,
                },
                ["name"],
                2,
            )
            if ple_rows is None:
                return None

            return {
                "doctype": finance_contract.INVOICE_DOCTYPE,
                "docstatus": getattr(document, "docstatus", None),
                "status": self._text_value(getattr(document, "status", None)),
                "currency": self._text_value(
                    getattr(document, "currency", None)
                ),
                "grand_total": self._finance_money(
                    getattr(document, "grand_total", None)
                ),
                "net_total": self._finance_money(
                    getattr(document, "net_total", None)
                ),
                "outstanding_amount": self._finance_money(
                    getattr(document, "outstanding_amount", None)
                ),
                "update_stock": getattr(document, "update_stock", None),
                "gl_rows": len(gl_rows),
                "debit_total": round(debit_total, 2),
                "credit_total": round(credit_total, 2),
                "unexpected_gl_rows": unexpected,
                "gl_accounts": {
                    "debit": debit_by_account,
                    "credit": credit_by_account,
                },
                # No Stock Ledger Entry read: Cashier has no native SLE permission
                # and a Sales Invoice is pinned to update_stock=0. The posted
                # document's own update_stock is verified instead.
                "sle_rows": None,
                "sle_verified": False,
                "ple_rows": len(ple_rows),
            }
        except Exception:
            return None

    def native_finance_payment_facts(self, reference, expected, baseline):
        return self._finance_payment_facts(reference, expected, baseline)

    # -- finance fence, receipts and acknowledgement -----------------------

    def list_committed_finance_receipts(
        self, limit, kind=None, operation_key=None
    ):
        ledger = self._ledger()
        try:
            return ledger.committed_finance_receipts(
                limit=limit, kind=kind, operation_key=operation_key
            )
        except write_fence.EnumerationOverflow as exc:
            raise finance_contract.FinanceBudgetExhausted() from exc
        except write_fence.StoreUnavailable as exc:
            raise patient_write.StoreUnavailable() from exc
        except write_fence.FenceError as exc:
            raise patient_write.WriteUncertain() from exc

    def acknowledge_finance_write(
        self, secret, actor, kind, operation_key, ack_token
    ):
        if kind not in write_fence.FINANCE_OPERATION_KINDS:
            return "invalid"
        ledger = self._ledger()
        try:
            record = ledger.lookup(
                actor=actor, kind=kind, operation_key=operation_key
            )
        except write_fence.StoreUnavailable as exc:
            raise patient_write.StoreUnavailable() from exc
        except write_fence.FenceError as exc:
            raise patient_write.WriteUncertain() from exc
        if (
            record is None
            or record.state != write_fence.COMMITTED
            or not record.receipt
        ):
            return "invalid"
        expected = finance_contract.ack_token(
            secret, self.site, actor, kind, operation_key, record.receipt
        )
        if not hmac.compare_digest(expected, ack_token):
            return "invalid"
        try:
            return ledger.acknowledge_barrier(
                actor=actor,
                kind=kind,
                operation_key=operation_key,
                ack_receipt="ack:" + expected,
            )
        except write_fence.StoreUnavailable as exc:
            raise patient_write.StoreUnavailable() from exc
        except write_fence.FenceError as exc:
            raise patient_write.WriteUncertain() from exc

    @contextmanager
    def finance_payment_lease(self, actor, kind, operation_key, payload_digest):
        if kind != finance_contract.PAYMENT_KIND:
            raise patient_write.WriteUncertain()
        try:
            with self._ledger().lease(
                actor=actor,
                kind=kind,
                operation_key=operation_key,
                payload_digest=payload_digest,
            ) as lease:
                yield EncounterWriteLease(lease)
        except write_fence.OperationLocked as exc:
            raise patient_write.WriteLocked() from exc
        except write_fence.SiteLocked as exc:
            raise patient_write.WriteLocked() from exc
        except write_fence.OperationConflict as exc:
            raise patient_write.WriteConflict() from exc
        except write_fence.StoreUnavailable as exc:
            raise patient_write.StoreUnavailable() from exc
        except write_fence.FenceError as exc:
            raise patient_write.WriteUncertain() from exc

    def owner_role_choices(self, role_map, create=False, *, effective_edit=False):
        """Return explicitly approved staff roles, or None on any drift."""
        from clinic_ui.core.owner_clinic_role_assignment import PROTECTED_ROLE_NAMES
        from clinic_ui.core.patient_registration_roles import (
            ORDINARY_RECEPTION_CREATOR_ROLE, ORDINARY_RECEPTION_EDITOR_ROLE, ORDINARY_RECEPTION_READER_ROLE,
        )
        from clinic_ui.runtime.staff_maintainer import ACCOUNTING_ROLE, ROLE as CLINICAL_MASTER_MAINTAINER
        from clinic_ui.runtime.staff_access import (
            MGR_ADM_GENERIC_ROLES, REC_HEALTHCARE_ADMINISTRATOR,
            mgr_adm_role_assignable, rec_healthcare_administrator_assignable,
        )
        from clinic_ui.runtime.staff_creation_freshness import (
            staff_role_catalog_impersonation_safe, staff_role_edit_native_effects_safe,
        )

        try:
            prefix = "clinic_ui_owner_staff_create" if create else "clinic_ui_owner_role_edit"
            if self.setting(prefix + "_enabled") is not True:
                return None
            if self.setting(prefix + "_site") != self.site:
                return None
            if create and self.setting("clinic_ui_owner_staff_create_hooks_reviewed_site") != self.site:
                return None
            mapping = self.setting("clinic_ui_owner_assignable_roles")
            generic = create or effective_edit
            allowed_codes = {"REC", "CAS", "PHA", *MGR_ADM_GENERIC_ROLES} if generic else {"REC", "CAS"}
            if not isinstance(mapping, dict) or not mapping or not set(mapping) <= allowed_codes:
                return None
            supplements = {role.casefold() for role in (
                ORDINARY_RECEPTION_CREATOR_ROLE, ORDINARY_RECEPTION_EDITOR_ROLE,
                ORDINARY_RECEPTION_READER_ROLE, CLINICAL_MASTER_MAINTAINER,
                ACCOUNTING_ROLE,
            )}
            mgr_adm_names = {role.casefold() for role in MGR_ADM_GENERIC_ROLES.values()}
            blocked = {"all", "guest", "desk user", "healthcare administrator"}
            if generic:
                blocked.update({"system manager", "administrator", "workspace manager", "stock manager"})
            if create:
                blocked.update(role.casefold() for role in PROTECTED_ROLE_NAMES)
            # Check assignable lanes before filtering obsolete CAS entries.
            if generic and "PHA" in mapping and any(
                isinstance(role, str) and role.casefold() == "stock manager"
                for code, roles in mapping.items() if code != "PHA" and isinstance(roles, list)
                for role in roles
            ):
                return None
            names = []
            qualified_cashier = None
            for code, roles in mapping.items():
                if (not isinstance(roles, list) or not roles
                    or any(isinstance(role, str) and role.strip().casefold() in supplements for role in roles)
                    or (code == "PHA" and roles != ["Stock Manager"])
                    or (code in MGR_ADM_GENERIC_ROLES and not mgr_adm_role_assignable(self, role_map, code))):
                    return None
                if create and code == "CAS" and roles != ["Clinic Cashier"]:
                    continue
                for role in roles:
                    if create and role == "Accounts User":
                        continue
                    cas_cashier = generic and code == "CAS" and roles == ["Clinic Cashier"]
                    if generic and isinstance(role, str) and role.casefold() == "clinic cashier" and (
                        not cas_cashier
                    ):
                        continue
                    pha_stock_manager = generic and code == "PHA" and role == "Stock Manager"
                    rec_healthcare_admin = (
                        generic and code == "REC" and role == REC_HEALTHCARE_ADMINISTRATOR
                        and rec_healthcare_administrator_assignable(self, role_map)
                    )
                    if (
                        not isinstance(role, str) or not is_valid_text(role, 140)
                        or role != role.strip()
                        or role not in role_map.get(code, ())
                        or (generic and role.casefold() in mgr_adm_names and code not in MGR_ADM_GENERIC_ROLES)
                        or ((create or pha_stock_manager or cas_cashier) and any(
                            sum(isinstance(name, str) and name.casefold() == role.casefold()
                                for names in catalog.values() if isinstance(names, (tuple, list))
                                for name in names) != 1
                            for catalog in (mapping, role_map)
                        ))
                        or role in names
                        or (role.casefold() in blocked and not (pha_stock_manager or rec_healthcare_admin))
                        or (not generic and any(
                            word in role.casefold() for word in ("admin", "manager", "system")
                        ))
                    ):
                        return None
                    if cas_cashier and effective_edit and not create:
                        qualified_cashier = self._qualified_owner_cashier_role()
                        continue
                    role_doc = self.frappe.get_doc("Role", role)
                    role_doc.check_permission("read")
                    if not self._fields_readable(self.frappe.get_meta("Role"), ("disabled", "desk_access")):
                        return None
                    if (
                        getattr(role_doc, "name", None) != role
                        or getattr(role_doc, "disabled", None) != 0
                        or getattr(role_doc, "desk_access", None) != 1
                    ):
                        return None
                    permission_tables = () if effective_edit and not create else ("DocPerm", "Custom DocPerm")
                    for doctype in permission_tables:
                        targets = ("User", "Role", "Role Profile", "User Permission",
                                   "DocPerm", "Custom DocPerm", "Server Script")
                        if create:
                            targets += ("System Settings", "Customize Form", "Property Setter",
                                        "Custom Field", "Client Script", "Web Form")
                        for target in targets:
                            for permission in ("write", "create", "delete", "share", "submit", "cancel", "amend"):
                                if self.frappe.db.exists(
                                    doctype,
                                    {"role": role, "parent": target, permission: 1},
                                ):
                                    return None
                    names.append(role)
            if create and names and not staff_role_edit_native_effects_safe(self.frappe, names):
                return None
            if not staff_role_catalog_impersonation_safe(self.frappe, names):
                return None
            if qualified_cashier:
                names.append(qualified_cashier)
            return tuple(sorted(names))
        except Exception:
            return None

    def owner_cashier_create_role(self, role_map):
        """Prove the exact dedicated CAS role is site-mapped and safely enabled."""
        role = "Clinic Cashier"
        try:
            mapping = self.setting("clinic_ui_owner_assignable_roles")
            if (
                self.setting("clinic_ui_owner_staff_create_enabled") is not True
                or self.setting("clinic_ui_owner_staff_create_site") != self.site
                or self.setting("clinic_ui_owner_staff_create_hooks_reviewed_site") != self.site
                or not isinstance(mapping, dict)
                or mapping.get("CAS") != [role]
                or not isinstance(role_map, dict)
                or any(
                    not isinstance(code, str)
                    or not isinstance(values, (tuple, list))
                    or any(not isinstance(value, str) or not value for value in values)
                    for code, values in role_map.items()
                )
                or role not in role_map.get("CAS", ())
                or any(
                    role in values
                    for code, values in role_map.items()
                    if code != "CAS" and isinstance(values, (tuple, list, set, frozenset))
                )
                or self.owner_role_choices(role_map, create=True) is None
            ):
                return None
            return self._qualified_owner_cashier_role()
        except Exception:
            return None

    def _qualified_owner_cashier_role(self):
        """Prove native Cashier metadata and effects independent of create settings."""
        from clinic_ui.runtime.staff_creation_freshness import (
            staff_role_catalog_impersonation_safe, staff_role_edit_native_effects_safe,
        )

        role = "Clinic Cashier"
        try:
            role_doc = self.frappe.get_doc("Role", role)
            role_doc.check_permission("read")
            if (
                getattr(role_doc, "name", None) != role
                or type(getattr(role_doc, "disabled", None)) is not int
                or role_doc.disabled != 0
                or type(getattr(role_doc, "desk_access", None)) is not int
                or role_doc.desk_access != 1
                or type(getattr(role_doc, "is_custom", None)) is not int
                or role_doc.is_custom != 1
                or not self._fields_readable(
                    self.frappe.get_meta("Role"),
                    ("disabled", "desk_access", "is_custom"),
                )
            ):
                return None
            targets = (
                "User", "Role", "Role Profile", "User Permission", "DocPerm",
                "Custom DocPerm", "Server Script", "System Settings",
                "Customize Form", "Property Setter", "Custom Field",
                "Client Script", "Web Form",
            )
            for doctype in ("DocPerm", "Custom DocPerm"):
                for target in targets:
                    for permission in (
                        "write", "create", "delete", "share", "submit",
                        "cancel", "amend",
                    ):
                        if self.frappe.db.exists(
                            doctype,
                            {"role": role, "parent": target, permission: 1},
                        ):
                            return None
            from clinic_ui.core import owner_clinic_role_assignment as assignment

            native_rows = []
            rows = self.frappe.permissions.get_all_perms(role)
            if (
                not staff_role_edit_native_effects_safe(self.frappe, (role,))
                or not staff_role_catalog_impersonation_safe(self.frappe, (role,), snapshot={role: rows})
            ):
                return None
            for row in rows:
                values = assignment.native_permission_mapping(row)
                if not isinstance(values, dict) or values.get("role") != role:
                    return None
                parent = values.get("parent", values.get("doctype"))
                if not isinstance(parent, str) or not parent:
                    return None
                rights = self.frappe.permissions.get_rights(parent)
                normalized = assignment.normalize_native_permission_row(
                    role, values, rights
                )
                if normalized is None:
                    return None
                native_rows.append(normalized)
            effective = assignment.effective_role_definition(role, native_rows)
            base_permissions = {
                "Company": {"read"},
                "Sales Invoice": {"read"},
            }
            # Accept both exact definitions during the Customer Read rollout.
            if effective not in (base_permissions, {**base_permissions, "Customer": {"read"}}):
                return None
            return role
        except Exception:
            return None

    def owner_staff_create_authorized(self, actor):
        """Require native create/read authority and fields used by readback."""
        try:
            return (
                self.frappe.has_permission("User", ptype="create", user=actor) is True
                and self.frappe.has_permission("User", ptype="read", user=actor) is True
                and self._fields_readable(self.frappe.get_meta("User"),
                                          ("email", "roles", "enabled", "user_type"))
                and self._fields_readable(self.frappe.get_meta("Has Role"),
                                          ("role",), parenttype="User")
            )
        except Exception:
            return False

    @staticmethod
    def owner_staff_cashier_assignment_allowed(roles, strict_roles=None):
        if not isinstance(roles, (list, tuple)):
            return False
        if strict_roles is None or "Clinic Cashier" not in roles:
            return True
        return (
            strict_roles == ("Clinic Cashier",)
            and tuple(roles) == ("Clinic Cashier",)
        )

    @staticmethod
    def owner_staff_roles_match(roles, strict_roles):
        if (
            not isinstance(roles, (list, tuple))
            or any(not isinstance(role, str) or not role for role in roles)
            or len(roles) != len(set(roles))
        ):
            return False
        return (
            isinstance(strict_roles, (list, tuple))
            and bool(strict_roles)
            and all(isinstance(role, str) and role for role in strict_roles)
            and len(strict_roles) == len(set(strict_roles))
            and set(roles) == set(strict_roles)
            and len(roles) == len(strict_roles)
        )

    @staticmethod
    def owner_staff_creation_matches(doc, email, roles, *, strict_roles):
        """Validate the native User readback before claiming creation success."""
        if (
            getattr(doc, "enabled", None) != 1
            or getattr(doc, "email", None) != email
            or getattr(doc, "user_type", None) != "System User"
            or not Gateway.owner_staff_roles_match(roles, strict_roles)
        ):
            return False
        return True

    def staff_create_stock_ready(self):
        """Verify the reviewed stock User and Document sources and controller."""
        import hashlib
        import inspect
        try:
            from frappe.core.doctype.user.user import User
            from frappe.model.document import Document, get_controller

            expected = (
                (User, "9b8cef481ac0508fcc14fc57fd7d30b2ebc717e2ad631ed6da668ba07b02dd9b"),
                (Document, "4c1bf95413517c7deed5ae2edd24a38cadf0e21869e0710c80ad62aaada459b3"),
            )
            for cls, digest in expected:
                with open(inspect.getfile(cls), "rb") as source:
                    if hashlib.sha256(source.read()).hexdigest() != digest:
                        return False
            return get_controller("User") is User
        except Exception:
            return False

    def staff_practitioner_link_deployment_ready(self):
        """Block this distinct write closure until independently qualified."""
        # Existing per-site reviews do not cover the full User insert plus
        # practitioner save, grant insert, automation and change controls.
        return False

    def staff_practitioner_link_stock_ready(self, site, conf, connection, *, actor, sid, writer_current):
        """Compose this writer's observations, not deployment qualification."""
        from clinic_ui.runtime.owner_assignment_automation import configured_linked_creation_automation_safe
        from clinic_ui.runtime.owner_assignment_site_policy import (
            _observe_linked_creation_hooks, attest_linked_creation_storage,
        )

        f = self.frappe
        return (
            is_valid_text(site) and site == site.strip()
            and conf.get("clinic_ui_owner_doctor_finish_reuse_hooks_reviewed_site") == site
            and attest_linked_creation_storage(f, site, conf, connection)
            and writer_current()
            and _observe_linked_creation_hooks(f)
            and writer_current()
            and configured_linked_creation_automation_safe(f, connection, actor=actor, sid=sid)
            and writer_current()
        )

    def owner_staff_create(self, body, actor, *, sid, strict_roles=None, practitioner_link=None,
                           reauthorize=None, system_manager_workspace=None):
        """Create only against the reviewed stock native User insertion path."""
        from clinic_ui.runtime.staff_access import SYSTEM_MANAGER, system_manager_allowed
        from clinic_ui.runtime.staff_creation_freshness import staff_creation_current, staff_direct_role_count_valid
        from frappe.utils import validate_email_address

        link = None
        if practitioner_link is not None:
            from clinic_ui.endpoints import staff_practitioner_link as link

            if type(practitioner_link) is not link.PractitionerLinkIntent or strict_roles is not None:
                return self.respond_write(422, {"code": "VALIDATION"})
        roles = body.get("roles") if isinstance(body, dict) else None
        if not self.owner_staff_cashier_assignment_allowed(roles, strict_roles):
            return self.respond_write(422, {"code": "VALIDATION"})
        if not self.owner_staff_roles_match(roles, roles if strict_roles is None else strict_roles):
            return self.respond_write(422, {"code": "VALIDATION"})
        roles = tuple(roles)
        email = body["email"].strip().lower()
        if (len(email) > 140 or email.count("@") != 1 or "," in email
            or validate_email_address(email) != email):
            return self.respond_write(422, {"code": "VALIDATION"})
        elevated = system_manager_workspace is not None
        if elevated and (link or strict_roles is not None or reauthorize is None):
            self.deny()
        native_roles = (*roles, SYSTEM_MANAGER) if elevated else roles
        if not staff_direct_role_count_valid(native_roles):
            return self.respond_write(422, {"code": "VALIDATION"})

        def require_authority(*, lock=False):
            if link:
                link.require_create_authority(self, actor, sid, roles)
                return
            if (
                self.frappe.session.user != actor or self.frappe.session.sid != sid
                or not staff_allowed(self, "create", fields=_STAFF_CREATE_FIELDS, roles=roles)
                or (elevated and (
                    email == actor or self._staff_system_manager_owner(email)
                    or not system_manager_allowed(
                        self, actor, sid, system_manager_workspace, self._staff_role_map(),
                        create=True, lock=lock,
                    )
                ))
            ):
                self.deny()

        transaction = None

        def veto(status, code):
            if transaction is not None:
                try:
                    self.rollback()
                finally:
                    self.strip_message_channels()
            return self.respond_write(status, {"code": code})

        try:
            if link:
                from clinic_ui.runtime.owner_assignment_site_policy import (
                    _linked_scope_matches, _selected_database_matches,
                )

                if not self.staff_practitioner_link_deployment_ready():
                    self.deny()
                f = self.frappe
                site, db_binding, session_binding = self.site, f.db, f.session
                # Frappe's module bindings can be stable proxies over changed targets.
                database, session = f.local.db, f.local.session
                writer, db_name = database._conn, f.conf.get("db_name")
                self.refresh_site_config()
                conf = self._configuration()

                def linked_scope_current():
                    return (
                        writer is not None and f.db is db_binding and f.session is session_binding
                        and f.local.db is database and f.local.session is session
                        and database._conn is writer and f.db._conn is writer
                        and (session.user, session.sid) == (f.session.user, f.session.sid) == (actor, sid)
                        and _linked_scope_matches(f, site, self._configuration(), db_name)
                    )

                def linked_writer_current():
                    return (
                        linked_scope_current() and _selected_database_matches(writer, db_name)
                        and linked_scope_current()
                    )

                if not linked_scope_current() or not self.staff_practitioner_link_stock_ready(
                    site, conf, writer, actor=actor, sid=sid, writer_current=linked_writer_current,
                ):
                    self.deny()
                transaction = link.PractitionerLinkTransaction(
                    self, practitioner_link, actor=actor, sid=sid, email=email, roles=roles,
                )
                transaction.begin()
                if not linked_writer_current():
                    self.deny()
            elif not self.staff_create_stock_ready():
                self.deny()
            first_name, last_name = body["firstName"].strip(), body["lastName"].strip()

            def new_user_proposal():
                values = {
                    "doctype": "User", "email": email,
                    "first_name": first_name, "last_name": last_name,
                    "enabled": 1, "user_type": "System User", "send_welcome_email": 0,
                    "roles": [{"role": role} for role in sorted(native_roles)],
                }
                if link:
                    values["__islocal"] = True
                return self.frappe.get_doc(values)

            doc = new_user_proposal()
            doc.check_permission("create")
            require_authority()
            if self.frappe.db.exists("User", email):
                return veto(409, "EMAIL_IN_USE")
            if (
                self.frappe.db.exists("Notification Settings", email)
                or self.frappe.db.sql("select 1 from `tabSessions` where user = %s limit 1", (email,))
                or self.frappe.db.sql(
                    "select 1 from `__Auth` where doctype = 'User' and name = %s limit 1", (email,)
                )
            ):
                self.deny()
            # Add staff does not adopt existing Contact identities or links.
            if (
                self.frappe.db.exists("Contact", {"email_id": email})
                or self.frappe.db.exists("Contact", {"user": email})
                or self.frappe.db.exists("Contact Email", {"email_id": email})
            ):
                return veto(422, "VALIDATION")
            connection = transaction.connection if transaction is not None else self.frappe.db._conn
            if not staff_creation_current(
                self, connection, actor, native_roles, **({"system_manager": True} if elevated else {}),
            ):
                self.deny()
            if transaction is not None:
                link.require_insert_naming(self.frappe, "User")
                link.require_grant_scope(self.frappe)
                transaction.prepare(doc, require_authority)
                if not linked_writer_current():
                    self.deny()
            else:
                if elevated:
                    # The revocation runtime check refreshes site config.
                    if connection is None or not self.staff_role_edit_runtime_ready(connection):
                        self.deny()
                else:
                    self.refresh_site_config()
                if reauthorize is not None and not reauthorize():
                    self.deny()
                require_authority(lock=elevated)
            if self.frappe.db._conn is not connection:
                self.deny()
        except Exception as exc:
            if link:
                try:
                    if transaction is not None:
                        self.rollback()
                finally:
                    self.strip_message_channels()
                self.deny()
            if self.is_native_permission_denial(exc):
                raise
            self.deny()
        failure_code = "WRITE_UNCERTAIN"
        try:
            try:
                doc.insert()
            except self.frappe.DuplicateEntryError as exc:
                if transaction is not None:
                    if exc.args[:2] == ("User", email):
                        transaction.confirm_duplicate()
                        failure_code = "EMAIL_IN_USE"
                    raise
                self.rollback()
                if exc.args[:2] == ("User", email):
                    return veto(409, "EMAIL_IN_USE")
                return veto(409, "WRITE_UNCERTAIN")
            if transaction is not None:
                result = transaction.save_and_confirm(
                    doc, new_user_proposal, require_authority, writer_current=linked_writer_current,
                )
                if not linked_writer_current():
                    self.deny()
            else:
                after, persisted_roles = self.owner_role_readback(email)
                if not self.owner_staff_creation_matches(
                    after, email, persisted_roles, strict_roles=native_roles
                ):
                    raise ValueError("unexpected native User state")
                result = {"userId": after.name, "email": after.email, "enabled": True, "roles": sorted(roles)}
                if elevated:
                    result["systemManager"] = {"assigned": True}
            self.commit()
            self.strip_message_channels()
            return result
        except Exception:
            if transaction is not None:
                return veto(409, failure_code)
            self.rollback()
            return self.respond_write(409, {"code": "WRITE_UNCERTAIN"})

    def owner_role_readback(self, user):
        meta = self.frappe.get_meta("User")
        child_meta = self.frappe.get_meta("Has Role")
        if not self._fields_readable(meta, ("roles", "enabled", "user_type")) or not self._fields_readable(
            child_meta, ("role",), parenttype="User"
        ):
            raise ValueError("field access denied")
        doc = self.frappe.get_doc("User", user)
        doc.check_permission("read")
        roles = [row.role for row in doc.roles]
        if doc.name != user or any(not isinstance(role, str) or not role for role in roles):
            raise ValueError("invalid role readback")
        return doc, roles

    def _staff_role_field_grants(self, actor):
        """Resolve exact User.roles field shape, read/write levels and effective grants."""
        from clinic_ui.core.owner_clinic_role_assignment import native_permission_mapping
        from clinic_ui.runtime.staff_creation_freshness import _acl_projection

        meta = self.frappe.get_meta("User")
        child_meta = self.frappe.get_meta("Has Role")
        table = meta.get_field("roles")
        role = child_meta.get_field("role")
        if (
            (table.fieldtype, table.options, table.permlevel, table.read_only)
            != ("Table", "Has Role", 1, 1)
            or child_meta.istable != 1
            or (role.fieldtype, role.options, role.permlevel, role.read_only)
            != ("Link", "Role", 0, 0)
        ):
            raise ValueError("unsupported role field shape")
        if not self._fields_readable(
            meta, ("roles", "enabled", "user_type", "role_profile_name", "role_profiles",
                   "social_logins", "user_emails", "user_image", "banner_image")
        ) or not self._fields_readable(child_meta, ("role",), parenttype="User") or not self._fields_readable(
            self.frappe.get_meta("User Social Login"), ("provider",), parenttype="User"
        ):
            raise ValueError("field read denied")
        for target_meta, field, parent in ((meta, "roles", None), (child_meta, "role", "User")):
            levels = target_meta.get_permlevel_access("write", parenttype=parent, user=actor)
            definition = target_meta.get_field(field)
            # User.roles is read-only in the Desk form because Desk renders a
            # dedicated RoleEditor. Its native write permlevel still applies.
            if (
                definition is None
                or definition.permlevel not in levels
                or (parent is not None and definition.read_only)
            ):
                raise ValueError("field write denied")
        return _acl_projection(
            [native_permission_mapping(row) for row in meta.permissions],
            set(self.frappe.get_roles(actor)),
        )

    def staff_role_fields_potential(self, actor, *, direct=False):
        from clinic_ui.runtime.staff_creation_freshness import existing_user_role_levels

        try:
            return existing_user_role_levels(
                self._staff_role_field_grants(actor), owns_target=not direct,
            )
        except Exception:
            return False

    def _staff_role_document(self, user, actor, *, lock):
        """Exact existing User authority common to generic and reviewed grants."""
        from clinic_ui.runtime.staff_creation_freshness import existing_user_role_levels

        if (
            not isinstance(user, str) or not user or user != user.strip()
            or user in (actor, "Administrator", "Guest")
            or actor != self.frappe.session.user
        ):
            raise ValueError("protected")
        grants = self._staff_role_field_grants(actor)
        doc = self.frappe.get_doc("User", user, for_update=True) if lock else self.frappe.get_doc("User", user)
        if not existing_user_role_levels(grants, owns_target=doc.owner == actor):
            raise ValueError("target role fields are not writable and readable")
        for permission in ("read", "write"):
            doc.check_permission(permission)
            if self.frappe.has_permission(
                "User", ptype=permission, user=actor, doc=doc, ignore_share_permissions=True,
            ) is not True:
                raise ValueError("direct User permission denied")
        return doc

    def owner_role_target(self, user, actor, role_map, lock=False, *, effective_edit=False,
                          system_manager=False):
        """Resolve eligible User under native read and write authority."""
        from clinic_ui.core.owner_clinic_role_assignment import PROTECTED_ROLE_NAMES
        from clinic_ui.runtime.staff_access import (
            MGR_ADM_GENERIC_ROLES, REC_HEALTHCARE_ADMINISTRATOR, SYSTEM_MANAGER, eligible_role,
            mgr_adm_role_assignable, rec_healthcare_administrator_assignable,
        )

        doc = self._staff_role_document(user, actor, lock=lock)
        roles = [row.role for row in doc.roles]
        if (
            doc.name != user or doc.email != user or doc.enabled != 1 or doc.user_type != "System User"
            or doc.role_profile_name or doc.role_profiles
            # Frappe inserts its own provider for regular users. Only linked
            # external providers make this account ineligible for this editor.
            or any(row.provider != "frappe" for row in doc.social_logins or ())
            or doc.user_emails or (not effective_edit and (doc.user_image or doc.banner_image))
            or any(not isinstance(role, str) or not role for role in roles)
            or len(set(roles)) != len(roles)
            or (not effective_edit and any(
                set(roles).intersection(role_map.get(code, ())) for code in MGR_ADM_GENERIC_ROLES
            ))
        ):
            raise ValueError("protected user")
        if effective_edit:
            protected = {role.casefold() for role in PROTECTED_ROLE_NAMES | {"Workspace Manager", "Stock Manager"}}
            mapped = tuple(role for names in role_map.values() for role in names)
            mgr_adm_mapped = {
                role.casefold() for code in MGR_ADM_GENERIC_ROLES for role in role_map.get(code, ())
            }
            for role in roles:
                if role == SYSTEM_MANAGER and system_manager:
                    continue
                folded = role.casefold()
                if folded in mgr_adm_mapped and not any(
                    role == name and mgr_adm_role_assignable(self, role_map, code) and eligible_role(role)
                    for code, name in MGR_ADM_GENERIC_ROLES.items()
                ):
                    raise ValueError("protected user")
                if (
                    role == "Stock Manager" and role in role_map.get("PHA", ())
                    and sum(name.casefold() == folded for name in mapped) == 1
                    and eligible_role(role)
                ):
                    continue
                if role == REC_HEALTHCARE_ADMINISTRATOR:
                    if rec_healthcare_administrator_assignable(self, role_map) and eligible_role(role):
                        continue
                if folded in protected or (
                    any(word in folded for word in ("admin", "manager"))
                    and (role not in mapped or sum(name.casefold() == folded for name in mapped) != 1
                         or not eligible_role(role))
                ):
                    raise ValueError("protected user")
        elif set(roles).intersection(PROTECTED_ROLE_NAMES) or any(
            any(word in role.casefold() for word in ("admin", "manager")) for role in roles
        ):
            raise ValueError("protected user")
        if not self.owner_roles_keep_desk(roles):
            raise ValueError("unsupported role state")
        return doc, roles

    def staff_role_edit_effects_safe(self, roles):
        from clinic_ui.runtime.staff_creation_freshness import staff_role_edit_native_effects_safe

        return (
            staff_role_edit_native_effects_safe(self.frappe, roles)
            and self._staff_directory_roles_safe(roles)
        )

    def _staff_system_manager_owner(self, user):
        owner = self.setting("clinic_ui_owner_role_assignment_owner_user")
        return isinstance(owner, str) and owner.strip().casefold() == user.casefold()

    def staff_system_manager_target(self, doc, roles, role_map):
        from clinic_ui.runtime.staff_access import SYSTEM_MANAGER

        return (
            not self._staff_system_manager_owner(doc.name)
            and any(role != SYSTEM_MANAGER and role in roles
                    for mapped in role_map.values() for role in mapped)
        )

    def staff_role_edit_target(self, user, actor, role_map, *, lock=False, system_manager=False,
                               cache=None, budget=None):
        from clinic_ui.runtime.staff_access import SYSTEM_MANAGER
        from clinic_ui.runtime.staff_creation_freshness import staff_role_edit_native_effects_safe

        doc, roles = self.owner_role_target(
            user, actor, role_map, lock=lock, effective_edit=True, system_manager=system_manager,
        )
        if system_manager and SYSTEM_MANAGER in roles:
            ordinary = [role for role in roles if role != SYSTEM_MANAGER]
            if (
                not self.staff_system_manager_target(doc, ordinary, role_map)
                or not self._staff_directory_roles_safe(ordinary, cache=cache, budget=budget)
                or not staff_role_edit_native_effects_safe(self.frappe, ordinary)
            ):
                raise ValueError("protected target role effects")
        elif not self.staff_role_edit_effects_safe(roles):
            raise ValueError("protected target role effects")
        return doc, roles

    def owner_roles_keep_desk(self, roles):
        try:
            if not self._fields_readable(self.frappe.get_meta("Role"), ("disabled", "desk_access")):
                return False
            desk = False
            for role in roles:
                doc = self.frappe.get_doc("Role", role)
                doc.check_permission("read")
                if doc.disabled:
                    return False
                desk = desk or bool(doc.desk_access)
            return desk
        except Exception:
            return False

    def _clinical_master_permission(self, doctype, permission_type, doc=None):
        user = self.frappe.session.user
        if not self.frappe.has_permission(
            doctype, ptype=permission_type, doc=doc, user=user
        ):
            raise self.frappe.PermissionError

    def _clinical_master_fields(self, doctype, permission_type, fields):
        meta = self.frappe.get_meta(doctype)
        if not all(meta.has_field(field) for field in fields):
            raise self.frappe.PermissionError
        # Installed Frappe v16 Meta.get_permitted_fieldnames routes this exact
        # permission_type (create/write/read) to get_permlevel_access. Do not
        # ask this field-level API about standard name/modified properties.
        permitted = set(meta.get_permitted_fieldnames(
            user=self.frappe.session.user, permission_type=permission_type
        ))
        if not set(fields).issubset(permitted):
            raise self.frappe.PermissionError

    def _clinical_master_readable(self, doctype, name):
        doc = self.frappe.get_doc(doctype, name)
        self._clinical_master_permission(doctype, "read", doc)
        if getattr(doc, "name", None) != name:
            raise self.frappe.PermissionError
        return doc

    def require_clinical_note_type_permission(self, permission_type):
        doctype, field = "Clinical Note Type", "clinical_note_type"
        self._clinical_master_permission(doctype, permission_type)
        self._clinical_master_fields(doctype, permission_type, (field,))
        if permission_type == "read" and any(
            masked.fieldname == field for masked in self.frappe.get_meta(doctype).get_masked_fields()
        ):
            raise self.frappe.PermissionError

    def insert_clinical_note_type(self, name):
        doc = self.frappe.get_doc({"doctype": "Clinical Note Type", "clinical_note_type": name})
        doc.check_permission("create")
        doc.insert()
        return doc

    def clinical_master_practitioner(self, name):
        """Read only consultation charge fields under the actor's own ACL."""
        doctype = "Healthcare Practitioner"
        doc = self._clinical_master_readable(doctype, name)
        self._clinical_master_fields(
            doctype, "read", ("op_consulting_charge_item", "op_consulting_charge")
        )
        return {
            "name": doc.name,
            "modified": str(doc.modified),
            "item": doc.op_consulting_charge_item or "",
            "rate": doc.op_consulting_charge or 0,
        }

    def save_clinical_master_practitioner(self, name, modified, item, rate):
        """Update only the two approved fields, preserving the rest of the doc."""
        from clinic_ui.runtime.clinical_master_forms import (
            ClinicalMasterOperationConflict,
            ClinicalMasterStaleVersion,
            ClinicalMasterWriteUncertain,
        )

        doctype = "Healthcare Practitioner"
        self._clinical_master_permission(doctype, "write")
        self._clinical_master_fields(
            doctype, "write", ("op_consulting_charge_item", "op_consulting_charge")
        )
        self._clinical_master_fields(
            doctype, "read",
            ("user_id", "first_name", "last_name", "practitioner_name"),
        )
        doc = self.frappe.get_doc(doctype, name, for_update=True)
        self._clinical_master_permission(doctype, "read", doc)
        self._clinical_master_permission(doctype, "write", doc)
        if str(doc.modified) != modified:
            raise ClinicalMasterStaleVersion()
        expected_name = (
            f"{doc.first_name} {doc.last_name}" if doc.last_name else doc.first_name
        )
        if doc.practitioner_name != expected_name:
            raise ClinicalMasterOperationConflict()
        stored_user_id = self.frappe.db.get_value(
            doctype, name, "user_id", cache=False, for_update=True, wait=False
        )
        user_id = getattr(doc, "user_id", None)
        if (stored_user_id or None) != (user_id or None):
            raise ClinicalMasterOperationConflict()
        if user_id:
            # The link stays unchanged; native validation checks its existence.
            # Prove the hook is a no-op without loading the linked User document.
            permission_name = self.frappe.db.get_value(
                "User Permission",
                {
                    "user": user_id,
                    "allow": "Healthcare Practitioner",
                    "for_value": name,
                    "applicable_for": None,
                },
                "name",
                cache=False,
                for_update=True,
                wait=False,
            )
            if not permission_name:
                # The native on_update hook would insert this User Permission;
                # that effect is outside this form's two-field write scope.
                raise ClinicalMasterOperationConflict()
            try:
                # The locked row remains present through commit. Refresh the
                # same cache consumed by the controller hook so it takes its
                # existing-permission no-op path, even if cache was stale.
                self.frappe.cache.hdel("user_permissions", user_id)
                from frappe.core.doctype.user_permission.user_permission import (
                    user_permission_exists,
                )
                if not user_permission_exists(
                    user_id, "Healthcare Practitioner", name
                ):
                    raise ClinicalMasterOperationConflict()
            except ClinicalMasterOperationConflict:
                raise
            except Exception as exc:
                raise self.frappe.PermissionError from exc
        if item:
            self._clinical_master_fields("Item", "read", ("is_stock_item",))
            item_doc = self._clinical_master_readable("Item", item)
        if item and not rate:
            raise self.frappe.ValidationError(
                "Outpatient consulting charge requires a positive rate."
            )
        if item and item_doc.is_stock_item:
            raise self.frappe.ValidationError(
                "Outpatient consulting charge Item must be non-stock."
            )
        if item:
            doc.op_consulting_charge_item = item
        else:
            doc.op_consulting_charge_item = None
        doc.op_consulting_charge = rate or 0
        try:
            doc.save()
        except Exception as exc:
            self.rollback()
            raise ClinicalMasterWriteUncertain() from exc
        try:
            saved = self._clinical_master_readable(doctype, name)
            proven = (
                str(saved.modified) != modified
                and (saved.op_consulting_charge_item or "") == (item or "")
                and (saved.op_consulting_charge or 0) == (rate or 0)
            )
        except Exception as exc:
            self.rollback()
            raise ClinicalMasterWriteUncertain() from exc
        if not proven:
            self.rollback()
            raise ClinicalMasterWriteUncertain()
        return {"name": saved.name}

    def _clinical_master_link(self, doctype, name, allowed_fields):
        doc = self._clinical_master_readable(doctype, name)
        if not all(getattr(doc, field, None) == expected for field, expected in allowed_fields.items()):
            raise self.frappe.PermissionError
        return doc

    def create_clinical_master_lab(self, payload):
        """Create one billable external No Result template through its controller.

        The installed controller ignores permissions for its generated Item and
        Item Price. Preflight every affected DocType/field/link and mandatory
        Item value before allowing that native lifecycle to run.
        """
        from clinic_ui.runtime.clinical_master_forms import (
            ClinicalMasterOperationConflict,
            ClinicalMasterWriteUncertain,
        )

        f = self.frappe
        template_fields = (
            "lab_test_name", "lab_test_code", "lab_test_group", "department",
            "lab_test_template_type", "is_billable", "lab_test_rate",
            "link_existing_item", "disabled", "item", "sample", "sample_uom", "sample_qty",
        )
        item_fields = (
            "item_code", "item_name", "item_group", "description", "is_sales_item",
            "is_purchase_item", "is_stock_item",
            "include_item_in_manufacturing", "disabled", "stock_uom",
        )
        price_fields = ("price_list", "item_code", "price_list_rate", "valid_from", "uom")
        self._clinical_master_permission("Lab Test Template", "create")
        self._clinical_master_fields("Lab Test Template", "create", template_fields)
        self._clinical_master_permission("Lab Test Template", "read")
        self._clinical_master_fields(
            "Lab Test Template", "read",
            ("lab_test_name", "lab_test_code", "lab_test_group", "department",
             "lab_test_template_type", "is_billable", "lab_test_rate",
             "link_existing_item", "disabled", "item",
             "sample", "sample_uom", "sample_qty"),
        )
        item_meta = f.get_meta("Item")
        # These names are passed by the pinned Marley controller but are not
        # persisted fields in the reviewed ERPNext schema. If a future install
        # adds one, its side effect needs review before this lane can write.
        if any(item_meta.has_field(field) for field in (
            "is_service_item", "show_in_website", "is_pro_applicable"
        )):
            raise f.PermissionError
        self._clinical_master_permission("Item", "create")
        self._clinical_master_fields("Item", "create", item_fields)
        self._clinical_master_permission("Item", "read")
        self._clinical_master_fields(
            "Item", "read",
            ("item_code", "item_name", "item_group", "description", "is_sales_item",
             "is_purchase_item", "is_stock_item", "include_item_in_manufacturing",
             "stock_uom", "disabled"),
        )
        self._clinical_master_permission("Item Price", "create")
        self._clinical_master_fields("Item Price", "create", price_fields)
        self._clinical_master_permission("Item Price", "read")
        self._clinical_master_fields("Item Price", "read", price_fields + ("currency",))
        if f.db.exists("Lab Test Template", payload["name"]) or f.db.exists(
            "Item", payload["item_code"]
        ):
            raise ClinicalMasterOperationConflict()

        self._clinical_master_fields("Item Group", "read", ("is_group",))
        self._clinical_master_link("Item Group", payload["item_group"], {"is_group": 0})
        self._clinical_master_readable("Medical Department", payload["department"])

        selling_list = f.db.get_single_value("Selling Settings", "selling_price_list")
        price_list = selling_list or f.db.get_value("Price List", {"selling": 1})
        if not price_list:
            raise f.PermissionError
        price_list_doc = self._clinical_master_link("Price List", price_list, {"selling": 1})
        self._clinical_master_fields("Price List", "read", ("selling", "enabled", "currency"))
        currency = getattr(price_list_doc, "currency", None)
        if not currency or not price_list_doc.enabled:
            raise f.PermissionError
        uom = f.db.exists("UOM", "Unit") or f.db.get_single_value("Stock Settings", "stock_uom")
        if not uom:
            raise f.PermissionError
        self._clinical_master_readable("UOM", uom)

        item_values = {
            "doctype": "Item",
            "item_code": payload["item_code"],
            "item_name": payload["name"],
            "item_group": payload["item_group"],
            "description": "",
            "is_sales_item": 1,
            "is_purchase_item": 0,
            "is_stock_item": 0,
            "include_item_in_manufacturing": 0,
            "disabled": 0,
            "stock_uom": uom,
        }
        item_probe = f.get_doc(item_values)
        item_probe.check_permission("create")
        if item_probe._get_missing_mandatory_fields():
            raise f.ValidationError("Generated Item has unresolved mandatory fields.")
        price_probe = f.get_doc({
            "doctype": "Item Price",
            "price_list": price_list,
            "item_code": payload["item_code"],
            "price_list_rate": payload["rate"],
            "valid_from": f.utils.today(),
            "uom": uom,
            "currency": currency,
        })
        price_probe.check_permission("create")
        if price_probe._get_missing_mandatory_fields():
            raise f.ValidationError("Generated Item Price has unresolved mandatory fields.")

        template = f.get_doc({
            "doctype": "Lab Test Template",
            "lab_test_name": payload["name"],
            "lab_test_code": payload["item_code"],
            "lab_test_group": payload["item_group"],
            "department": payload["department"],
            "lab_test_template_type": "No Result",
            "is_billable": 1,
            "lab_test_rate": payload["rate"],
            "link_existing_item": 0,
            "disabled": 0,
            "sample": "",
            "sample_uom": "",
            "sample_qty": 0,
        })
        template.check_permission("create")
        if template._get_missing_mandatory_fields():
            raise f.ValidationError("Lab Test Template has unresolved mandatory fields.")
        try:
            template.insert()
            saved = self._clinical_master_readable("Lab Test Template", template.name)
            item_name = getattr(saved, "item", None)
            if (
                saved.lab_test_name != payload["name"]
                or saved.name != payload["name"]
                or saved.lab_test_code != payload["item_code"]
                or saved.lab_test_group != payload["item_group"]
                or saved.department != payload["department"]
                or saved.lab_test_template_type != "No Result"
                or not saved.is_billable
                or saved.lab_test_rate != payload["rate"]
                or saved.link_existing_item
                or saved.disabled
                or saved.sample
                or saved.sample_uom
                or saved.sample_qty
                or not item_name
                or item_name != payload["item_code"]
                or f.db.exists("Lab Test", {"template": saved.name})
            ):
                raise ValueError("template postcondition mismatch")
            item = self._clinical_master_readable("Item", item_name)
            if (
                item.item_code != payload["item_code"]
                or item.item_name != payload["name"]
                or item.item_group != payload["item_group"]
                or item.description
                or item.is_stock_item
                or not item.is_sales_item
                or item.is_purchase_item
                or item.include_item_in_manufacturing
                or item.stock_uom != uom
                or item.disabled
            ):
                raise ValueError("generated Item postcondition mismatch")
            prices = f.get_list(
                "Item Price",
                filters={"item_code": item_name, "price_list": price_list, "valid_from": f.utils.today()},
                fields=["name", "item_code", "price_list", "price_list_rate", "valid_from", "uom", "currency"],
                limit_page_length=2,
            )
            if len(prices) != 1:
                raise ValueError("generated Item Price missing or ambiguous")
            price = prices[0]
            if (
                price.get("item_code") != item_name
                or price.get("price_list") != price_list
                or price.get("price_list_rate") != payload["rate"]
                or str(price.get("valid_from")) != str(f.utils.today())
                or price.get("uom") != uom
                or price.get("currency") != currency
                or currency != price_list_doc.currency
            ):
                raise ValueError("generated Item Price postcondition mismatch")
        except Exception as exc:
            self.rollback()
            raise ClinicalMasterWriteUncertain() from exc
        return {"name": saved.name}

    def search_clinical_master_procedure_items(self, query, page):
        from clinic_ui.runtime.procedure_template_setup import ProcedureSetup

        return ProcedureSetup(self).search_items(query, page)

    def search_clinical_master_procedure_groups(self, query, page):
        from clinic_ui.runtime.procedure_template_setup import ProcedureSetup

        return ProcedureSetup(self).search_groups(query, page)

    def create_clinical_master_procedure_template(self, payload):
        from clinic_ui.runtime.procedure_template_setup import create_template

        return create_template(self, payload)

    def _staff_directory_roles_safe(self, roles, *, cache=None, budget=None, automatic=False):
        """Classify native role effects without treating role names as authority."""
        from clinic_ui.core import owner_clinic_role_assignment as assignment

        cache = {} if cache is None else cache
        bounded = budget is not None
        budget = [0, 0] if budget is None else budget
        try:
            if not roles or len(roles) != len(set(roles)):
                return False
            for role in roles:
                if (not isinstance(role, str) or not role or role != role.strip()
                        or role in ("System Manager", "Workspace Manager")):
                    return False
                if role in cache:
                    if not cache[role]:
                        return False
                    continue
                if len(cache) >= 256:
                    raise OverflowError("directory role budget")
                cache[role] = False
                meta = self.frappe.db.get_value(
                    "Role", role, ["name", "disabled"], as_dict=True, cache=False
                )
                if (not meta or meta.get("name") != role
                        or type(meta.get("disabled")) is not int or meta["disabled"] != 0):
                    return False
                estimate = 0
                if bounded:
                    counts = [
                        self.frappe.db.count("DocPerm", {"role": role}),
                        self.frappe.db.count("Custom DocPerm", {"role": role}),
                    ]
                    if any(type(count) is not int or count < 0 for count in counts):
                        return False
                    # get_all_perms also scans all distinct custom-permission
                    # parents on every role lookup.
                    estimate = sum(counts) + budget[1]
                    if sum(counts) > 10000 or budget[0] + estimate > 20000:
                        raise OverflowError("directory permission budget")
                rows = self.frappe.permissions.get_all_perms(role)
                if not isinstance(rows, (list, tuple)) or (not rows and not automatic):
                    return False
                work = max(estimate, len(rows))
                if len(rows) > 10000 or budget[0] + work > 20000:
                    raise OverflowError("directory permission budget")
                budget[0] += work
                for row in rows:
                    values = assignment.native_permission_mapping(row)
                    if not isinstance(values, dict) or values.get("role") != role:
                        return False
                    doctype = values.get("parent")
                    if not isinstance(doctype, str) or not doctype:
                        return False
                    rights = self.frappe.permissions.get_rights(doctype)
                    if (not isinstance(rights, (tuple, list, set))
                            or not set(rights).issubset(assignment.KNOWN_PERMISSION_FLAGS)
                            or set(values).difference(
                                assignment.PERMISSION_ROW_METADATA | assignment.KNOWN_PERMISSION_FLAGS
                            )
                            or type(values.get("permlevel", 0)) is not int
                            or values.get("permlevel", 0) < 0
                            or type(values.get("if_owner", 0)) not in (int, bool)
                            or values.get("if_owner", 0) not in (0, 1)
                            or type(values.get("mask", 0)) not in (int, bool)
                            or values.get("mask", 0) != 0
                            or values.get("match") not in (None, "")):
                        return False
                    grants = set()
                    for flag in assignment.KNOWN_PERMISSION_FLAGS:
                        value = values.get(flag, 0)
                        if type(value) not in (int, bool) or value not in (0, 1):
                            return False
                        if value:
                            if flag not in rights:
                                return False
                            grants.add(flag)
                    restricted = grants.intersection(STAFF_ADMIN_RIGHTS)
                    # These are the pinned stock Desk User personal-navigation
                    # grants; shared navigation remains gated by Workspace Manager.
                    if role == "Desk User" and automatic and values.get("permlevel", 0) == 0:
                        personal = {
                            "Workspace": {"create", "write", "delete", "share"},
                            "Custom Sidebar": {"create", "write", "delete"},
                            "Custom HTML Block": (
                                {"create", "write", "delete", "share"}
                                if values.get("if_owner", 0) == 1 else {"share"}
                            ),
                        }
                        restricted = restricted.difference(personal.get(doctype, set()))
                    if "impersonate" in grants or (
                        doctype in STAFF_ADMIN_PARENTS and restricted
                    ):
                        return False
                cache[role] = True
            return True
        except OverflowError:
            raise
        except Exception:
            return False

    def staff_directory_preflight(self):
        """Prepare request-local native role authority without querying Users."""
        try:
            role_cache = {}
            custom_count = self.frappe.db.count("Custom DocPerm")
            if type(custom_count) is not int or not 0 <= custom_count <= 20000:
                return None
            role_budget = [0, custom_count]
            if not self._staff_directory_roles_safe(
                ("All", "Guest", "Desk User"), cache=role_cache,
                budget=role_budget, automatic=True,
            ):
                return None
            return role_cache, role_budget
        except Exception:
            return None

    def _staff_read_only_list(self, start, page_size, role_map, actor, preflight, *,
                              system_manager=False, query=None):
        """Project only ordinary clinic users; pagination counts projected rows."""
        from clinic_ui.core.owner_clinic_role_assignment import PROTECTED_ROLE_NAMES
        from clinic_ui.runtime import staff_access

        try:
            meta = self.frappe.get_meta("User")
            masked = self._staff_user_masked_fieldnames(meta) if query else None
            if masked is not None and "name" in masked:
                return None
            if not self._fields_readable(
                meta,
                ("full_name", "enabled", "user_type", "role_profile_name", "role_profiles", "roles"),
                masked_fieldnames=masked,
            ) or not self._fields_readable(
                self.frappe.get_meta("Has Role"), ("role",), parenttype="User"
            ):
                return None
            needle = query.casefold() if query else None
            role_cache, role_budget = preflight
            mgr_adm_mapped = {
                role.casefold() for code in staff_access.MGR_ADM_GENERIC_ROLES
                for role in role_map.get(code, ())
            }
            exact_mgr_adm_roles = set(staff_access.MGR_ADM_GENERIC_ROLES.values())
            protected = {role.casefold() for role in PROTECTED_ROLE_NAMES}
            generic_choices = None

            def resolve_generic_choices():
                nonlocal generic_choices
                if self.frappe.session.user != actor or not self.staff_role_fields_potential(actor):
                    return False
                generic_choices = set(staff_access.role_edit_choices(self, role_map) or ())
                return True

            rows = []
            offset = 0
            qualified = 0
            role_references = 0
            counted_references = 0
            while offset < 10000:
                names = self.frappe.get_list(
                    "User", fields=["name"], order_by="name asc",
                    limit_start=offset, limit_page_length=100,
                )
                if not isinstance(names, (tuple, list)) or len(names) > 100:
                    return None
                for entry in names:
                    name = entry.get("name")
                    if not isinstance(name, str) or not name or len(name) > 140:
                        return None
                    count = self.frappe.db.count("Has Role", {
                        "parent": name, "parenttype": "User", "parentfield": "roles",
                    })
                    if type(count) is not int or count < 0 or count > 256:
                        return None
                    counted_references += count
                    if counted_references > 20000:
                        return None
                    doc = self.frappe.get_doc("User", name)
                    doc.check_permission("read")
                    if doc.name != name:
                        return None
                    children = doc.roles or ()
                    if not isinstance(children, (list, tuple)) or len(children) > 256:
                        return None
                    role_references += len(children)
                    if role_references > 20000:
                        return None
                    roles = [getattr(child, "role", None) for child in children]
                    if any(not isinstance(role, str) or not role for role in roles):
                        return None
                    codes = sorted(code for code, mapped in role_map.items()
                                   if set(roles).intersection(mapped))
                    if (name in (actor, "Administrator", "Guest")
                            or doc.user_type != "System User" or not codes):
                        continue
                    elevated = system_manager and staff_access.SYSTEM_MANAGER in roles
                    if elevated:
                        if generic_choices is None and not staff_access.safe_discovery_probe(
                            self, resolve_generic_choices,
                        ):
                            generic_choices = set()
                        if not generic_choices or not staff_access.safe_discovery_probe(self, lambda: bool(
                            self.staff_role_edit_target(
                                name, actor, role_map, system_manager=True, cache=role_cache, budget=role_budget,
                            )
                        )):
                            continue
                        roles = [role for role in roles if role != staff_access.SYSTEM_MANAGER]
                    mgr_adm_roles = {role for role in roles if role.casefold() in mgr_adm_mapped}
                    if mgr_adm_roles:
                        protected_roles = {role for role in roles if role.casefold() in protected}
                        if (not mgr_adm_roles <= exact_mgr_adm_roles
                                or doc.role_profile_name or doc.role_profiles
                                or protected_roles - {staff_access.REC_HEALTHCARE_ADMINISTRATOR}):
                            continue
                        if generic_choices is None and not staff_access.safe_discovery_probe(
                            self, resolve_generic_choices,
                        ):
                            generic_choices = set()
                        # Generic choices prove the existing exact REC exception, if present.
                        if (
                            not (mgr_adm_roles | protected_roles) <= generic_choices
                            or not staff_access.safe_discovery_probe(
                                self, lambda: self._staff_role_proposal_allowed(doc, actor),
                            )
                        ):
                            continue
                    if not self._staff_directory_roles_safe(roles, cache=role_cache, budget=role_budget):
                        continue
                    if needle or qualified >= start:
                        display = doc.full_name or name
                        if not is_valid_text(display, 140):
                            return None
                        if needle and needle not in display.casefold() and needle not in name.casefold():
                            continue
                    if qualified >= start:
                        rows.append({
                            "userId": name, "displayName": display,
                            "enabled": bool(doc.enabled), "roles": codes,
                            "editable": False,
                            "protectedReason": "role_profile" if doc.role_profile_name or doc.role_profiles
                            else "staff_controls_unavailable",
                            "onboardingStatus": None, "version": str(doc.modified),
                        })
                        if len(rows) > page_size:
                            return {"staff": rows[:page_size], "start": start,
                                    "pageSize": page_size, "hasMore": True}
                    qualified += 1
                offset += len(names)
                if len(names) < 100:
                    return {"staff": rows, "start": start, "pageSize": page_size,
                            "hasMore": False}
            return None
        except Exception:
            return None

    def owner_staff_list(self, start, page_size, role_map, actor, *, read_only=False, preflight=None,
                         system_manager=False, query=None):
        """List native Users under current permissions; never return raw documents."""
        if read_only:
            if preflight is None:
                preflight = self.staff_directory_preflight()
            if preflight is None:
                return None
            return self._staff_read_only_list(
                start, page_size, role_map, actor, preflight, system_manager=system_manager, query=query,
            )
        try:
            meta = self.frappe.get_meta("User")
            role_meta = self.frappe.get_meta("Has Role")
            masked = self._staff_user_masked_fieldnames(meta) if query else None
            # Name is a standard column, covered by the permissioned User list.
            if masked is not None and "name" in masked:
                return None
            if not self._fields_readable(
                meta, ("full_name", "enabled", "user_type", "role_profile_name", "roles"),
                masked_fieldnames=masked,
            ) or not self._fields_readable(role_meta, ("role",), parenttype="User"):
                return None
            search = {}
            if query:
                # Use the native case-insensitive collation, with LIKE metacharacters escaped.
                literal = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
                search["or_filters"] = [[field, "like", f"%{literal}%"] for field in ("name", "full_name")]
            names = self.frappe.get_list(
                "User",
                fields=["name"],
                order_by="name asc",
                limit_start=start,
                limit_page_length=page_size + 1,
                **search,
            )
            if not isinstance(names, (tuple, list)) or len(names) > page_size + 1:
                return None
            has_more = len(names) > page_size
            available_choices = self.owner_role_choices(role_map)
            rows = []
            for entry in (names if query else names[:page_size]):
                name = entry.get("name")
                if not isinstance(name, str) or not name or len(name) > 140:
                    return None
                doc = self.frappe.get_doc("User", name)
                doc.check_permission("read")
                if doc.name != name:
                    return None
                if len(rows) == page_size:
                    break
                native_roles = []
                for child in doc.roles or ():
                    role = getattr(child, "role", None)
                    if not isinstance(role, str) or not role:
                        return None
                    native_roles.append(role)
                matched_codes = sorted(
                    code for code, mapped in role_map.items()
                    if set(native_roles).intersection(mapped)
                )
                if name == actor:
                    reason = "self"
                elif name in ("Administrator", "Guest"):
                    reason = "protected_identity"
                elif "System Manager" in native_roles or any(
                    code in ("MGR", "ADM") for code in matched_codes
                ):
                    reason = "privileged_account"
                elif getattr(doc, "role_profile_name", None):
                    reason = "role_profile"
                elif getattr(doc, "user_type", None) != "System User":
                    reason = "user_type"
                else:
                    reason = "staff_controls_unavailable"
                    try:
                        if available_choices is not None:
                            self.owner_role_target(name, actor, role_map)
                            reason = None
                    except Exception:
                        pass
                display = getattr(doc, "full_name", None) or name
                if not is_valid_text(display, 140):
                    return None
                rows.append({
                    "userId": name,
                    "displayName": display,
                    "enabled": bool(doc.enabled),
                    "roles": matched_codes,
                    "editable": reason is None,
                    "protectedReason": reason,
                    "onboardingStatus": None,
                    "version": str(doc.modified),
                })
            return {
                "staff": rows,
                "start": start,
                "pageSize": page_size,
                "hasMore": has_more,
            }
        except Exception:
            return None

    @contextmanager
    def finance_write_fence(self, actor, kind, operation_key, payload_digest):
        if kind not in write_fence.FINANCE_OPERATION_KINDS:
            raise patient_write.WriteUncertain()
        ledger = self._ledger()
        try:
            with ledger.fence(
                actor=actor,
                kind=kind,
                operation_key=operation_key,
                payload_digest=payload_digest,
            ) as claim:
                yield claim
        except write_fence.OperationLocked as exc:
            raise patient_write.WriteLocked() from exc
        except write_fence.SiteLocked as exc:
            raise patient_write.WriteLocked() from exc
        except write_fence.OperationConflict as exc:
            raise patient_write.WriteConflict() from exc
        except write_fence.StoreUnavailable as exc:
            raise patient_write.StoreUnavailable() from exc
        except write_fence.FenceError as exc:
            raise patient_write.WriteUncertain() from exc
