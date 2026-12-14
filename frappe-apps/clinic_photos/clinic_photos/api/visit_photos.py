"""Authenticated visit-photo history and consent endpoints."""

import hashlib

from clinic_photos.api import photo_save
from clinic_photos.access.storage import is_canonical_visit_key
from clinic_photos.publication import validation
from clinic_photos.visit.runtime import enabled_for_site

SAFE_DENIAL = "Visit photo request unavailable"
SAFE_VALIDATION = "Invalid visit photo request"


def require_visit_request(allowed_codes=frozenset({"DOC"}), *, include_roles=False):
    """Require the independent site gate and authenticated native POST session."""
    frappe = photo_save._frappe()
    photo_save.require_post()
    photo_save.require_native_session()
    workspace = (photo_save.require_production_workspace(allowed_codes, include_roles=True)
                 if include_roles else photo_save.require_production_workspace(allowed_codes))
    user = getattr(getattr(frappe, "session", None), "user", None)
    conf = getattr(frappe, "conf", None)
    if (not isinstance(user, str) or not user or user == "Guest" or
        not enabled_for_site(getattr(frappe.local, "site", None), conf)):
        raise frappe.PermissionError(SAFE_DENIAL)
    return workspace


def _valid_dispatch_extra(extra, method):
    if not extra:
        return True
    expected = f"clinic_photos.api.{method}"
    form = getattr(photo_save._frappe().local, "form_dict", None)
    return (set(extra) == {"cmd"} and extra["cmd"] == expected and
            callable(getattr(form, "get", None)) and form.get("cmd") == expected)


def _payload(payload, keys, extra, method):
    frappe = photo_save._frappe()
    if type(payload) is not dict or set(payload) != keys or not _valid_dispatch_extra(extra, method):
        raise frappe.ValidationError(SAFE_VALIDATION)
    try:
        appointment = validation.require_reference(payload["appointment"])
    except Exception:
        raise frappe.ValidationError(SAFE_VALIDATION) from None
    if not all(char.isprintable() for char in appointment):
        raise frappe.ValidationError(SAFE_VALIDATION)
    return appointment


def _read_pair(appointment):
    from clinic_photos.visit.pair import read_pair

    return read_pair(appointment)


def _change_consent(*args, **kwargs):
    from clinic_photos.visit.state import change_consent

    return change_consent(*args, **kwargs)


def read_pair(payload=None, **extra):
    require_visit_request()
    appointment = _payload(payload, {"appointment"}, extra, "visit_photos.read_pair")
    try:
        result = _read_pair(appointment)
        response = {"appointment": appointment}
        for slot in ("before", "after"):
            item = result[slot]
            response[slot] = None if item is None else {
                field: item[field] for field in ("photo", "body_area", "viewpoint")
            }
        frappe = photo_save._frappe()
        if (enabled_for_site(getattr(frappe.local, "site", None), getattr(frappe, "conf", None)) and
                frappe.conf.get("clinic_visit_photo_annotations_enabled") is True):
            response["drawings_enabled"] = True
        return response
    except Exception:
        raise photo_save._frappe().PermissionError(SAFE_DENIAL) from None


def grant_consent(payload=None, **extra):
    require_visit_request(frozenset({"DOC", "REC", "ADM"}))
    appointment = _payload(payload, {"appointment", "attested", "evidence"}, extra, "visit_photos.grant_consent")
    evidence = payload["evidence"]
    if (payload["attested"] is not True or not isinstance(evidence, str) or
        not 3 <= len(evidence) <= 140 or evidence != evidence.strip() or
        not all(char.isprintable() for char in evidence)):
        raise photo_save._frappe().ValidationError(SAFE_VALIDATION)
    try:
        _change_consent(appointment, True, evidence, attested=True)
    except Exception:
        raise photo_save._frappe().PermissionError(SAFE_DENIAL) from None
    return {"ok": True}


def revoke_consent(payload=None, **extra):
    require_visit_request(frozenset({"DOC", "REC", "ADM"}))
    appointment = _payload(payload, {"appointment"}, extra, "visit_photos.revoke_consent")
    try:
        _change_consent(appointment, False)
    except Exception:
        raise photo_save._frappe().PermissionError(SAFE_DENIAL) from None
    return {"ok": True}


def read_image(payload=None, **extra):
    from clinic_photos.access.entrypoints import mark_protected_request

    mark_protected_request()
    require_visit_request()
    appointment = _payload(payload, {"appointment", "slot"}, extra, "visit_photos.read_image")
    if payload["slot"] not in ("Before", "After"):
        raise photo_save._frappe().ValidationError(SAFE_VALIDATION)
    frappe = photo_save._frappe()
    try:
        from werkzeug.wrappers import Response

        result = _read_pair(appointment)
        item = result[payload["slot"].lower()]
        if result["appointment"] != appointment or not item:
            raise ValueError
        photo = frappe.get_doc("Clinic Photo", item["photo"])
        file = frappe.get_doc("File", item["file"])
        key = photo.storage_key
        if (photo.name != item["photo"] or photo.original_file != item["file"] or
            file.name != item["file"] or file.is_private != 1 or
            file.attached_to_doctype != "Clinic Photo" or
            file.attached_to_name != photo.name or file.file_url != key or
            not is_canonical_visit_key(key) or type(file.file_size) is not int):
            raise ValueError
        validation.check_decoded_image_size(file.file_size)
        data = validation.validate_image_bytes(file.get_content())
        if len(data) != file.file_size or hashlib.sha256(data).hexdigest() != photo.original_sha256:
            raise ValueError
        if data.startswith(b"\x89PNG\r\n\x1a\n") and key.endswith(".png"):
            mime = "image/png"
        elif data.startswith(b"\xff\xd8\xff") and key.endswith(".jpg"):
            mime = "image/jpeg"
        else:
            raise ValueError
        response = Response(data, content_type=mime)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response
    except Exception:
        raise frappe.PermissionError(SAFE_DENIAL) from None


def read_own_before(payload=None, **extra):
    from clinic_photos.access.entrypoints import mark_protected_request

    mark_protected_request()
    authorization = require_visit_request(frozenset({"REC"}), include_roles=True)
    appointment = _payload(payload, {"appointment"}, extra, "visit_photos.read_own_before")
    frappe = photo_save._frappe()
    try:
        from werkzeug.wrappers import Response
        from clinic_photos.visit import reception_read

        user = frappe.session.user
        sid = getattr(frappe.session, "sid", None)

        def role_set(result):
            if (not isinstance(result, tuple) or len(result) != 4 or result[2] != "REC" or
                getattr(result[1], "user", None) != user or frappe.session.user != user or
                not isinstance(result[3], tuple) or
                any(not isinstance(role, str) or not role for role in result[3])):
                raise ValueError(SAFE_DENIAL)
            return frozenset(result[3])

        initial_roles = role_set(authorization) if authorization is not None else None

        def current_authority():
            from clinic_ui.endpoints import production_read
            from clinic_ui.runtime.frappe_gateway import Gateway
            result = production_read.authorize_if_selected(
                Gateway(frappe), frozenset({"REC"}), current_actor=True, include_roles=True,
            )
            if role_set(result) != initial_roles:
                raise ValueError(SAFE_DENIAL)

        def view_scope(binding, *, current=False):
            from clinic_ui.endpoints import appointments
            from clinic_ui.runtime.frappe_gateway import Gateway

            gateway = Gateway(frappe)
            if type(sid) is not str or not sid or getattr(frappe.session, "sid", None) != sid:
                raise ValueError(SAFE_DENIAL)
            if current:
                sessions = frappe.db.get_values(
                    "Sessions", {"sid": sid}, ["sid", "user", "status"],
                    as_dict=True, cache=False, for_update=True, wait=False, order_by=None, limit=2,
                )
                if not isinstance(sessions, (list, tuple)) or len(sessions) != 1:
                    raise ValueError(SAFE_DENIAL)
                session = sessions[0]
                if (not isinstance(session, dict) or session.get("sid") != sid or session.get("user") != user or
                    session.get("status") != "Active"):
                    raise ValueError(SAFE_DENIAL)
                # The normal detail's snapshot may not see a reassigned visit.
                # Acquire the current appointment only after private storage I/O.
                name = frappe.db.get_value(
                    "Patient Appointment", appointment, "name", cache=False, for_update=True, wait=False,
                )
                if name != appointment:
                    raise ValueError(SAFE_DENIAL)
                locked = frappe.get_doc("Patient Appointment", appointment, for_update=True)
                if (locked.name != binding.appointment or locked.patient != binding.patient or
                    str(locked.creation) != binding.appointment_creation):
                    raise ValueError(SAFE_DENIAL)
                # This cached setting only chooses lock order. The shared
                # scope check still authorizes the exact profile and actor.
                profile = gateway.setting("clinic_ui_production_reception_appointment_read")
                binding_scope = {}
                if isinstance(profile, dict) and profile.get("patient_identity_mode") == "native":
                    if not isinstance(binding.patient_creation, str) or not binding.patient_creation:
                        raise ValueError(SAFE_DENIAL)
                    binding_scope["before_patient_creation"] = binding.patient_creation
                else:
                    # Legacy scope still preflights the same unit for update.
                    unit = locked.service_unit
                    if not unit or frappe.db.get_value(
                        "Healthcare Service Unit", unit, "name", cache=False, for_update=True, wait=False,
                    ) != unit:
                        raise ValueError(SAFE_DENIAL)
                _, company = appointments.require_reception_mutation_scope(
                    gateway, appointment, locked=locked, require_rec=True, **binding_scope,
                )
                if company != binding.before_scope.company:
                    raise ValueError(SAFE_DENIAL)
            else:
                detail = appointments.appointment_detail(gateway, appointment)
                if not isinstance(detail, dict) or detail.get("reception_intake_eligible") is not True:
                    raise ValueError(SAFE_DENIAL)
            if frappe.session.user != user or getattr(frappe.session, "sid", None) != sid:
                raise ValueError(SAFE_DENIAL)

        data, mime = reception_read.read_own_before(
            appointment, enrolled_reception=(authorization is not None),
            current_authority=current_authority if authorization is not None else None,
            view_scope=view_scope if authorization is not None else None,
        )
        response = Response(data, content_type=mime)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response
    except Exception:
        raise frappe.PermissionError(SAFE_DENIAL) from None


def _register_site_contract():
    try:
        import frappe
    except ModuleNotFoundError:
        return
    global read_pair, grant_consent, revoke_consent, read_image, read_own_before
    read_pair = frappe.whitelist(methods=["POST"])(read_pair)
    grant_consent = frappe.whitelist(methods=["POST"])(grant_consent)
    revoke_consent = frappe.whitelist(methods=["POST"])(revoke_consent)
    read_image = frappe.whitelist(methods=["POST"])(read_image)
    read_own_before = frappe.whitelist(methods=["POST"])(read_own_before)


_register_site_contract()
