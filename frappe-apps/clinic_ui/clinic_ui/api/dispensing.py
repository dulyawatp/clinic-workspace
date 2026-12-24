"""Doctor dispensing release and Pharmacy shared history RPCs."""

import json

import frappe

from clinic_ui.api.patients import _body, _csrf_token, _registration_header_csrf
from clinic_ui.endpoints import dispensing
from clinic_ui.runtime.frappe_gateway import Gateway


@frappe.whitelist(methods=["POST"])
def review_release(**form):
    return dispensing.review_release(Gateway(), _body(form), _csrf_token(form))


def _unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError()
    return result


def _exact_json_body(form):
    try:
        request = frappe.request
        if request.method == "POST" and request.is_json and not request.args and not request.form:
            body = json.loads(request.get_data(), object_pairs_hook=_unique_object)
            # Native RPC dispatch can inject cmd; it is never client evidence.
            dispatched = {key: value for key, value in form.items() if key != "cmd"}
            if isinstance(body, dict) and body == dispatched:
                return body
    except Exception:
        pass
    return None


@frappe.whitelist(methods=["POST"])
def confirm_release(**form):
    return dispensing.confirm_release(Gateway(), _exact_json_body(form), _registration_header_csrf())


@frappe.whitelist(methods=["POST"])
def release_status(**form):
    return dispensing.release_status(Gateway(), _exact_json_body(form), _registration_header_csrf())


@frappe.whitelist(methods=["POST"])
def shared_history(**form):
    return dispensing.shared_history(Gateway(), _exact_json_body(form), _registration_header_csrf())


@frappe.whitelist(methods=["POST"])
def review_authorization(**form):
    return dispensing.review_authorization(Gateway(), _exact_json_body(form), _registration_header_csrf())


@frappe.whitelist(methods=["POST"])
def confirm_authorization(**form):
    return dispensing.confirm_authorization(Gateway(), _exact_json_body(form), _registration_header_csrf())


@frappe.whitelist(methods=["POST"])
def authorized_orders(**form):
    return dispensing.authorized_orders(Gateway(), _exact_json_body(form), _registration_header_csrf())


@frappe.whitelist(methods=["POST"])
def review_order(**form):
    return dispensing.review_order(Gateway(), _exact_json_body(form), _registration_header_csrf())


@frappe.whitelist(methods=["POST"])
def review_preparation(**form):
    return dispensing.review_preparation(Gateway(), _exact_json_body(form), _registration_header_csrf())


@frappe.whitelist(methods=["POST"])
def review_pick(**form):
    return dispensing.review_pick(Gateway(), _exact_json_body(form), _registration_header_csrf())


@frappe.whitelist(methods=["POST"])
def confirm_pick(**form):
    return dispensing.confirm_pick(Gateway(), _exact_json_body(form), _registration_header_csrf())


@frappe.whitelist(methods=["POST"])
def review_pick_recovery(**form):
    return dispensing.review_pick_recovery(Gateway(), _exact_json_body(form), _registration_header_csrf())


@frappe.whitelist(methods=["POST"])
def confirm_pick_recovery(**form):
    return dispensing.confirm_pick_recovery(Gateway(), _exact_json_body(form), _registration_header_csrf())


@frappe.whitelist(methods=["POST"])
def review_handover(**form):
    return dispensing.review_handover(Gateway(), _exact_json_body(form), _registration_header_csrf())


@frappe.whitelist(methods=["POST"])
def confirm_handover(**form):
    return dispensing.confirm_handover(Gateway(), _exact_json_body(form), _registration_header_csrf())


@frappe.whitelist(methods=["POST"])
def handover_status(**form):
    return dispensing.handover_status(Gateway(), _exact_json_body(form), _registration_header_csrf())
