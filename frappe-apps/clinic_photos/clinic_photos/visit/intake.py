"""Private visit upload intake; no HTTP entry point."""
from dataclasses import replace
from clinic_photos.access import frappe_context

from clinic_photos.publication import journal, validation
from clinic_photos.publication.contracts import (
    BeforeScope, PublicationValidationError, SaveRequest, VisitBinding, VISIT_ORIGINAL_CREATE,
)
from clinic_photos.visit import actor, capture, state
from clinic_photos.visit.runtime import enabled_for_site

_FIELDS = {"appointment", "slot", "body_area", "viewpoint", "request_key", "image_base64"}


def _reception_scope(appointment):
    import frappe
    from clinic_ui.endpoints.appointments import require_reception_mutation_scope, require_reception_worker_scope
    from clinic_ui.runtime.frappe_gateway import Gateway
    gateway = Gateway(frappe)
    day, company = require_reception_mutation_scope(
        gateway, appointment.name, locked=appointment, require_rec=True
    )
    scope = BeforeScope(version=1, kind="REC", clinic_date=day, company=company)
    require_reception_worker_scope(gateway, appointment, scope)
    return scope

def _require_current_production_role(role):
    import frappe
    from clinic_ui.endpoints.appointments import require_current_production_role
    from clinic_ui.runtime.frappe_gateway import Gateway
    require_current_production_role(Gateway(frappe), expected=role)

def stage_visit_upload(payload, *, on_created=None, production_role=None):
    """Stage a verified visit request in the caller's transaction, never commit."""
    import frappe

    if type(payload) is not dict or payload.get("slot") not in ("Before", "After"):
        raise PublicationValidationError("Invalid visit photo request")
    if production_role not in (None, "REC", "DOC", "ADM"):
        raise PublicationValidationError("Invalid visit photo request")
    fields = _FIELDS | ({"encounter"} if payload["slot"] == "After" and "encounter" in payload else set())
    if set(payload) != fields:
        raise PublicationValidationError("Invalid visit photo request")
    for field in ("appointment", "body_area", "viewpoint"):
        value = validation.require_reference(payload[field])
        if not value.isprintable():
            raise PublicationValidationError("Invalid visit photo request")
    validation.require_request_key(payload["request_key"])
    if "encounter" in payload:
        encounter_name = validation.require_reference(payload["encounter"])
        if not encounter_name.isprintable():
            raise PublicationValidationError("Invalid visit photo request")
    else:
        encounter_name = None
    image = validation.decode_image_base64(payload["image_base64"])
    validation.validate_image_bytes(image)

    site = getattr(frappe.local, "site", None)
    if not enabled_for_site(site, getattr(frappe, "conf", None)):
        raise frappe.PermissionError("Visit photo capture is not permitted")
    user = actor.require_visit_actor(doctor=payload["slot"] == "After")
    if user != getattr(frappe.session, "user", None):
        raise frappe.PermissionError("Visit photo capture is not permitted")

    encounter = None
    if encounter_name:
        encounter = frappe.get_doc("Patient Encounter", encounter_name, for_update=True)
        if encounter.name != encounter_name or not encounter.creation:
            raise frappe.PermissionError("Visit photo capture is not permitted")
    appointment, visit = state.lock_visit(payload["appointment"])
    if (appointment.name != payload["appointment"] or not appointment.patient or
        not appointment.creation or not visit or visit.consent_granted != 1 or
        visit.appointment_creation != str(appointment.creation) or
        not visit.patient_creation or not visit.active_grant_audit):
        raise frappe.PermissionError("Visit photo capture is not permitted")

    doctor_practitioner = None
    if payload["slot"] == "After" and encounter is None:
        doctor_practitioner = getattr(appointment, "practitioner", None)
        if not doctor_practitioner:
            raise frappe.PermissionError("Visit photo capture is not permitted")
    scope = None
    if payload["slot"] == "Before":
        if production_role == "REC":
            scope = _reception_scope(appointment)
        elif production_role in ("DOC", "ADM"):
            _require_current_production_role(production_role)
            scope = BeforeScope(version=1, kind="non_REC", clinic_date=None, company=None)
    binding = VisitBinding(
        appointment=appointment.name, patient=appointment.patient, slot=payload["slot"],
        encounter=encounter.name if encounter else None,
        body_area=payload["body_area"], viewpoint=payload["viewpoint"],
        appointment_creation=str(appointment.creation),
        patient_creation=visit.patient_creation,
        encounter_creation=str(encounter.creation) if encounter else None,
        grant_audit=visit.active_grant_audit, before_scope=scope,
        doctor_practitioner=doctor_practitioner,
    )
    request = SaveRequest(
        kind=VISIT_ORIGINAL_CREATE, request_key=payload["request_key"],
        image_bytes=image, visit_binding=binding,
    )
    legacy_existing = None
    if scope is not None:
        identity = journal.identity_digest(site, user, VISIT_ORIGINAL_CREATE, request.request_key)
        existing = frappe_context.get_save_operation_by_identity(identity)
        if existing is not None:
            operation = journal.load_verified_operation(existing["name"])
            legacy_request = replace(request, visit_binding=replace(binding, before_scope=None))
            if (operation.id == existing["name"] and operation.actor == user and operation.site == site
                and operation.kind == VISIT_ORIGINAL_CREATE and operation.request_key == request.request_key
                and operation.request == legacy_request):
                request = legacy_request
                binding = legacy_request.visit_binding
                legacy_existing = existing
    # A filled slot is always a refusal, including a replay; use status/readback.
    capture.check_slot_availability(binding)
    if legacy_existing is not None:
        journal.require_visit_authorization(request, user, site)
        return journal._resolve_existing(legacy_existing, journal.payload_digest(request))
    if on_created is None:
        return journal.stage_submission(request, actor=user, site=site)
    return journal.stage_submission(request, actor=user, site=site, on_created=on_created)
