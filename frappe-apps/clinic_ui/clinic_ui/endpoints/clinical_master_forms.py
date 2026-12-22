"""Narrow Clinic Admin clinical master forms."""

import math
import re

from clinic_ui.core.policy import ADMIN_ROLE_CODES, AUTOMATIC_FRAMEWORK_ROLES
from clinic_ui.core.write_fence import LATCH_ACTOR
from clinic_ui.endpoints import common, production_read
from clinic_ui.runtime.clinical_master_forms import (
    ClinicalMasterOperationConflict,
    ClinicalMasterStaleVersion,
    ClinicalMasterWriteUncertain,
)

_PRACTITIONER_SAVE_FIELDS = {"name", "modified", "item", "rate"}
_LAB_FIELDS = {"name", "item_code", "item_group", "department", "rate"}
_WRITE_ENABLED = "clinic_ui_production_clinical_master_write_enabled"
_WRITE_SITE = "clinic_ui_production_clinical_master_write_site"


def _write_enabled(gateway):
    return gateway.setting(_WRITE_ENABLED) is True and gateway.setting(_WRITE_SITE) == gateway.site


def _authorize(gateway, csrf_token, *, write=False, clinical_note_type_admin=False):
    common.begin(gateway)
    fresh_actor = write or clinical_note_type_admin
    selected = production_read.authorize_if_selected(
        gateway, ADMIN_ROLE_CODES, begun=True, strict_selection=True, current_actor=fresh_actor,
        include_roles=True, clinical_note_type_admin=clinical_note_type_admin,
    )
    if selected is None:
        gateway.deny()
    _, view, role, fresh_roles = selected
    if role != "ADM" or not gateway.csrf_token_valid(csrf_token):
        gateway.deny()
    # Native document and field checks use the framework role cache.
    if fresh_actor and (
        view.user == LATCH_ACTOR
        or set(view.roles).difference(AUTOMATIC_FRAMEWORK_ROLES) != set(fresh_roles)
    ):
        gateway.deny()
    if write and not _write_enabled(gateway):
        gateway.deny()


def _text(value, maximum=140):
    return (
        isinstance(value, str)
        and 0 < len(value) <= maximum
        and value == value.strip()
        and not re.search(r"[<>\x00-\x1f\x7f]", value)
    )


def _rate(value):
    return type(value) in (int, float) and math.isfinite(value) and 0 < value < 10**12


def _charge_rate(value):
    return type(value) in (int, float) and math.isfinite(value) and 0 <= value < 10**12


def _validate(gateway, payload, expected, message):
    if (
        not isinstance(payload, dict)
        or payload.keys() != expected
        or not _text(payload.get("name"))
    ):
        gateway.frappe.throw(message, gateway.frappe.ValidationError)


def _uncertain(gateway):
    gateway.rollback()
    return gateway.respond_write(409, {"code": "WRITE_UNCERTAIN"})


def practitioner(gateway, payload, csrf_token):
    _authorize(gateway, csrf_token)
    _validate(gateway, payload, {"name"}, "Invalid practitioner lookup.")
    return gateway.clinical_master_practitioner(payload["name"])


def save_practitioner(gateway, payload, csrf_token):
    _authorize(gateway, csrf_token, write=True)
    _validate(gateway, payload, _PRACTITIONER_SAVE_FIELDS, "Invalid practitioner charge fields.")
    if (
        not _text(payload["modified"], maximum=64)
        or not (payload["item"] == "" or _text(payload["item"]))
        or not (payload["rate"] == "" or _charge_rate(payload["rate"]))
    ):
        gateway.frappe.throw("Invalid practitioner charge fields.", gateway.frappe.ValidationError)
    try:
        result = gateway.save_clinical_master_practitioner(
            payload["name"], payload["modified"], payload["item"], payload["rate"]
        )
    except ClinicalMasterStaleVersion:
        return gateway.respond_write(409, {"code": "STALE_VERSION"})
    except ClinicalMasterOperationConflict:
        return gateway.respond_write(409, {"code": "OPERATION_CONFLICT"})
    except ClinicalMasterWriteUncertain:
        return gateway.respond_write(409, {"code": "WRITE_UNCERTAIN"})
    if result is None:
        return gateway.respond_write(409, {"code": "WRITE_UNCERTAIN"})
    if not isinstance(result, dict) or result.keys() != {"name"} or result["name"] != payload["name"]:
        return _uncertain(gateway)
    return result


def create_lab(gateway, payload, csrf_token):
    _authorize(gateway, csrf_token, write=True)
    _validate(gateway, payload, _LAB_FIELDS, "Invalid external lab setup fields.")
    if (
        not _text(payload["item_code"])
        or not _text(payload["item_group"])
        or not _text(payload["department"])
        or not _rate(payload["rate"])
    ):
        gateway.frappe.throw("Invalid external lab setup fields.", gateway.frappe.ValidationError)
    try:
        result = gateway.create_clinical_master_lab(payload)
    except ClinicalMasterOperationConflict:
        return gateway.respond_write(409, {"code": "OPERATION_CONFLICT"})
    except ClinicalMasterWriteUncertain:
        return gateway.respond_write(409, {"code": "WRITE_UNCERTAIN"})
    if not isinstance(result, dict) or result.keys() != {"name"} or result["name"] != payload["name"]:
        return _uncertain(gateway)
    return result
