"""Patient read and local synthetic write methods.

``GET /api/method/clinic_ui.api.patients.view`` reads one record: a static
workspace alias, a historical sealed alias or a native ``Patient`` docname the
current user may read.

``GET /api/method/clinic_ui.api.patients.genders`` returns the site's own
readable ``Gender`` master names as ``{"items": [...]}`` so a patient form
never hardcodes options the site does not have. It fails closed outside the
approved development site or enrolled Reception workspace.

``POST /api/method/clinic_ui.api.patients.create`` and ``...update`` are the
converted development write lane. They rely on Frappe/Marley permissions,
validation and transactions; there is no operation fence, acknowledgement or
deployment marker. Frappe performs the POST CSRF check before the method runs,
and the endpoint repeats an explicit same-session token check that does not
honour ``ignore_csrf`` or an allowed referrer. This module never sets
``ignore_csrf``.

On an enrolled site ``update`` requires a selected Reception browser session
and a JSON body, and saves the sealed Patient reference under native rights.

Frappe wraps every returned mapping as ``{"message": ...}``.
"""

import frappe

from clinic_ui.endpoints import patients as patients_endpoint
from clinic_ui.endpoints import patients_write as patients_write_endpoint
from clinic_ui.endpoints import patient_registration as patient_registration_endpoint
from clinic_ui.runtime.frappe_gateway import Gateway

# Transport keys consumed by Frappe itself; they are not Patient fields.
_TRANSPORT_KEYS = frozenset({"csrf_token", "cmd"})


def _body(form):
    return {key: value for key, value in form.items() if key not in _TRANSPORT_KEYS}


def _csrf_token(form):
    token = form.get("csrf_token")
    if isinstance(token, str) and token:
        return token
    try:
        header = frappe.get_request_header("X-Frappe-CSRF-Token")
    except Exception:
        header = None
    if isinstance(header, str) and header:
        return header
    # Frappe's own CSRF check pops a body-only ``csrf_token`` from form_dict
    # before dispatch. Read the cached parsed JSON so the explicit check can
    # still verify a body-supplied token. Any failure leaves it missing, which
    # the endpoint rejects.
    try:
        data = frappe.request.get_json(silent=True)
    except Exception:
        data = None
    if isinstance(data, dict):
        cached = data.get("csrf_token")
        if isinstance(cached, str) and cached:
            return cached
    return None


def _registration_header_csrf():
    """Registration accepts only the explicit same-session CSRF header."""
    try:
        token = frappe.get_request_header("X-Frappe-CSRF-Token")
    except Exception:
        token = None
    return token if isinstance(token, str) and token else None


def _registration_json_body(form):
    """Read one JSON object and reject query/form alternatives on new POSTs."""
    gateway = Gateway()
    try:
        request = frappe.request
        valid_request = (
            request.method == "POST"
            and not request.args
            and not request.form
            and request.is_json
        )
        body = request.get_json(silent=False) if valid_request else None
    except Exception:
        gateway.deny()
    if not isinstance(body, dict) or _body(form) != body:
        gateway.deny()
    return body


def _registration_get_has_no_query():
    gateway = Gateway()
    try:
        valid_request = (
            frappe.request.method == "GET" and not frappe.request.args
        )
    except Exception:
        gateway.deny()
    if not valid_request:
        gateway.deny()


@frappe.whitelist(methods=["GET"])
def view(workspace_patient_id=None):
    return patients_endpoint.view(Gateway(), workspace_patient_id)


@frappe.whitelist(methods=["GET"])
def genders():
    return patients_endpoint.genders(Gateway())


@frappe.whitelist(methods=["POST"])
def create(**form):
    return patients_write_endpoint.create(
        Gateway(), _body(form), _csrf_token(form)
    )


@frappe.whitelist(methods=["POST"])
def update(**form):
    return patients_write_endpoint.update(
        Gateway(), _body(form), _csrf_token(form)
    )


@frappe.whitelist(methods=["POST"])
def register(**form):
    body = _registration_json_body(form)
    return patient_registration_endpoint.register(
        Gateway(), body, _registration_header_csrf()
    )


@frappe.whitelist(methods=["POST"])
def registration_status(**form):
    body = _registration_json_body(form)
    if set(_body(form)) != {"operation_key"} or set(body) != {"operation_key"}:
        Gateway().deny()
    return patient_registration_endpoint.registration_status(
        Gateway(), body["operation_key"], _registration_header_csrf()
    )


@frappe.whitelist(methods=["GET"])
def registration_genders():
    _registration_get_has_no_query()
    return patient_registration_endpoint.registration_genders(Gateway())
