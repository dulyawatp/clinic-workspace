"""Read and discovery helpers for the synthetic appointment surface.

The list keeps its existing five-field contract. It has three disjoint sources:

* the static, site-owned allowlist (unchanged historical aliases),
* verified committed ``book`` receipts in the external fence, read only, so a
  historical workspace alias keeps resolving without any ledger mutation, and
* a bounded, permission-aware native ``Patient Appointment`` list for the
  current user on the exact approved development site, so appointments created
  by the converted lane are discoverable by their native docname.

Every native row is read with the current user's own document and field-level
permission checks. A native patient outside the static allowlist is published
by its native ``Patient`` docname only after the current user's own native
Patient read check succeeds.

A duplicate native record is listed once, preferring its historical alias so
existing links stay stable. A row whose patient the current user cannot read is
omitted from the list and fails the detail read closed. An unavailable
historical ledger omits that source; a malformed or ambiguous receipt still
fails the read closed, as before.

The separate detail contract adds only the authoritative ``modified`` version
and explicit action eligibility. A readable static fixture is never writable; a
historical booking is writable by its creator; a native record is writable when
the current user holds the native ``Patient Appointment`` write permission.
"""

from dataclasses import dataclass
from datetime import date as calendar_date, datetime, timedelta

from clinic_ui.core import (
    appointment_contract, appointment_write, dto, patient_alias, patient_write, write_fence,
)
from clinic_ui.core.policy import APPOINTMENT_ROLE_CODES
from clinic_ui.core.text import is_valid_text
from clinic_ui.endpoints import aliases, common

SOURCE_STATIC = "static"
SOURCE_BOOKED = "booked"
SOURCE_NATIVE = "native"

OPEN_STATUSES = frozenset({"Open", "Confirmed"})
RESCHEDULE_STATUSES = frozenset({"Scheduled", "Open", "Confirmed"})
# Read-only enumeration cap for the historical ledger. It is not a write budget:
# the converted lane never consumes or checks one.
MAX_BOOK_RECEIPTS = write_fence.MAX_RECEIPT_ENUMERATION
# Hard bound on the permission-aware native discovery page.
MAX_NATIVE_APPOINTMENTS = 200


class _ReceiptRecord:
    """Adapter-shaped record for one already-fetched receipt."""

    __slots__ = ("actor", "operation_key", "receipt")

    def __init__(self, *, actor, operation_key, receipt):
        self.actor = actor
        self.operation_key = operation_key
        self.receipt = receipt


@dataclass(frozen=True)
class ResolvedAppointment:
    """One resolved appointment; ``creator`` is ``None`` for the static list."""

    native_appointment_id: str
    workspace_appointment_id: str
    source: str
    creator: str | None = None


def _workspace_patient_for(settings, native_patient_id):
    for workspace_patient_id, allowed_native_id in settings.allowlist:
        if allowed_native_id == native_patient_id:
            return workspace_patient_id
    return None


def native_patient_for(settings, workspace_patient_id):
    """Return the allowlisted native patient id, or ``None``."""

    for allowed_workspace_id, native_patient_id in settings.allowlist:
        if allowed_workspace_id == workspace_patient_id:
            return native_patient_id
    return None


def workspace_patient_for(settings, native_patient_id):
    """Public wrapper: the allowlisted workspace id, or ``None``."""

    return _workspace_patient_for(settings, native_patient_id)


def patient_reference(gateway, settings, native_patient_id):
    """The client-facing patient identifier, or ``None`` without denying.

    A patient reference is published only after the current user's own native
    ``Patient`` read permission succeeds: a configured workspace alias is never
    permission to read its patient. A static allowlist patient then keeps its
    stable workspace alias; any other patient is published by its native
    ``Patient`` docname, and only on the approved development read scope.
    """

    if not is_valid_text(
        native_patient_id, appointment_write.MAX_APPOINTMENT_ID_LENGTH
    ):
        return None
    if gateway.native_patient_can_read(native_patient_id) is not True:
        return None
    workspace_patient_id = _workspace_patient_for(settings, native_patient_id)
    if workspace_patient_id is not None:
        return workspace_patient_id
    if aliases.native_read_scope_enabled(gateway):
        return native_patient_id
    return None


def native_write_scope_enabled(gateway, settings):
    """True only for the appointment write configuration on the approved site."""

    try:
        return (
            aliases.native_read_scope_enabled(gateway)
            and settings.appointment_write_enabled is True
        )
    except Exception:
        return False


def _static_lookup(settings, workspace_appointment_id):
    for workspace_id, native_appointment_id in settings.appointment_allowlist:
        if workspace_id == workspace_appointment_id:
            return native_appointment_id
    return None


def _verify_receipt(settings, gateway, record, *, expected_alias):
    """Return the verified booked target or ``None``.

    The alias must be exactly the one this site derives for the recorded actor
    and operation key, and the decoded receipt must be a ``book`` receipt for
    that same alias. A patient receipt, a reschedule/check-in receipt, a
    mismatch or any malformed value returns ``None``.
    """

    try:
        alias = appointment_write.build_alias(
            settings.epoch_secret,
            gateway.site,
            record.actor,
            record.operation_key,
        )
        receipt = appointment_write.decode_receipt(record.receipt)
    except appointment_write.AppointmentWriteError:
        return None
    if receipt.kind != "book":
        return None
    if receipt.alias != alias:
        return None
    if expected_alias is not None and alias != expected_alias:
        return None
    return ResolvedAppointment(
        native_appointment_id=receipt.native_appointment_id,
        workspace_appointment_id=alias,
        source=SOURCE_BOOKED,
        creator=record.actor,
    )


def discover_booked(gateway, settings):
    """Return the verified booked records, bounded and read-only.

    Raises ``appointment_write.AppointmentBudgetExhausted`` on an over-full
    page and ``patient_write.WriteUncertain``/``StoreUnavailable`` on an
    unusable ledger, so the caller can fail the whole read closed.
    """

    records = gateway.list_committed_appointment_receipts(
        MAX_BOOK_RECEIPTS, kind="book"
    )
    resolved = []
    aliases = set()
    native_ids = set()
    for record in records:
        target = _verify_receipt(settings, gateway, record, expected_alias=None)
        if target is None:
            raise appointment_write.AppointmentWriteError("unverifiable receipt")
        if (
            target.workspace_appointment_id in aliases
            or target.native_appointment_id in native_ids
        ):
            raise appointment_write.AppointmentWriteError("ambiguous receipts")
        aliases.add(target.workspace_appointment_id)
        native_ids.add(target.native_appointment_id)
        resolved.append(target)
    return resolved


def own_booking(gateway, settings, actor, workspace_appointment_id):
    """Resolve the current actor's own committed booking, or ``None``.

    Only an alias this site derives from the actor and the parsed operation key,
    backed by that actor's terminal ``book`` receipt, resolves. The static
    allowlist and every other actor's booking are deliberately absent, so a
    readable fixture or another clinician's record can never become writable.

    An unavailable, locked or uncertain historical ledger resolves nothing: the
    caller denies, no 500 escapes and the ledger is never written or repaired.
    A non-alias value returns before any ledger access at all.
    """

    operation_key = appointment_write.parse_alias(
        settings.epoch_secret, gateway.site, actor, workspace_appointment_id
    )
    if operation_key is None:
        return None
    try:
        receipt = gateway.lookup_appointment_receipt(
            actor, "book", operation_key
        )
    except (
        patient_write.WriteLocked,
        patient_write.WriteConflict,
        patient_write.StoreUnavailable,
        patient_write.WriteUncertain,
    ):
        return None
    if receipt is None:
        return None
    record = _ReceiptRecord(actor=actor, operation_key=operation_key, receipt=receipt)
    target = _verify_receipt(
        settings, gateway, record, expected_alias=workspace_appointment_id
    )
    if target is None:
        return None
    if target.workspace_appointment_id != workspace_appointment_id:
        return None
    return target


def resolve_write(gateway, settings, actor, workspace_appointment_id):
    """The native appointment this request may write, or ``None``.

    A static allowlist id — and therefore its readable fixture — is never
    writable. A historical sealed alias resolves only through the actor's own
    committed booking receipt, read-only. A value that is not alias-shaped may
    resolve as a native ``Patient Appointment`` docname, but only on the approved
    development site with the appointment write configuration and the current
    user's native document write permission. ``None`` means the caller denies;
    nothing is written and no historical ledger state is read for a native value.
    """

    if _static_lookup(settings, workspace_appointment_id) is not None:
        return None

    own = own_booking(gateway, settings, actor, workspace_appointment_id)
    if own is not None:
        return own

    if appointment_write.is_alias_shaped(workspace_appointment_id):
        # An alias-shaped value is never reinterpreted as a native docname.
        return None
    if not native_write_scope_enabled(gateway, settings):
        return None
    if gateway.native_appointment_can_write(workspace_appointment_id) is not True:
        return None
    return ResolvedAppointment(
        native_appointment_id=workspace_appointment_id,
        workspace_appointment_id=workspace_appointment_id,
        source=SOURCE_NATIVE,
    )


def resolve_patient(gateway, settings, actor, role, workspace_patient_id):
    """The native patient this request may name, or ``None``.

    Resolution is the converted lane's own: the static allowlist, a historical
    sealed create alias through its read-only committed receipt, or a native
    ``Patient`` docname the current user may read. Booking additionally requires
    the current user's native ``Patient Appointment`` create authority, which the
    endpoint checks separately.
    """

    try:
        resolved = aliases.resolve_read(
            gateway, settings, actor, role, workspace_patient_id
        )
    except (
        appointment_write.AppointmentWriteError,
        patient_write.StoreUnavailable,
        patient_write.WriteUncertain,
        patient_write.WriteLocked,
    ):
        return None
    return resolved.native_patient_id


def resolve_read(gateway, settings, actor, workspace_appointment_id):
    """Resolve one readable appointment without granting write authority.

    The static allowlist resolves as before. A booked alias resolves for its
    creator through the actor-bound receipt, or for a different clinician only
    through exactly one verified committed booking receipt. On the approved
    development site a native docname resolves too; the read itself still
    requires the current user's document and field-level permission. ``None``
    means the value is unknown; the caller denies.
    """

    native_appointment_id = _static_lookup(settings, workspace_appointment_id)
    if native_appointment_id is not None:
        return ResolvedAppointment(
            native_appointment_id=native_appointment_id,
            workspace_appointment_id=workspace_appointment_id,
            source=SOURCE_STATIC,
        )

    own = own_booking(gateway, settings, actor, workspace_appointment_id)
    if own is not None:
        return own

    if not appointment_write.is_alias_shaped(workspace_appointment_id):
        if aliases.native_read_scope_enabled(gateway):
            return ResolvedAppointment(
                native_appointment_id=workspace_appointment_id,
                workspace_appointment_id=workspace_appointment_id,
                source=SOURCE_NATIVE,
            )
        return None

    matches = [
        record
        for record in discover_booked(gateway, settings)
        if record.workspace_appointment_id == workspace_appointment_id
    ]
    if len(matches) != 1:
        return None
    return matches[0]


def checkin_patient_native_id(settings):
    """Return the configured dedicated check-in patient's native id."""

    if settings.appointment_checkin_patient is None:
        return None
    return native_patient_for(settings, settings.appointment_checkin_patient)


def _native_target_ids(gateway):
    """Bounded, permission-aware native appointment ids, or ``None``."""

    if not aliases.native_read_scope_enabled(gateway):
        return None
    names = gateway.list_readable_appointments(MAX_NATIVE_APPOINTMENTS)
    if not isinstance(names, (list, tuple)):
        return None
    return names


def write_gate_open(gateway, settings, native_appointment_id):
    """True only when the converted appointment write gate is open.

    The detail action flags must intersect this gate: the appointment write
    configuration, the executable native boundary, safe controller settings, the
    current user's document write authority and the linked-document reads. No
    historical fence or deployment marker is consulted. Any failure or exception
    is ``False``.
    """

    try:
        if gateway.native_appointment_boundary_problem() is not None:
            return False
        if not settings.appointment_write_enabled:
            return False
        if settings.appointment_medical_department is None:
            return False
        if settings.appointment_type is None:
            return False
        if gateway.healthcare_appointment_side_effects_unsafe() is not False:
            return False
        if (
            gateway.native_appointment_can_write(native_appointment_id)
            is not True
        ):
            return False
        for doctype, doc in (
            ("Company", settings.appointment_company),
            ("Appointment Type", settings.appointment_type),
            ("Medical Department", settings.appointment_medical_department),
            ("Gender", None),
        ):
            if gateway.native_doctype_can_read(doctype, doc) is not True:
                return False
        type_contract = gateway.native_appointment_type_contract(
            settings.appointment_type
        )
        if (
            type_contract is None
            or type_contract["allow_booking_for"] != "Department"
        ):
            return False
        return True
    except Exception:
        return False


def appointment_config_identity(settings, patient=None):
    """Expected configured identity for one resolved target.

    With an exact ``patient`` — the resolved target's own native id — only that
    patient is accepted. Without one, the configured synthetic allowlist set is
    accepted, which is the read-only detail default. Company, appointment type
    and medical department are always the exact configured values.
    """

    identity = {
        "company": settings.appointment_company,
        "appointment_type": settings.appointment_type,
        "department": settings.appointment_medical_department,
    }
    if patient is None:
        identity["patients"] = tuple(
            native for _workspace, native in settings.allowlist
        )
    else:
        identity["patient"] = patient
    return identity


def _action_flags(gateway, settings, actor, resolved, detail):
    """Return ``(can_reschedule, can_checkin)`` for one detail read.

    Every ``True`` intersects the converted gate, the non-mutating closed-world
    target check and the same shared eligibility rules the write endpoints use
    under the row lock. A native record is eligible for the caller who holds its
    native write permission; a historical booking is eligible for its creator.
    """

    if resolved.source == SOURCE_STATIC:
        return False, False
    if resolved.source == SOURCE_BOOKED and resolved.creator != actor:
        return False, False
    if not write_gate_open(gateway, settings, resolved.native_appointment_id):
        return False, False
    if (
        gateway.native_appointment_target_problem(
            resolved.native_appointment_id,
            expected=appointment_config_identity(settings, patient=detail["patient"]),
        )
        is not None
    ):
        return False, False

    today = gateway.site_today()
    if today is None:
        return False, False
    native_patient_id = checkin_patient_native_id(settings)
    can_reschedule = appointment_contract.reschedule_target_eligible(
        status=detail["status"],
        appointment_date=detail["appointment_date"],
        patient=detail["patient"],
        today=today,
        dedicated_patient=native_patient_id,
        has_receipt=False,
    )
    can_checkin = False
    if can_reschedule is False and detail["status"] in OPEN_STATUSES:
        # Target-scoped only: there is no cross-record uniqueness scan, because
        # a bounded page cannot establish uniqueness and native
        # ``check_in_appointment`` has no such rule. The locked status check in
        # the adapter is what refuses a second check-in of the same record.
        can_checkin = appointment_contract.checkin_target_eligible(
            status=detail["status"],
            appointment_date=detail["appointment_date"],
            today=today,
            patient=detail["patient"],
            dedicated_patient=native_patient_id,
            has_receipt=False,
        )
    return can_reschedule, can_checkin


def _item_for(settings, gateway, workspace_appointment_id, native_appointment_id):
    """Read one native row for the list; ``None`` omits an unmappable patient."""

    detail = gateway.native_appointment_view(native_appointment_id)
    if detail is None:
        gateway.deny()
    try:
        patient = detail["patient"]
        appointment_date = detail["appointment_date"]
        appointment_time = detail["appointment_time"]
        status = detail["status"]
    except (KeyError, TypeError):
        gateway.deny()

    workspace_patient_id = patient_reference(gateway, settings, patient)
    if workspace_patient_id is None:
        return None
    try:
        return dto.appointment_item(
            workspace_patient_id=workspace_patient_id,
            appointment_id=workspace_appointment_id,
            appointment_date=appointment_date,
            appointment_time=appointment_time,
            status=status,
        )
    except ValueError:
        gateway.deny()


def _production_doctor_practitioner(gateway, production):
    """Resolve active Doctor identity once per request; other roles are unchanged."""
    if production[2] != "DOC":
        return None
    practitioner = gateway.native_appointment_doctor_practitioner(production[1].user)
    if not practitioner:
        gateway.deny()
    return practitioner


_INDETERMINATE_RECEPTION = object()


def _reception_membership(gateway, role, roles):
    profile = gateway.setting("clinic_ui_production_reception_appointment_read")
    if profile is None or profile is False or role != "REC":
        return None
    def valid_id(value):
        return is_valid_text(value, 140) and value == value.strip()
    if not isinstance(profile, dict) or not isinstance(roles, tuple) or any(not valid_id(role) for role in roles):
        return _INDETERMINATE_RECEPTION
    bundles = profile.get("role_bundles")
    if (
        not isinstance(bundles, list) or not bundles or len(bundles) > 100
        or any(not isinstance(bundle, list) or not bundle or len(bundle) > 100
               or any(not valid_id(role) for role in bundle)
               or len(set(bundle)) != len(bundle) for bundle in bundles)
    ):
        return _INDETERMINATE_RECEPTION
    if not any(set(roles) == set(bundle) for bundle in bundles):
        return None
    return profile


def _reception_profile(gateway, production):
    profile = _reception_profile_for_roles(gateway, production[2], production[3])
    if profile is None:
        return None
    from clinic_ui.endpoints import production_read
    request = gateway.frappe.local.request
    if request.headers.get("X-Clinic-Workspace") != "REC" or not request.headers.get("X-Clinic-Session-Epoch"):
        gateway.deny()
    production_read.require_browser_session(gateway, production[1])
    return profile

def _reception_profile_for_roles(gateway, role, roles, *, deny=True):
    profile = _reception_membership(gateway, role, roles)
    if profile is None:
        return None
    def invalid():
        if deny:
            gateway.deny()
        return None
    keys = {"site", "company", "service_units", "role_bundles"}
    if not isinstance(profile, dict) or not (
        (set(profile) == keys | {"patient_naming_series"}
         and profile["patient_naming_series"] == "HLC-PAT-.YYYY.-")
        or (set(profile) == keys | {"patient_identity_mode"}
            and profile["patient_identity_mode"] == "native")
    ):
        return invalid()
    units = profile["service_units"]
    def valid_id(value):
        return is_valid_text(value, 140) and value == value.strip()
    if (
        profile["site"] != gateway.site or not valid_id(profile["company"])
        or not isinstance(units, list) or not units or len(units) > 100
        or any(not valid_id(unit) for unit in units) or len(set(units)) != len(units)
    ):
        return invalid()
    if gateway.native_reception_appointment_profile_valid(profile) is not True:
        return invalid()
    return profile

def _require_current_reception_unit(gateway, locked, profile):
    unit = getattr(locked, "service_unit", None)
    row = gateway.frappe.db.get_value(
        "Healthcare Service Unit", unit, ["name", "company", "is_group", "allow_appointments"],
        as_dict=True, for_update=True,
    )
    if (not row or row.get("name") != unit or row.get("company") != profile["company"]
        or row.get("is_group") != 0 or row.get("allow_appointments") != 1):
        gateway.deny()

def require_reception_worker_scope(gateway, locked, scope):
    """Reauthorize one already-locked REC appointment without browser context."""
    from clinic_ui.core import config, policy
    from clinic_ui.runtime import production_site
    from clinic_ui.runtime.frappe_gateway import APPOINTMENT_DOCFIELD_FIELDS
    try:
        frappe = gateway.frappe
        actor = frappe.session.user
        if (not isinstance(actor, str) or not actor or actor in ("Guest", "Administrator")
            or gateway.setting("clinic_ui_production_read_enabled") is not True
            or production_site.enrolled(frappe, gateway.site, frappe.conf) is not True):
            gateway.deny()
        rows = frappe.db.get_values(
            "Has Role", {"parent": actor, "parenttype": "User"}, "role",
            order_by="name asc", for_update=True, cache=False,
        )
        if (not isinstance(rows, (list, tuple))
            or any(not isinstance(row, (tuple, list)) or len(row) != 1
                   or not isinstance(row[0], str) or not row[0] for row in rows)):
            gateway.deny()
        roles = tuple(row[0] for row in rows if row[0] not in policy.AUTOMATIC_FRAMEWORK_ROLES)
        role_map = config._role_map(gateway.setting("clinic_ui_production_role_map"))
        if (not isinstance(roles, tuple) or role_map is None
            or any(name.casefold() in {"all", "guest", "desk user", "administrator"}
                   for _, names in role_map for name in names)
            or "REC" not in policy._matching_codes(set(roles), dict(role_map))):
            gateway.deny()
        profile = _reception_profile_for_roles(gateway, "REC", roles)
        if (profile is None or scope.company != profile["company"]
            or gateway.site_today() != scope.clinic_date
            or gateway._text_value(getattr(locked, "appointment_date", None)) != scope.clinic_date
            or getattr(locked, "company", None) != scope.company
            or getattr(locked, "service_unit", None) not in profile["service_units"]
            or not frappe.has_permission("Patient Appointment", ptype="read", doc=locked, user=actor)):
            gateway.deny()
        _require_current_reception_unit(gateway, locked, profile)
        fields = APPOINTMENT_DOCFIELD_FIELDS + ("patient_name", "company", "service_unit")
        if not gateway._queue_fields_readable(fields):
            gateway.deny()
        row = {}
        for field in fields:
            value = getattr(locked, field, None)
            value = gateway._time_value(value) if field == "appointment_time" else gateway._text_value(value)
            if not isinstance(value, str) or not value.strip():
                gateway.deny()
            if field in ("company", "service_unit") and value != value.strip():
                gateway.deny()
            row[field] = value if field in ("patient", "patient_name") else value.strip()
        item = _production_appointment(gateway, locked.name, profile=profile, strict=True, reception_row=row)
        if not item or item.get("appointment_id") != locked.name:
            gateway.deny()
    except Exception:
        gateway.deny()


def require_current_production_role(gateway, expected=None):
    """Bind selected production workspace to current locked native roles."""
    from clinic_ui.core import policy
    from clinic_ui.endpoints import production_read
    production = production_read.authorize_if_selected(gateway, policy.SUPPORTED_ROLE_CODES, include_roles=True)
    if production is None:
        if expected is not None:
            gateway.deny()
        return None
    try:
        settings, view, role, _ = production
        if (expected is not None and role != expected) or gateway.frappe.session.user != view.user:
            gateway.deny()
        if gateway.frappe.db.get_value("User", view.user, "enabled", for_update=True) != 1:
            gateway.deny()
        rows = gateway.frappe.db.get_values(
            "Has Role", {"parent": view.user, "parenttype": "User"}, "role",
            order_by="name asc", for_update=True, cache=False,
        )
        if (not isinstance(rows, (list, tuple))
            or any(not isinstance(row, (tuple, list)) or len(row) != 1
                   or not isinstance(row[0], str) or not row[0] for row in rows)
            or role not in policy._matching_codes({row[0] for row in rows}, settings.as_role_map())):
            gateway.deny()
    except Exception:
        gateway.deny()
    roles = tuple(row[0] for row in rows if row[0] not in policy.AUTOMATIC_FRAMEWORK_ROLES)
    return production[:3] + (roles,)

def require_reception_mutation_scope(gateway, appointment_id, *, authorized_patient=None,
                                     locked=None, require_rec=False, before_patient_creation=None):
    """Narrow production REC mutations to one locked current queue row."""
    from datetime import date
    from clinic_ui.runtime.frappe_gateway import APPOINTMENT_DOCFIELD_FIELDS
    production = require_current_production_role(gateway)
    if production is None or production[2] != "REC":
        if require_rec:
            gateway.deny()
        return
    profile = _reception_profile(gateway, production)
    if profile is None:
        gateway.deny()
    native = profile.get("patient_identity_mode") == "native"
    try:
        clinic_date = gateway.site_today()
        if not isinstance(clinic_date, str) or date.fromisoformat(clinic_date).isoformat() != clinic_date:
            gateway.deny()
        if locked is None:
            locked = gateway.frappe.get_doc("Patient Appointment", appointment_id, for_update=True)
        elif native and not _matches_current_reception_row(
            gateway, "Patient Appointment", appointment_id,
            {"name": appointment_id, "patient": getattr(locked, "patient", None),
             "creation": getattr(locked, "creation", None)},
        ):
            gateway.deny()
        locked_date = gateway._text_value(getattr(locked, "appointment_date", None))
        patient = getattr(locked, "patient", None)
        if (locked.name != appointment_id or locked_date != clinic_date
            or getattr(locked, "company", None) != profile["company"]
            or getattr(locked, "service_unit", None) not in profile["service_units"]
            or (authorized_patient is not None and patient != authorized_patient)
            or not gateway.frappe.has_permission("Patient Appointment", ptype="read",
                                                 doc=locked, user=gateway.frappe.session.user)):
            gateway.deny()
        if authorized_patient is not None:
            locked.check_permission("write")
            patient_doc = gateway.frappe.get_doc("Patient", patient, for_update=True)
            if patient_doc.name != patient:
                gateway.deny()
            patient_doc.check_permission("read")
        bound_creation = None
        if before_patient_creation is not None:
            if not native or authorized_patient is not None:
                gateway.deny()
            bound_creation = datetime.fromisoformat(before_patient_creation)
            if (bound_creation.tzinfo is not None or str(bound_creation) != before_patient_creation
                or not is_valid_text(patient, 140) or patient != patient.strip()
                or not _matches_current_reception_row(
                    gateway, "Patient", patient, {"name": patient, "creation": bound_creation},
                )):
                gateway.deny()
            # Parent lock above is NOWAIT; full document permission can use
            # child rows. Do not take the Unit lock before loading this doc.
            frappe = gateway.frappe
            patient_doc = frappe.get_doc("Patient", patient, for_update=True)
            if patient_doc.name != patient or patient_doc.creation != bound_creation:
                gateway.deny()
            permission = frappe.has_permission("Patient", ptype="read", doc=patient_doc, user=frappe.session.user)
            if type(permission) not in (bool, int) or permission != 1:
                gateway.deny()
            unit = getattr(locked, "service_unit", None)
            if not unit or frappe.db.get_value(
                "Healthcare Service Unit", unit, "name", cache=False, for_update=True, wait=False,
            ) != unit:
                gateway.deny()
        _require_current_reception_unit(gateway, locked, profile)
        fields = APPOINTMENT_DOCFIELD_FIELDS + ("patient_name", "company", "service_unit")
        if not gateway._queue_fields_readable(fields):
            gateway.deny()
        row = {}
        for field in fields:
            value = getattr(locked, field, None)
            value = gateway._time_value(value) if field == "appointment_time" else gateway._text_value(value)
            if not isinstance(value, str) or not value.strip():
                gateway.deny()
            if field in ("company", "service_unit") and value != value.strip():
                gateway.deny()
            row[field] = value if field in ("patient", "patient_name") else value.strip()
        if native:
            item, identity = _reception_appointment(
                gateway, appointment_id, profile, strict=True, reception_row=row,
            )
            if identity is None or identity.name != patient:
                gateway.deny()
            if bound_creation is not None:
                if identity.creation != bound_creation:
                    gateway.deny()
            elif not _matches_current_reception_row(
                gateway, "Patient", identity.name, {"name": identity.name, "creation": identity.creation},
            ):
                gateway.deny()
        else:
            item = _production_appointment(gateway, appointment_id, profile=profile, strict=True,
                                           reception_row=row)
            if item and item.get("patient_number") != patient:
                gateway.deny()
        if not item or item.get("appointment_id") != appointment_id or item.get("appointment_date") != locked_date:
            gateway.deny()
        return clinic_date, profile["company"]
    except Exception:
        gateway.deny()


def _matches_current_reception_row(gateway, doctype, name, expected):
    """Use an exact NOWAIT current read, including when the caller holds the unit."""
    db = gateway.frappe.db
    if db.db_type != "mariadb" or not isinstance(expected.get("creation"), datetime):
        return False
    row = db.get_value(
        doctype, {"name": name}, list(expected), as_dict=True, cache=False,
        for_update=True, wait=False, order_by=None,
    )
    return isinstance(row, dict) and row == expected


@dataclass(frozen=True, repr=False)
class _ReceptionPatientIdentity:
    name: str
    creation: datetime


def _reception_appointment(gateway, appointment_id, profile, *, detail=False, strict=False, reception_row=None, production=None):
    """Build limited projection and keep source Patient generation out of it."""
    import re
    import unicodedata

    native = profile.get("patient_identity_mode") == "native"
    try:
        row = (reception_row if reception_row is not None else
               gateway.native_reception_appointment(appointment_id, detail=detail, strict=True)
               if strict or native else gateway.native_reception_appointment(appointment_id, detail=detail))
    except Exception:
        gateway.deny()
    if not isinstance(row, dict) or row.get("company") != profile["company"] or row.get("service_unit") not in profile["service_units"]:
        return None, None
    patient, display = row.get("patient"), row.get("patient_name")
    if strict or native:
        if display == "XXXXXXXX" or (native and patient == "XXXXXXXX"):
            return None, None
        if (not is_valid_text(patient, 140) or patient != patient.strip()
            or "<" in patient or ">" in patient
            or any(unicodedata.category(char) in ("Cc", "Cf", "Cs") for char in patient)):
            gateway.deny()
        if not native and not re.fullmatch(r"HLC-PAT-[0-9]{4}-[0-9]{5,}", patient, re.ASCII):
            return None, None
        if (not is_valid_text(display, 140) or display != display.strip()
            or "<" in display or ">" in display
            or any(unicodedata.category(char) in ("Cc", "Cf", "Cs") for char in display)):
            gateway.deny()
    if (not native and (not isinstance(patient, str) or len(patient) > 140
        or not re.fullmatch(r"HLC-PAT-[0-9]{4}-[0-9]{5,}", patient, re.ASCII))
        or not is_valid_text(display, 140) or display != display.strip()
        or display == "XXXXXXXX" or "<" in display or ">" in display
        or any(unicodedata.category(char) in ("Cc", "Cf", "Cs") for char in display)):
        return None, None
    identity = None
    if native:
        # An independently authorized name may also be the naming value.
        # Do not present an exact number/phone-like link as the display name.
        if display == patient and re.fullmatch(r"[\d+(). -]+", display) and any(c.isdecimal() for c in display):
            return None, None
        try:
            creation = gateway.queue_patient_creation(
                patient, exact_generation=True, expected_label=display if display == patient else None,
            )
            if creation is None:
                return None, None
            if not isinstance(creation, datetime) or creation.tzinfo is not None:
                raise ValueError("patient creation unavailable")
            identity = _ReceptionPatientIdentity(patient, creation)
        except Exception:
            gateway.deny()
    try:
        fields = dict(appointment_id=appointment_id, appointment_date=row["appointment_date"],
                      appointment_time=row["appointment_time"], status=row["status"])
        item = dto.appointment_item(workspace_patient_id="patient", **fields)
        del item["workspace_patient_id"]
        item.update(patient_number=None if native else patient, patient_display_name=display)
        if detail:
            dto.appointment_detail(workspace_patient_id="patient", modified=row["modified"], **fields)
            item.update(modified=row["modified"], can_reschedule=False, can_checkin=False, can_cancel=False)
            if production is not None:
                from clinic_ui.runtime import production_appointment_changes
                production_appointment_changes.decorate_detail(
                    gateway, appointment_id, profile, production, row, item,
                )
        return item, identity
    except (KeyError, TypeError, ValueError):
        if strict:
            gateway.deny()
        return None, None


def _production_appointment(gateway, appointment_id, *, detail=False, reception=False, practitioner=None, profile=None, strict=False, reception_row=None, production=None, appointment_row=None):
    from clinic_ui.core import production_patient_ref
    from clinic_ui.endpoints import production_read
    from clinic_ui.runtime.production_read_gateway import exact_readable, patient_creation

    if profile is not None:
        item, _ = _reception_appointment(
            gateway, appointment_id, profile, detail=detail, strict=strict,
            reception_row=reception_row, production=production,
        )
        return item
    try:
        row = (
            appointment_row if appointment_row is not None else
            gateway.native_doctor_appointment(appointment_id, practitioner, detail=detail)
            if practitioner is not None
            else gateway.native_appointment_detail(appointment_id)
            if detail else gateway.native_appointment_view(appointment_id, strict=True)
            if strict else gateway.native_appointment_view(appointment_id)
        )
    except Exception:
        if strict:
            gateway.deny()
        raise
    if not isinstance(row, dict):
        return None
    patient = row.get("patient")
    if not is_valid_text(patient, 256) or patient.startswith(patient_alias.PREFIX):
        if strict:
            gateway.deny()
        return None
    if strict:
        try:
            creation = (
                gateway.queue_patient_creation(patient, exact_generation=True)
                if appointment_row is not None else gateway.queue_patient_creation(patient)
            )
        except Exception:
            gateway.deny()
    else:
        if not exact_readable(gateway, "Patient", patient) or gateway.native_patient_can_read(patient) is not True:
            return None
        creation = patient_creation(gateway, patient)
    if creation is None:
        return None
    try:
        patient_ref = production_patient_ref.encode(
            production_read.patient_ref_key(gateway), gateway.site, patient, creation
        )
        fields = dict(
            workspace_patient_id=patient_ref,
            appointment_id=appointment_id,
            appointment_date=row["appointment_date"],
            appointment_time=row["appointment_time"],
            status=row["status"],
        )
        if not detail:
            return dto.appointment_item(**fields)
        result = dto.appointment_read(
            dto.appointment_detail(**fields, modified=row["modified"])
        )
        result["is_fixture"] = False
        result["native_appointment_id"] = appointment_id
        result["native_checkin_enabled"] = False
        if reception:
            display_name = gateway.native_patient_display_name(patient)
            if is_valid_text(display_name, 140) and display_name.strip() != patient:
                result["patient_display_name"] = display_name.strip()
        return result
    except (KeyError, TypeError, ValueError):
        if strict:
            gateway.deny()
        return None


def _native_appointment_name_set(names):
    if not isinstance(names, (list, tuple)):
        return None
    seen = set()
    for name in names:
        if (
            not is_valid_text(name, appointment_write.MAX_APPOINTMENT_ID_LENGTH)
            or name != name.strip()
            or name.startswith(appointment_write.ALIAS_PREFIX)
            or name in seen
        ):
            return None
        seen.add(name)
    return seen


def calendar(gateway, view, date=None):
    from clinic_ui.endpoints import production_read

    common.begin(gateway)
    production = production_read.authorize_if_selected(
        gateway, {"REC", "DOC"}, begun=True, include_roles=True, strict_selection=True,
    )
    if production is None or view not in ("day", "week", "list"):
        gateway.deny()
    profile = _reception_profile_for_roles(gateway, production[2], production[3])
    if production[2] == "REC" and profile is None:
        gateway.deny()
    practitioner = _production_doctor_practitioner(gateway, production)
    site_today = gateway.site_today()
    try:
        today = calendar_date.fromisoformat(site_today)
        start = today if date is None else calendar_date.fromisoformat(date)
        if today.isoformat() != site_today or (date is not None and start.isoformat() != date):
            raise ValueError("invalid calendar date")
        end = start + timedelta(days=0 if view == "day" else 6)
    except (TypeError, ValueError, OverflowError):
        gateway.deny()
    start_date, end_date = start.isoformat(), end.isoformat()
    scope = ({"company": profile["company"], "service_units": profile["service_units"]}
             if profile is not None else {"practitioner": practitioner})
    names = gateway.list_readable_appointments_for_window(start_date, end_date, **scope)
    if _native_appointment_name_set(names) is None:
        gateway.deny()

    items = []
    for name in names:
        try:
            row = gateway.native_calendar_appointment(name, **scope)
            if row is None:
                continue
            day = row["appointment_date"]
            if calendar_date.fromisoformat(day).isoformat() != day:
                raise ValueError("invalid appointment date")
            if not start_date <= day <= end_date:
                continue
            # The legacy REC row does not itself recheck the underlying Patient.
            if (profile is not None and profile.get("patient_identity_mode") != "native"
                and gateway.queue_patient_creation(row["patient"], exact_generation=True) is None):
                continue
        except Exception:
            gateway.deny()
        if profile is not None:
            item, _identity = _reception_appointment(
                gateway, name, profile, strict=True, reception_row=row,
            )
        else:
            item = _production_appointment(gateway, name, strict=True, appointment_row=row)
        if item is not None:
            items.append(dict(item, practitioner=row["calendar_practitioner"],
                              appointment_type=row["appointment_type"]))
    items.sort(key=lambda item: (
        item["appointment_date"],
        item["appointment_time"] if len(item["appointment_time"]) != 5 else item["appointment_time"] + ":00",
        item["appointment_id"],
    ))
    return {"view": view, "site_today": site_today, "start_date": start_date, "end_date": end_date, "items": items}


def synthetic_appointments(gateway, projection=None):
    from clinic_ui.endpoints import production_read

    if projection is not None:
        common.begin(gateway)
        if projection not in ("doctor_assigned", "reception_queue"):
            gateway.deny()
    production = production_read.authorize_if_selected(
        gateway, APPOINTMENT_ROLE_CODES, begun=projection is not None, include_roles=True
    )
    if projection is not None:
        expected_role = "REC" if projection == "reception_queue" else "DOC"
        if production is None or production[2] != expected_role:
            gateway.deny()
        if projection == "reception_queue":
            headers = gateway.frappe.local.request.headers
            if headers.get("X-Clinic-Workspace") != "REC" or not headers.get("X-Clinic-Session-Epoch"):
                gateway.deny()
            production_read.require_browser_session(gateway, production[1])
    if production is not None:
        profile = _reception_profile(gateway, production)
        practitioner = _production_doctor_practitioner(gateway, production)
        clinic_date = gateway.site_today() if projection == "reception_queue" else None
        if projection == "reception_queue":
            from datetime import date
            try:
                if not isinstance(clinic_date, str) or date.fromisoformat(clinic_date).isoformat() != clinic_date:
                    gateway.deny()
            except ValueError:
                gateway.deny()
            if profile is None:
                names = gateway.list_readable_appointments_for_date(clinic_date)
            else:
                names = gateway.list_readable_appointments_for_date(
                    clinic_date,
                    company=profile["company"], service_units=profile["service_units"],
                )
        else:
            names = gateway.list_readable_appointments(MAX_NATIVE_APPOINTMENTS + 1)
            if not isinstance(names, (list, tuple)) or len(names) > MAX_NATIVE_APPOINTMENTS:
                gateway.deny()
        if _native_appointment_name_set(names) is None:
            gateway.deny()
        items = []
        for name in names:
            item = _production_appointment(gateway, name, practitioner=practitioner, profile=profile,
                                           strict=projection == "reception_queue")
            if item is not None:
                if projection == "reception_queue":
                    if item["appointment_date"] != clinic_date:
                        gateway.deny()
                    item.pop("workspace_patient_id", None)
                items.append(item)
        if projection == "reception_queue":
            items.sort(key=lambda item: (item["appointment_time"] + (":00" if len(item["appointment_time"]) == 5 else ""), item["appointment_id"]))
            return {"projection": "reception_queue", "clinic_date": clinic_date, "items": items}
        try:
            result = dto.build_appointments(items, reception=profile is not None)
            if profile is not None:
                result["projection"] = "reception_read_only"
            elif projection is not None:
                result["projection"] = "doctor_assigned"
            return result
        except ValueError:
            gateway.deny()
    settings, _session, _role = common.authorize(gateway, APPOINTMENT_ROLE_CODES)

    items = []
    for workspace_appointment_id, native_appointment_id in (
        settings.appointment_allowlist
    ):
        item = _item_for(
            settings, gateway, workspace_appointment_id, native_appointment_id
        )
        if item is not None:
            items.append(item)
        else:
            # A static row whose patient is outside the allowlist is omitted,
            # preserving the existing read contract.
            continue

    try:
        booked = discover_booked(gateway, settings)
    except (
        appointment_write.AppointmentWriteError,
        appointment_write.AppointmentBudgetExhausted,
    ):
        # An over-full page or an unverifiable/ambiguous receipt fails closed;
        # a truncated list must never look complete.
        gateway.deny()
    except (
        patient_write.WriteLocked,
        patient_write.StoreUnavailable,
        patient_write.WriteUncertain,
    ):
        # The historical ledger is unavailable, so no booked record can be
        # verified. The converted native slice and the static read contract are
        # preserved without inventing rows.
        booked = []

    seen_native = {
        native_appointment_id
        for _workspace, native_appointment_id in settings.appointment_allowlist
    }
    for target in booked:
        if target.native_appointment_id in seen_native:
            # Ambiguous historical evidence fails the whole read closed.
            gateway.deny()
        seen_native.add(target.native_appointment_id)
        item = _item_for(
            settings,
            gateway,
            target.workspace_appointment_id,
            target.native_appointment_id,
        )
        if item is None:
            # The current user cannot read the patient behind this booking; an
            # inaccessible appointment is omitted rather than described.
            continue
        items.append(item)

    available = dto.MAX_APPOINTMENT_ITEMS - len(items)
    native_ids = _native_target_ids(gateway) if available > 0 else None
    if native_ids is not None:
        for native_appointment_id in native_ids[:available]:
            if not is_valid_text(
                native_appointment_id, appointment_write.MAX_APPOINTMENT_ID_LENGTH
            ):
                continue
            if native_appointment_id in seen_native:
                # A historical alias or a static row already represents it; the
                # native docname is not listed a second time.
                continue
            item = _item_for(
                settings, gateway, native_appointment_id, native_appointment_id
            )
            if item is None:
                continue
            seen_native.add(native_appointment_id)
            items.append(item)

    try:
        return dto.build_appointments(items)
    except ValueError:
        gateway.deny()


def appointment_detail(gateway, workspace_appointment_id=None, include_encounter_policy=None):
    """Return one versioned appointment with explicit action eligibility."""

    if include_encounter_policy not in (None, "1"):
        common.begin(gateway)
        gateway.deny()

    from clinic_ui.endpoints import production_read
    from clinic_ui.runtime.production_read_gateway import exact_readable

    production = production_read.authorize_if_selected(gateway, APPOINTMENT_ROLE_CODES, include_roles=True)
    if production is not None:
        profile = _reception_profile(gateway, production)
        appointment_id = workspace_appointment_id
        if (
            not is_valid_text(appointment_id, appointment_write.MAX_APPOINTMENT_ID_LENGTH)
            or appointment_id.startswith(appointment_write.ALIAS_PREFIX)
        ):
            gateway.deny()
        if not exact_readable(gateway, "Patient Appointment", appointment_id):
            gateway.deny()
        practitioner = _production_doctor_practitioner(gateway, production)
        native = profile is not None and profile.get("patient_identity_mode") == "native"
        if native:
            result, identity = _reception_appointment(
                gateway, appointment_id, profile, detail=True, production=production,
            )
        else:
            result = _production_appointment(
                gateway, appointment_id, detail=True, reception=production[2] == "REC",
                practitioner=practitioner, profile=profile, production=production,
            )
        if result is None:
            gateway.deny()
        if profile is not None:
            # Queue checks are advisory here: failure must not hide an otherwise
            # readable detail. Compare the strict snapshot to the detail shown.
            try:
                from datetime import date
                clinic_date = gateway.site_today()
                if not isinstance(clinic_date, str) or date.fromisoformat(clinic_date).isoformat() != clinic_date:
                    raise ValueError("invalid clinic date")
                filters = {"company": profile["company"], "service_units": profile["service_units"]} if native else {}
                names = _native_appointment_name_set(
                    gateway.list_readable_appointments_for_date(clinic_date, **filters)
                )
                if names is not None and appointment_id in names:
                    if native:
                        queue_item, queue_identity = _reception_appointment(gateway, appointment_id, profile, strict=True)
                    else:
                        queue_item = _production_appointment(gateway, appointment_id, profile=profile, strict=True)
                    if ((not native or identity == queue_identity)
                        and queue_item is not None and queue_item["appointment_date"] == clinic_date
                        and all(result.get(key) == value for key, value in queue_item.items())):
                        result["reception_intake_eligible"] = True
            except Exception:
                pass
            return result
        if include_encounter_policy == "1":
            result["encounter_launch_policy"] = "production"
        result["native_checkin_enabled"] = False
        return result

    settings, view, role = common.authorize(gateway, APPOINTMENT_ROLE_CODES)

    if not is_valid_text(
        workspace_appointment_id, appointment_write.MAX_WORKSPACE_ID_LENGTH
    ):
        gateway.deny()

    try:
        resolved = resolve_read(
            gateway, settings, view.user, workspace_appointment_id
        )
    except (
        appointment_write.AppointmentWriteError,
        appointment_write.AppointmentBudgetExhausted,
        patient_write.WriteLocked,
        patient_write.StoreUnavailable,
        patient_write.WriteUncertain,
    ):
        gateway.deny()

    if resolved is None:
        gateway.deny()

    detail = gateway.native_appointment_detail(resolved.native_appointment_id)
    if detail is None:
        gateway.deny()
    try:
        patient = detail["patient"]
    except (KeyError, TypeError):
        gateway.deny()

    # Booking, detail and check-in each enforce the current user's own Patient
    # read authority; configuration alone is never permission to read a patient.
    if gateway.native_patient_can_read(patient) is not True:
        gateway.deny()

    workspace_patient_id = patient_reference(gateway, settings, patient)
    if workspace_patient_id is None:
        gateway.deny()

    try:
        payload = dto.appointment_detail(
            workspace_patient_id=workspace_patient_id,
            appointment_id=resolved.workspace_appointment_id,
            appointment_date=detail["appointment_date"],
            appointment_time=detail["appointment_time"],
            status=detail["status"],
            modified=detail["modified"],
        )
    except (KeyError, TypeError, ValueError):
        gateway.deny()

    can_reschedule, can_checkin = _action_flags(
        gateway, settings, view.user, resolved, detail
    )
    try:
        result = dto.appointment_read(
            payload,
            can_reschedule=can_reschedule,
            can_checkin=can_checkin,
        )
        result["is_fixture"] = resolved.source == SOURCE_STATIC
        if not result["is_fixture"]:
            result["native_appointment_id"] = resolved.native_appointment_id
            if include_encounter_policy == "1":
                result["encounter_launch_policy"] = "legacy"
        return result
    except ValueError:
        gateway.deny()
