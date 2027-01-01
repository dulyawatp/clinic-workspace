"""Production Owner native staff methods."""

import frappe

from clinic_ui.endpoints import owner_staff
from clinic_ui.api.patients import _body, _csrf_token
from clinic_ui.runtime.frappe_gateway import Gateway
from clinic_ui.runtime.traceback import WRITE_ERROR_CODES


def _raise_rpc_error(status, code=None):
    """Raise through Frappe so its request handler rolls back returned errors."""
    try:
        response = frappe.local.response
        response["http_status_code"] = status
        if status == 409 and isinstance(code, str) and code in WRITE_ERROR_CODES:
            frappe.local.flags.clinic_ui_write_error_code = code
    except Exception:
        pass
    error = frappe.ValidationError("Owner staff request failed")
    error.http_status_code = status
    raise error


def _rpc_result(call):
    try:
        result = call()
    except (
        owner_staff.RoleAssignmentWriteUncertain,
        owner_staff.ActivationWriteUncertain,
    ) as failure:
        _raise_rpc_error(failure.http_status_code, failure.safe_code)

    if isinstance(result, tuple) and len(result) == 2:
        status, payload = result
        code = payload.get("code") if isinstance(payload, dict) else None
        if isinstance(status, int) and status >= 400:
            _raise_rpc_error(status, code)
        _raise_rpc_error(409, "WRITE_UNCERTAIN")
    try:
        status = frappe.local.response.get("http_status_code")
        code = getattr(frappe.local.flags, "clinic_ui_write_error_code", None)
    except Exception:
        status, code = None, None
    if isinstance(status, int) and status >= 400:
        _raise_rpc_error(status, code)
    return result


def _require_rpc_context(method, command):
    """Require the exact V1 RPC request identity before delegation."""
    try:
        request = frappe.local.request
        actual_command = frappe.local.form_dict.cmd
        valid = (
            request.method == method
            and actual_command == command
            and request.path == f"/api/method/{command}"
        )
    except Exception:
        valid = False
    if not valid:
        _raise_rpc_error(403)


@frappe.whitelist(methods=["GET"])
def list_staff(start=0, page_size=25, query=None):
    return owner_staff.list_staff(Gateway(), start, page_size, query=query)


@frappe.whitelist(methods=["GET"])
def role_options(user_id=None):
    return owner_staff.role_options(Gateway(), user_id)


@frappe.whitelist(methods=["POST"])
def update_roles(**form):
    return owner_staff.update_roles(Gateway(), _body(form), _csrf_token(form))
@frappe.whitelist(methods=["GET"])
def create_options():
    return owner_staff.create_options(Gateway())
@frappe.whitelist(methods=["POST"])
def create_staff(**form):
    return owner_staff.create_staff(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["GET"])
def cashier_create_options():
    _require_rpc_context(
        "GET", "clinic_ui.api.owner_staff.cashier_create_options",
    )
    return _rpc_result(
        lambda: owner_staff.cashier_create_options(Gateway()),
    )


@frappe.whitelist(methods=["POST"])
def create_cashier(**form):
    _require_rpc_context("POST", "clinic_ui.api.owner_staff.create_cashier")
    gateway = Gateway()
    body = _body(form)
    csrf = _csrf_token(form)
    return _rpc_result(
        lambda: owner_staff.create_cashier(gateway, body, csrf),
    )


@frappe.whitelist(methods=["POST"])
def role_assignment_options(**form):
    _require_rpc_context(
        "POST", "clinic_ui.api.owner_staff.role_assignment_options",
    )
    gateway = Gateway()
    body = _body(form)
    csrf = _csrf_token(form)
    return _rpc_result(
        lambda: owner_staff.role_assignment_options(gateway, body, csrf),
    )


@frappe.whitelist(methods=["POST"])
def confirm_role_assignment(**form):
    _require_rpc_context(
        "POST", "clinic_ui.api.owner_staff.confirm_role_assignment",
    )
    gateway = Gateway()
    body = _body(form)
    csrf = _csrf_token(form)
    return _rpc_result(
        lambda: owner_staff.confirm_role_assignment(gateway, body, csrf),
    )


@frappe.whitelist(methods=["GET"])
def activation_options(user_id=None, enabled=None):
    _require_rpc_context(
        "GET", "clinic_ui.api.owner_staff.activation_options",
    )
    if type(enabled) is not str or enabled not in ("true", "false"):
        _raise_rpc_error(422)
    gateway = Gateway()
    return _rpc_result(
        lambda: owner_staff.activation_options(
            gateway, user_id, enabled == "true",
        ),
    )


@frappe.whitelist(methods=["GET"])
def activation_status(user_id=None):
    _require_rpc_context(
        "GET", "clinic_ui.api.owner_staff.activation_status",
    )
    gateway = Gateway()
    return _rpc_result(
        lambda: owner_staff.activation_status(gateway, user_id),
    )


@frappe.whitelist(methods=["POST"])
def update_activation(**form):
    _require_rpc_context(
        "POST", "clinic_ui.api.owner_staff.update_activation",
    )
    gateway = Gateway()
    body = _body(form)
    csrf = _csrf_token(form)
    return _rpc_result(
        lambda: owner_staff.update_activation(gateway, body, csrf),
    )


@frappe.whitelist(methods=["GET"])
def reconcile_role_assignment(review_id=None):
    _require_rpc_context(
        "GET", "clinic_ui.api.owner_staff.reconcile_role_assignment",
    )
    gateway = Gateway()
    return _rpc_result(
        lambda: owner_staff.reconcile_role_assignment(gateway, review_id),
    )


@frappe.whitelist(methods=["POST"])
def close_unused_role_assignment(**form):
    _require_rpc_context(
        "POST", "clinic_ui.api.owner_staff.close_unused_role_assignment",
    )
    gateway = Gateway()
    body = _body(form)
    csrf = _csrf_token(form)
    return _rpc_result(
        lambda: owner_staff.close_unused_role_assignment(gateway, body, csrf),
    )
