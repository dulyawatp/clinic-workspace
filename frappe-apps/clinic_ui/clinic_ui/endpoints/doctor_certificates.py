"""Production doctor certificate RPCs for an exact saved linked encounter."""

from clinic_ui.core import policy, write_fence
from clinic_ui.core.certificate_publication import PREFIX as _LAYOUT_PREFIX, safe_title
from clinic_ui.core.text import is_wire_safe_text
from clinic_ui.endpoints import common, production_read
from clinic_ui.endpoints.linked_encounter import LinkedEncounterError
from clinic_ui.runtime import certificate_issue, doctor_certificates, production_linked


class RollbackFailed(RuntimeError):
    """The failed native write could not be rolled back; the request must fail loudly."""


def _error(gateway, status, code):
    gateway.strip_message_channels()
    return gateway.respond_write(status, {"code": code})


def _authorize(gateway, csrf_token, *, current_actor=False):
    common.begin(gateway)
    selected = production_read.authorize_if_selected(
        gateway, frozenset({"DOC"}), begun=True, strict_selection=True,
        current_actor=current_actor, include_roles=current_actor,
    )
    if selected is None or not gateway.csrf_token_valid(csrf_token):
        gateway.deny()
    if current_actor:
        _, view, _role, fresh_roles = selected
        if (
            view.user == write_fence.LATCH_ACTOR
            or set(view.roles).difference(policy.AUTOMATIC_FRAMEWORK_ROLES) != set(fresh_roles)
        ):
            gateway.deny()
        return view.user
    return selected[1].user


def _rollback_or_raise(gateway):
    try:
        gateway.rollback()
    except BaseException as exc:
        raise RollbackFailed("native doctor certificate rollback failed") from exc


def _linked_scope(gateway, actor, appointment, encounter):
    context, _patient_ref = production_linked.read_context(gateway, appointment, actor)
    current = gateway.linked_find(context)
    # Native linked_find checks the saved document's read access and visit identity.
    if current is None or current["id"] != encounter or current["docstatus"] not in (0, 1):
        raise LinkedEncounterError("linked visit unavailable")
    return context, current


def options(gateway, payload, csrf_token):
    actor = _authorize(gateway, csrf_token)
    if not isinstance(payload, dict) or payload.keys() - {"appointment", "encounter", "page", "query"}:
        return _error(gateway, 422, "VALIDATION")
    appointment, encounter, page = (payload.get(key) for key in ("appointment", "encounter", "page"))
    query = payload.get("query", "")
    if (
        not is_wire_safe_text(appointment, 140) or not is_wire_safe_text(encounter, 140)
        or type(page) is not int or page < 1 or type(query) is not str or len(query) > 140
    ):
        return _error(gateway, 422, "VALIDATION")
    if query:
        term = query.strip(" ")
        if not (is_wire_safe_text(term, 140) or safe_title(term.removeprefix(_LAYOUT_PREFIX))):
            return _error(gateway, 422, "VALIDATION")

    try:
        _linked_scope(gateway, actor, appointment, encounter)
        items, has_next = doctor_certificates.list_formats(gateway, actor, page, query)
    except (LinkedEncounterError, gateway.frappe.PermissionError, gateway.frappe.DoesNotExistError):
        gateway.deny()
    except Exception:
        return _error(gateway, 503, "UNAVAILABLE")
    gateway.strip_message_channels()
    return {
        "appointment": appointment, "encounter": encounter, "page": page,
        "items": items, "hasNext": has_next,
    }


def preview(gateway, payload, csrf_token):
    f = gateway.frappe
    try:
        actor = _authorize(gateway, csrf_token, current_actor=True)
        certificate_issue.validate_preview(payload)
        try:
            context, current = _linked_scope(
                gateway, actor, payload["appointment"], payload["encounter"],
            )
        except f.DoesNotExistError:
            raise f.PermissionError from None
        state = certificate_issue.preview_prepare(
            gateway, actor, context, current, payload,
        )
        _rollback_or_raise(gateway)
        pdf = certificate_issue.preview_render(gateway, state)
        _rollback_or_raise(gateway)
        _authorize(gateway, csrf_token, current_actor=True)
        try:
            context, current = _linked_scope(
                gateway, actor, payload["appointment"], payload["encounter"],
            )
        except f.DoesNotExistError:
            raise f.PermissionError from None
        certificate_issue.preview_confirm(
            gateway, actor, context, current, payload, state,
        )
        _rollback_or_raise(gateway)
        gateway.strip_message_channels()
    except RollbackFailed:
        raise
    except Exception as exc:
        _rollback_or_raise(gateway)
        if isinstance(exc, (LinkedEncounterError, f.PermissionError)):
            gateway.deny()
        if isinstance(exc, certificate_issue.InvalidInput):
            return _error(gateway, 422, "VALIDATION")
        if isinstance(exc, (
            certificate_issue.OperationConflict, doctor_certificates.LayoutConflict,
            f.DuplicateEntryError, f.UniqueValidationError,
        )):
            return _error(gateway, 409, "OPERATION_CONFLICT")
        return _error(gateway, 503, "UNAVAILABLE")
    return {
        "pdf": pdf, "encounterModified": state["encounter_modified"],
        "review": state["review"],
    }


def issue(gateway, payload, csrf_token):
    f = gateway.frappe
    try:
        actor = _authorize(gateway, csrf_token, current_actor=True)
        certificate_issue.validate(payload)
        try:
            context, current = _linked_scope(gateway, actor, payload["appointment"], payload["encounter"])
        except f.DoesNotExistError:
            raise f.PermissionError from None
        number = certificate_issue.issue(gateway, actor, context, current, payload)
        gateway.strip_message_channels()
    except RollbackFailed:
        raise
    except Exception as exc:
        _rollback_or_raise(gateway)
        if isinstance(exc, (LinkedEncounterError, f.PermissionError)):
            gateway.deny()
        if isinstance(exc, certificate_issue.InvalidInput):
            return _error(gateway, 422, "VALIDATION")
        if isinstance(exc, (
            certificate_issue.OperationConflict, doctor_certificates.LayoutConflict,
            f.DuplicateEntryError, f.UniqueValidationError,
        )):
            return _error(gateway, 409, "OPERATION_CONFLICT")
        return _error(gateway, 503, "UNAVAILABLE")
    return {
        "appointment": payload["appointment"], "encounter": payload["encounter"],
        "format": payload["format"], "certificate": number, "issued": True,
    }
